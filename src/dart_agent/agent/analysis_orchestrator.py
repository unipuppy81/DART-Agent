"""한 사업연도 PASS 재무정보를 사용하는 제한된 분석 Agent.

모델은 허용된 분석 관점만 고른다. 기업·연도·수치·출처는 결정적 도구가 확정한다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable

from dart_agent.agent.financial_analysis import CASH_NOTE, DEBT_NOTE, REVENUE_RATIOS, analyze_financials
from dart_agent.agent.financial_query import NO_REVENUE, FinancialRepository, QueryError, _select_companies
from dart_agent.agent.llm_financial import UNSUPPORTED
from dart_agent.agent.yearly_comparison import describe_change, detect_period, history_of, strip_period

DIMENSIONS = ("profitability", "solvency", "cash_flow")
DIMENSION_NAMES = {
    "profitability": "수익성", "solvency": "재무건전성", "cash_flow": "현금창출력",
}
DIMENSION_RAW = {
    "profitability": ("revenue", "operating_profit", "net_income"),
    "solvency": ("total_assets", "total_liabilities", "total_equity"),
    "cash_flow": ("operating_cash_flow", "net_income"),
}
DIMENSION_RATIOS = {
    "profitability": (("operating_margin_pct", "영업이익률"), ("net_margin_pct", "순이익률")),
    "solvency": (("debt_to_equity_pct", "부채비율"),),
    "cash_flow": (("operating_cash_flow_to_net_income_pct", "영업현금흐름/순이익"),),
}
# 비율의 (분자, 분모)
RATIO_PARTS = {
    "operating_margin_pct": ("operating_profit", "revenue"),
    "net_margin_pct": ("net_income", "revenue"),
    "debt_to_equity_pct": ("total_liabilities", "total_equity"),
    "operating_cash_flow_to_net_income_pct": ("operating_cash_flow", "net_income"),
}
_BASIS_NAMES = {"CFS": "연결(CFS)", "OFS": "별도(OFS)", "MIXED": "연결·별도 혼합"}
_DIMENSION_PHRASES = {
    "profitability": ("수익성", "이익률", "마진", "영업이익", "순이익"),
    "solvency": ("재무건전", "재무 안정", "안정성", "부채", "자본"),
    "cash_flow": ("현금흐름", "현금창출", "현금 창출"),
}
_YEAR = re.compile(r"(?<!\d)(20\d{2})(?:년)?(?!\d)")
_FORBIDDEN = re.compile(r"예측|전망|매수|매도|추천|(?<!주)주가|내년|분기|반기|공시\s*본문")
_SCHEMA = {
    "type": "object",
    "properties": {"dimensions": {"type": "array", "minItems": 1, "maxItems": 3,
                                "items": {"type": "string", "enum": list(DIMENSIONS)}}},
    "required": ["dimensions"], "additionalProperties": False,
}
_PROMPT = (
    "당신은 재무분석 작업 선택기입니다. JSON 스키마로만 답하십시오. "
    "수익성은 profitability, 부채비율과 재무건전성은 solvency, 현금흐름과 현금창출력은 cash_flow입니다. "
    "포괄적인 기업 재무분석은 세 관점을 모두 고르십시오. "
    "숫자·회사·SQL·결론은 만들지 마십시오."
)


@dataclass(frozen=True)
class AgentPlan:
    companies: tuple[str, ...]
    year: int
    basis: str
    dimensions: tuple[str, ...]
    planner: str
    years: tuple[int, ...] = ()
    basis_default: bool = False


def _select_dimensions(question: str) -> tuple[str, ...]:
    return tuple(k for k in DIMENSIONS if any(s in question for s in _DIMENSION_PHRASES[k]))


def _llm_dimensions(question: str, *, model: str | None = None,
                    transport_get: Callable[..., Any] | None = None,
                    transport_post: Callable[..., Any] | None = None) -> tuple[str, ...]:
    """선택 가능한 세 관점 외의 출력은 거부한다."""
    from dart_agent.agent.local_llm_financial import check_local_model
    endpoint, name = check_local_model(model=model, transport_get=transport_get)
    if transport_post is None:
        import requests
        transport_post = requests.post
    try:
        resp = transport_post(f"{endpoint}/api/chat", json={
            "model": name,
            "messages": [{"role": "system", "content": _PROMPT},
                         {"role": "user", "content": question}],
            "format": _SCHEMA, "stream": False, "think": False,
            "options": {"temperature": 0, "num_predict": 100}, "keep_alive": "5m",
        }, timeout=(3, 60))
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict) or body.get("done") is not True:
            raise ValueError("불완전한 응답")
        parsed = json.loads(body["message"]["content"])
        items = parsed["dimensions"]
        if (not isinstance(parsed, dict) or set(parsed) != {"dimensions"}
                or not isinstance(items, list) or not 1 <= len(items) <= 3
                or len(set(items)) != len(items) or any(type(x) is not str or x not in DIMENSIONS for x in items)):
            raise ValueError("허용되지 않은 분석 계획")
        return tuple(k for k in DIMENSIONS if k in items)
    except Exception:
        # 호출 실패는 제한된 기본 분석 계획으로 안전하게 복귀한다.
        # 네트워크 오류 원문/자격증명은 외부로 노출하지 않는다.
        return DIMENSIONS


def make_agent_plan(repository: FinancialRepository, question: str, *, as_of: str = "20261221",
                    default_year: int = 2025, use_llm: bool = True,
                    transport_get: Callable[..., Any] | None = None,
                    transport_post: Callable[..., Any] | None = None) -> AgentPlan:
    """모델이 기업·연도·재무기준을 변경할 수 없도록 서버에서 먼저 확정."""
    question = question.strip()
    if not 3 <= len(question) <= 300:
        raise QueryError("질문은 3~300자여야 합니다.")
    if UNSUPPORTED.search(question) or _FORBIDDEN.search(question):
        raise QueryError("지원 범위 밖의 요청입니다. 단일 연도 재무분석만 지원합니다.")
    try:
        base = datetime.strptime(as_of, "%Y%m%d").date()
    except ValueError as exc:
        raise QueryError("기준일이 올바르지 않습니다.") from exc
    if base.strftime("%Y%m%d") != as_of:
        raise QueryError("기준일이 올바르지 않습니다.")
    period = detect_period(question, default_year)
    if period:
        question = strip_period(question)
    years = {int(y) for y in _YEAR.findall(question)}
    if len(years) > 1:
        raise QueryError("서로 다른 사업연도를 동시에 분석할 수 없습니다.")
    year = next(iter(years), default_year)
    if not 2015 <= year <= 2100:
        raise QueryError("지원하지 않는 사업연도입니다.")
    cfs = "연결" in question or bool(re.search(r"(?<![A-Za-z])CFS(?![A-Za-z])", question, re.I))
    ofs = "별도" in question or bool(re.search(r"(?<![A-Za-z])OFS(?![A-Za-z])", question, re.I))
    if cfs and ofs:
        raise QueryError("연결과 별도를 한 번에 분석할 수 없습니다.")
    basis = "OFS" if ofs else "CFS"
    companies = _select_companies(question, repository.list_companies(base))
    if len(companies) > 2:
        raise QueryError("기업 재무분석은 최대 2개 기업까지 지원합니다.")
    explicit = _select_dimensions(question)
    if explicit:
        dimensions, planner = explicit, "deterministic"
    elif use_llm:
        dimensions = _llm_dimensions(question, transport_get=transport_get, transport_post=transport_post)
        planner = "ollama" if dimensions != DIMENSIONS else "ollama_or_default"
    else:
        dimensions, planner = DIMENSIONS, "deterministic_default"
    ordered = sorted(companies, key=lambda c: min((p for p in (question.find(c.corp_name), question.find(c.stock_code)) if p >= 0), default=len(question)))
    return AgentPlan(tuple(c.stock_code for c in ordered), year, basis, dimensions, planner,
                     period.years if period else (), not cfs and not ofs)


def _apply_years(report: dict[str, Any], plan: AgentPlan, data_dir: Path) -> None:
    """이전 연도 값을 붙이고 대표 값과 비율을 마지막 연도로 변경."""
    last = str(plan.years[-1])
    for company in report["companies"]:
        history: dict[str, dict[str, str]] = {}
        for metric, raw in company["metrics"].items():
            fact = {"corp_code": company["corp_code"], "metric_code": metric,
                    "evidence": [{"metric_code": metric, "amount": raw["amount_krw"],
                                  "row_sha256": raw["row_sha256"], "source_sha256": raw["source_sha256"]}]}
            found = history_of(fact, company["basis"], plan.year, data_dir)
            history[metric] = {str(y): str(found[y]) for y in plan.years if y in found}
        ratio_history: dict[str, dict[str, str]] = {}
        for ratio, (top, bottom) in RATIO_PARTS.items():
            values = {}
            for year in map(str, plan.years):
                numer, denom = history.get(top, {}).get(year), history.get(bottom, {}).get(year)
                if numer is not None and denom is not None and Decimal(denom) != 0:
                    values[year] = str((Decimal(numer) / Decimal(denom) * 100).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP))
            ratio_history[ratio] = values
        company["history"], company["ratio_history"] = history, ratio_history
        company["ratios"] = {ratio: values.get(last) for ratio, values in ratio_history.items()}
        company["metrics"] = {m: {**raw, "amount_krw": history[m][last]}
                              for m, raw in company["metrics"].items() if last in history[m]}


def _series(values: dict[str, str], years: list[int], unit: str) -> str:
    return " → ".join(
        f"{y}년 " + (f"{Decimal(values[str(y)]):,.0f}원" if unit == "원" else f"{values[str(y)]}%")
        if str(y) in values else f"{y}년 확인 불가" for y in years)


def _safe_number(value: str | None) -> Decimal | None:
    return Decimal(value) if value is not None else None


def _comparisons(report: dict[str, Any], dimensions: tuple[str, ...]) -> list[dict[str, str]]:
    companies = report["companies"]
    if len(companies) != 2:
        return []
    output: list[dict[str, str]] = []
    a, b = companies
    lacking = [c["corp_name"] for c in companies if c["no_revenue"]]
    for dimension in dimensions:
        for code, title in DIMENSION_RATIOS[dimension]:
            # 금융회사는 매출액 기준 비율이 없고, 나머지 비율도 다른 업종과 견주지 않음
            if lacking and (code in REVENUE_RATIOS or len(lacking) == 1):
                kind = NO_REVENUE if code in REVENUE_RATIOS else "업종 특성이 다른 금융회사"
                output.append({"dimension": dimension, "metric": title, "status": "unavailable",
                               "reason": f"{kind}({', '.join(lacking)})가 있어 비교하지 않음"})
                continue
            va, vb = _safe_number(a["ratios"].get(code)), _safe_number(b["ratios"].get(code))
            if va is None or vb is None:
                output.append({"dimension": dimension, "metric": title, "status": "unavailable"})
                continue
            delta = va - vb
            output.append({"dimension": dimension, "metric": title, "status": "compared",
                           "first_value": str(va), "second_value": str(vb),
                           "difference_pct_points": str(delta),
                           "higher": a["corp_name"] if delta > 0 else b["corp_name"] if delta < 0 else "동일"})
    return output


def render_agent_report(result: dict[str, Any]) -> str:
    """LLM이 아닌 코드에서 검증된 수치만 출력하며 가치판단을 만들지 않는다."""
    report = result["report"]
    p = result["plan"]
    years = p.get("years") or [p["year"]]
    lines = [" → ".join(f"{y}년" for y in years)
             + f" {_BASIS_NAMES[p['basis']]} 기업 재무분석",
             "분석 관점: " + ", ".join(DIMENSION_NAMES[d] for d in p["dimensions"]),
             "조회 기준: PASS 데이터만 사용"]
    for company in report["companies"]:
        tag = f" · {_BASIS_NAMES[company['basis']]}" if p["basis"] == "MIXED" else ""
        lines.append(f"\n{company['corp_name']}({company['stock_code']}){tag}")
        for dimension in p["dimensions"]:
            lines.append("[" + DIMENSION_NAMES[dimension] + "]")
            for metric in DIMENSION_RAW[dimension]:
                raw = company["metrics"].get(metric)
                if raw is not None and len(years) > 1:
                    values = company["history"][metric]
                    lines.append(f"- {raw['label']}: {_series(values, years, '원')}")
                    if str(years[0]) in values and str(years[-1]) in values:
                        lines.append("  · " + describe_change(
                            metric, Decimal(values[str(years[0])]), Decimal(values[str(years[-1])])))
                elif raw is not None:
                    lines.append(f"- {raw['label']}: {Decimal(raw['amount_krw']):,.0f}원")
            if company["no_revenue"] and dimension == "profitability":
                lines.append(f"- 매출액·영업이익률·순이익률: 해당 없음 ({NO_REVENUE})")
            for ratio, title in DIMENSION_RATIOS[dimension]:
                if company["no_revenue"] and ratio in REVENUE_RATIOS:
                    continue
                amount = company["ratios"].get(ratio)
                if len(years) > 1:
                    values = company["ratio_history"][ratio]
                    lines.append(f"- {title}: {_series(values, years, '%')}")
                    if str(years[0]) in values and str(years[-1]) in values:
                        gap = Decimal(values[str(years[-1])]) - Decimal(values[str(years[0])])
                        lines.append(f"  · {gap:+,.2f}%p")
                    continue
                lines.append(f"- {title}: {amount}%" if amount is not None else f"- {title}: 계산 불가 (결측·출처 불일치·분모 0)")
            if company["no_revenue"] and dimension != "profitability":
                lines.append(f"  ※ {DEBT_NOTE if dimension == 'solvency' else CASH_NOTE}")
        links = sorted({m["source"] for m in company["metrics"].values()})
        for link in links:
            lines.append("- 공시 출처: " + link)
        if company["missing_metrics"]:
            lines.append("- 결측 지표: " + ", ".join(company["missing_metrics"]))
    if result["comparisons"]:
        lines.append("\n동일 연도·재무기준 비교 (단위 %p):")
        for c in result["comparisons"]:
            if c["status"] == "unavailable":
                lines.append(f"- {c['metric']}: {c.get('reason', '한쪽 이상 계산 불가')}")
            else:
                lines.append(f"- {c['metric']}: {c['higher']} 수치가 더 높음, 차이 {abs(Decimal(c['difference_pct_points'])):.2f}%p")
    separate = [c["corp_name"] for c in report["companies"] if c["basis"] == "OFS"]
    if separate and report["basis_default"]:
        lines.append(f"\n연결 재무제표가 없는 회사({', '.join(separate)})는 별도(OFS) 재무제표를 사용했습니다.")
    if p["basis"] == "MIXED":
        lines.append("연결과 별도가 섞여 있어 회사끼리 비교하지 않습니다.")
    if years[0] < p["year"]:
        lines.append(f"\n{p['year']}년 이전 금액은 {p['year']}년 사업보고서에 함께 실린 값입니다.")
    lines.append("\n제한: 사업보고서 수치 비교이며 기업가치·위험등급·투자 판단은 생성하지 않습니다.")
    return "\n".join(lines)


def run_analysis_agent(repository: FinancialRepository, question: str, *, as_of: str = "20261221",
                       default_year: int = 2025, use_llm: bool = True,
                       transport_get: Callable[..., Any] | None = None,
                       transport_post: Callable[..., Any] | None = None,
                       data_dir: Path = Path("data")) -> dict[str, Any]:
    """허용 도구 호출 상한: 목록 조회 1, 재무 분석 1, 선택적 모델 계획 1."""
    plan = make_agent_plan(repository, question, as_of=as_of, default_year=default_year,
                           use_llm=use_llm, transport_get=transport_get, transport_post=transport_post)
    report = analyze_financials(repository, list(plan.companies), year=plan.year,
                                basis=plan.basis, as_of=as_of, basis_default=plan.basis_default)
    # 원칙적으로 PASS 아닌 값은 차단하고 누락 사실만 표시한다.
    order = {code: n for n, code in enumerate(plan.companies)}
    report["companies"].sort(key=lambda c: order.get(c["stock_code"], len(order)))
    if plan.years:
        _apply_years(report, plan, data_dir)
    basis = report["plan"]["basis"]
    # 연결과 별도가 섞이면 회사끼리 비교하지 않음
    comparisons = [] if basis == "MIXED" else _comparisons(report, plan.dimensions)
    result: dict[str, Any] = {
        "question": question,
        "plan": {"year": plan.year, "basis": basis, "dimensions": list(plan.dimensions),
                 "companies": list(plan.companies), "planner": plan.planner,
                 "years": list(plan.years)},
        "report": report, "comparisons": comparisons,
        "execution": ["공식 기업 식별", "분석 관점 결정", "PASS 재무지표 1회 조회", "결정적 비율 계산", "수치·근거 보고서 작성"],
        "tool_calls": {"financial_analysis": 1, "llm_plan": int(plan.planner.startswith("ollama"))},
    }
    report["basis_default"] = plan.basis_default
    result["answer"] = render_agent_report(result)
    return result
