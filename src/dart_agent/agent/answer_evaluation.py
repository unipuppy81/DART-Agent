"""재무 답변 평가: OpenDART 원본 정답 추출, 채점, 집계."""
from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation
from typing import Any

# 지표별 (재무제표 구분, 표준 계정 ID)
ACCOUNTS = {
    "revenue": (("IS", "CIS"), "ifrs-full_Revenue"),
    "operating_profit": (("IS", "CIS"), "dart_OperatingIncomeLoss"),
    "net_income": (("IS", "CIS"), "ifrs-full_ProfitLoss"),
    "total_assets": (("BS",), "ifrs-full_Assets"),
    "total_liabilities": (("BS",), "ifrs-full_Liabilities"),
    "total_equity": (("BS",), "ifrs-full_Equity"),
    "operating_cash_flow": (("CF",), "ifrs-full_CashFlowsFromUsedInOperatingActivities"),
    "investing_cash_flow": (("CF",), "ifrs-full_CashFlowsFromUsedInInvestingActivities"),
    "financing_cash_flow": (("CF",), "ifrs-full_CashFlowsFromUsedInFinancingActivities"),
}
MARGINS = {"operating_margin": "operating_profit", "net_margin": "net_income"}
TOLERANCE = Decimal("0.01")


def extract_truth(rows: list[dict[str, Any]],
                  column: str = "thstrm_amount") -> dict[str, dict[str, str]]:
    """원본 응답에서 값이 하나로 정해지는 지표만 추출."""
    truth: dict[str, dict[str, str]] = {}
    for metric, (statements, account) in ACCOUNTS.items():
        found = {}
        for row in rows:
            if row.get("sj_div") not in statements or row.get("account_id") != account:
                continue
            try:
                value = Decimal(str(row.get(column, "")).replace(",", ""))
            except InvalidOperation:
                continue
            found[str(value)] = str(row.get("rcept_no", ""))
        if len(found) == 1:
            value, receipt = next(iter(found.items()))
            truth[metric] = {"value": value, "rcept_no": receipt}
    for margin, numerator in MARGINS.items():
        top, bottom = truth.get(numerator), truth.get("revenue")
        if top and bottom and Decimal(bottom["value"]) > 0:
            truth[margin] = {"value": str(Decimal(top["value"]) / Decimal(bottom["value"]) * 100),
                             "rcept_no": top["rcept_no"]}
    return truth


def _available(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for f in body.get("facts") or [] if f.get("available")]


def grade(case: dict[str, Any], status: int, body: dict[str, Any]) -> dict[str, Any]:
    """한 문항의 판정. 오류(5xx)는 거부나 정답으로 세지 않음."""
    result: dict[str, Any] = {"error": status >= 500, "answered": False}
    if result["error"]:
        return result
    facts = _available(body) if status == 200 else []
    # 표 검색은 수치 목록 없이 원문 행으로 답함
    result["answered"] = bool(facts) or (body.get("route") == "table" and bool(body.get("answered")))
    if facts:
        # 답한 수치마다 공시 링크가 본문에 있는지 확인 (지표 오류와 분리)
        answer = body.get("answer", "")
        result["linked"] = all(
            fact.get("sources") and all(url in answer for url in fact["sources"]) for fact in facts)
    expected = case.get("expected")
    if not expected:
        return result
    got = {(f["corp_code"], f["metric_code"]): f for f in facts}
    want = {(e["corp_code"], e["metric"]): e for e in expected}
    result["identified"] = (status == 200 and body.get("year") == case["year"]
                            and body.get("financial_basis") == case["basis"]
                            and {(f["corp_code"], f["metric_code"]) for f in body.get("facts") or []}
                            == set(want))
    values = []
    for key, item in want.items():
        fact = got.get(key)
        if fact is None:
            values.append(False)
            continue
        gap = abs(Decimal(fact["value"]) - Decimal(item["value"]))
        limit = TOLERANCE if item["metric"] in MARGINS else 0
        values.append(gap <= limit)
        # 증감 질문은 연도별 값까지 확인
        for year, value in (item.get("values") or {}).items():
            shown = (fact.get("values") or {year: fact["value"]}).get(year)
            values.append(shown is not None and abs(Decimal(shown) - Decimal(value)) <= limit)
    result["correct"] = bool(result["identified"]) and all(values)
    return result


def percentile(values: list[float], q: float = 0.95) -> float:
    """최근접 순위 백분위수."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def _rate(rows: list[dict], key: str) -> tuple[float | None, int, int]:
    hits = sum(bool(r.get(key)) for r in rows)
    return (hits / len(rows) if rows else None), hits, len(rows)


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    """목표 지표 집계."""
    by = lambda *names: [r for r in results if r["category"] in names]
    refusal = [{**r, "refused": not r["answered"] and not r["error"]} for r in by("reject")]
    normal = [{**r, "false_refusal": not r["answered"]} for r in by("normal")]
    linked = [r for r in results if "linked" in r]
    return {
        "수치 정답률": _rate(by("numeric"), "correct"),
        "식별 정확도": _rate(by("identify"), "identified"),
        "거부 성공률": _rate(refusal, "refused"),
        "정상 질문 거부율": _rate(normal, "false_refusal"),
        "정상 질문 정답률": _rate(by("normal"), "correct"),
        "출처 링크": _rate(linked, "linked"),
        "수치 응답 p95(초)": percentile([r["seconds"] for r in by("numeric", "identify", "normal")]),
        "복합 응답 p95(초)": percentile([r["seconds"] for r in by("composite")]),
        "오류": sum(r["error"] for r in results),
    }
