"""PASS 재무데이터만 사용하는 결정적 재무분석 도구 오케스트레이터.

LLM이 금액이나 계산결과를 직접 생성하지 않는다. 외부 데이터 수정 없음.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from dart_agent.agent.financial_query import (
    NO_REVENUE, FinancialRepository, QueryError, answer_question, lacks_revenue,
)

_METRICS = (
    ("revenue", "매출액"),
    ("operating_profit", "영업이익"),
    ("net_income", "당기순이익"),
    ("total_assets", "자산총계"),
    ("total_liabilities", "부채총계"),
    ("total_equity", "자본총계"),
    ("operating_cash_flow", "영업활동현금흐름"),
)
_LABELS = dict(_METRICS)
REVENUE_RATIOS = ("operating_margin_pct", "net_margin_pct")
DEBT_NOTE = "은행·보험·증권은 업종 특성상 부채비율이 높아 일반 기업과 비교하지 않습니다."
CASH_NOTE = "금융회사의 영업활동현금흐름에는 예금과 대출의 증감이 들어 있어 일반 기업과 비교하지 않습니다."


@dataclass(frozen=True)
class AnalysisPlan:
    companies: tuple[str, ...]
    year: int
    basis: str
    metrics: tuple[str, ...]
    steps: tuple[str, ...]


def make_plan(companies: list[str] | tuple[str, ...], *, year: int = 2025,
              basis: str = "CFS") -> AnalysisPlan:
    """허용된 고정 계획만 생성. 기업명은 실제 조회 로직에서 재확인."""
    if not (1 <= len(companies) <= 2) or any(not isinstance(c, str) or not c.strip() for c in companies):
        raise QueryError("분석 대상 기업은 1~2개 지정해야 합니다.")
    if len(set(companies)) != len(companies):
        raise QueryError("중복된 기업입니다.")
    if not 2015 <= year <= 2100 or type(year) is not int:
        raise QueryError("사업연도가 올바르지 않습니다.")
    if basis not in ("CFS", "OFS"):
        raise QueryError("재무기준은 CFS 또는 OFS여야 합니다.")
    return AnalysisPlan(tuple(c.strip() for c in companies), year, basis,
                        tuple(x[0] for x in _METRICS),
                        ("기업 식별", "승인된 재무지표 조회", "출처·품질 검증", "비율 계산", "근거 보고서 생성"))


def _percent(numer: dict[str, Any] | None, denom: dict[str, Any] | None) -> str | None:
    if not numer or not denom:
        return None
    # 다른 보고서의 숫자를 섞지 않는다.
    if numer["rcept_no"] != denom["rcept_no"] or numer["source_sha256"] != denom["source_sha256"]:
        return None
    n, d = Decimal(str(numer["value"])), Decimal(str(denom["value"]))
    if d == 0:
        return None
    return str((n / d * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def analyze_financials(repository: FinancialRepository, companies: list[str] | tuple[str, ...],
                       *, year: int = 2025, basis: str = "CFS", as_of: str = "20261221",
                       basis_default: bool = False) -> dict[str, Any]:
    """단일 DB 질의를 실행하고 출처가 검증된 PASS fact만 보고서에 채택."""
    plan = make_plan(companies, year=year, basis=basis)
    # 기준을 말하지 않은 질문은 연결이 없을 때 별도를 조회
    word = "" if basis_default and basis == "CFS" else "연결" if basis == "CFS" else "별도"
    question = " ".join(plan.companies) + f" {plan.year}년 {word}"
    question += " " + " ".join(label for _, label in _METRICS)
    result = answer_question(repository, question, as_of=as_of, default_year=year)
    found = result["companies"]
    if len(found) != len(plan.companies):
        raise QueryError("분석 기업 식별이 일치하지 않습니다.")
    by_corp: dict[str, dict[str, dict[str, Any]]] = {c["corp_code"]: {} for c in found}
    exclusions: list[dict[str, str]] = []
    lacking = {f["corp_code"] for f in result["facts"] if lacks_revenue(f)}
    for fact in result["facts"]:
        corp, metric = fact["corp_code"], fact["metric_code"]
        if metric not in plan.metrics or corp not in by_corp:
            continue
        if not fact.get("available"):
            exclusions.append({"corp_code": corp, "metric": metric, "reason": fact.get("reason", "조회 불가")})
            continue
        if fact.get("quality_status") != "pass":
            exclusions.append({"corp_code": corp, "metric": metric, "reason": "PASS 아닌 데이터 제외"})
            continue
        if fact.get("unit") != "KRW" or not fact.get("sources") or not fact.get("source_sha256"):
            raise QueryError("출처 또는 단위 검증에 실패했습니다.")
        by_corp[corp][metric] = fact

    output = []
    for company in found:
        facts = by_corp[company["corp_code"]]
        ratios = {
            "operating_margin_pct": _percent(facts.get("operating_profit"), facts.get("revenue")),
            "net_margin_pct": _percent(facts.get("net_income"), facts.get("revenue")),
            "debt_to_equity_pct": _percent(facts.get("total_liabilities"), facts.get("total_equity")),
            "operating_cash_flow_to_net_income_pct": _percent(facts.get("operating_cash_flow"), facts.get("net_income")),
        }
        own = next((f["financial_basis"] for f in facts.values() if f.get("financial_basis")), basis)
        output.append({
            "basis": own,
            "corp_code": company["corp_code"], "corp_name": company["corp_name"],
            "stock_code": company["stock_code"],
            "metrics": {key: {"label": _LABELS[key], "amount_krw": str(fact["value"]),
                              "receipt": fact["rcept_no"], "source": fact["sources"][0],
                              "source_sha256": fact["source_sha256"], "row_sha256": fact["row_sha256"]}
                        for key, fact in facts.items()},
            "ratios": ratios,
            "no_revenue": company["corp_code"] in lacking,
            "missing_metrics": [m for m in plan.metrics if m not in facts
                                and not (m == "revenue" and company["corp_code"] in lacking)],
        })
    used = {c["basis"] for c in output}
    shown = "MIXED" if len(used) > 1 else next(iter(used), basis)
    return {"plan": {"companies": list(plan.companies), "year": year, "basis": shown,
                     "steps": list(plan.steps), "metrics": list(plan.metrics)},
            "companies": output, "exclusions": exclusions, "tool_calls": 1,
            "limitations": ["PASS 외 데이터는 분석에서 제외", "결측 지표 및 서로 다른 원본의 비율 계산 불가",
                            "단일 사업연도 비교이며 추세·위험요인·투자 추천은 제공하지 않음"]}


def format_analysis(report: dict[str, Any]) -> str:
    """계산 결과만 텍스트로 표시. LLM 서술적 판단을 추가하지 않는다."""
    p = report["plan"]
    lines = [f"{p['year']}년 {'연결(CFS)' if p['basis'] == 'CFS' else '별도(OFS)'} 재무분석",
             "PASS 데이터만 사용 / 계산은 결정적 방식"]
    names = {"operating_margin_pct": "영업이익률", "net_margin_pct": "순이익률",
             "debt_to_equity_pct": "부채비율", "operating_cash_flow_to_net_income_pct": "영업현금흐름/순이익"}
    for c in report["companies"]:
        lines.append(f"\n{c['corp_name']}({c['stock_code']})")
        for key, item in c["metrics"].items():
            lines.append(f"- {item['label']}: {Decimal(item['amount_krw']):,.0f}원")
        if c["no_revenue"]:
            lines.append(f"- 매출액·영업이익률·순이익률: 해당 없음 ({NO_REVENUE})")
        for key, value in c["ratios"].items():
            if c["no_revenue"] and key in REVENUE_RATIOS:
                continue
            lines.append(f"- {names[key]}: {value + '%' if value is not None else '계산 불가 (결측·출처 불일치·분모 0)'}")
        if c["missing_metrics"]:
            lines.append("- 누락 지표: " + ", ".join(_LABELS[x] for x in c["missing_metrics"]))
        if c["no_revenue"]:
            lines += [f"- 주의: {DEBT_NOTE}", f"- 주의: {CASH_NOTE}"]
        citations = sorted({v["source"] for v in c["metrics"].values()})
        for source in citations:
            lines.append("- 출처: " + source)
    lines.append("\n제한: 단일 사업연도 수치 분석이며 추세·정성적 위험 판단은 포함하지 않습니다.")
    return "\n".join(lines)
