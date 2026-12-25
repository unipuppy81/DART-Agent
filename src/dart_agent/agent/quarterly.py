"""분기 조회: 2026년 3분기보고서의 3개월·누적 금액과 전년 같은 분기 비교."""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable

from dart_agent.agent.financial_query import (
    DERIVED_DEPS, METRIC_NAMES, Company, FinancialRepository, QueryError, answer_question,
    alternative_lines, has_both_financial_bases, lacks_revenue, period_of, unavailable_text,
)
from dart_agent.agent.yearly_comparison import (
    _COMPARE, _RANKING, _TREND, _YEAR, _balanced, _request, _row_hash, _source_rows,
    _text, describe_change, rank_changes, strip_period,
)
from dart_agent.processing.amounts import normalize_amount

REPORT_CODE = "11014"
YEAR = 2026

_THIRD = r"(?<!\d)(?:3|삼)\s*(?:/\s*4\s*)?분기|(?<![A-Za-z0-9])(?:3Q|Q3)(?![A-Za-z0-9])"
_LATEST = r"(?:이번|최근|지난|직전)\s*분기"
_NINE_MONTHS = r"1\s*(?:월\s*부터|월?\s*[~∼-])\s*9\s*월|9\s*개월"
_OTHER = re.compile(
    r"(?<!\d)[124]\s*(?:/\s*4\s*)?분기|(?<![A-Za-z0-9])(?:[124]Q|Q[124])(?![A-Za-z0-9])|"
    r"[상하]?반기|분기\s*별(?!도)|전\s*분기|(?:직전|지난)\s*분기\s*(?:보다|대비)", re.I)
_MENTION = re.compile(rf"{_THIRD}|{_NINE_MONTHS}|분기(?!점)|반기|(?<![A-Za-z0-9])(?:[1-4]Q|Q[1-4])(?![A-Za-z0-9])",
                      re.I)
_CUMULATIVE = re.compile(rf"(?:누적|분기\s*까지|{_NINE_MONTHS})(?!\s*(?:액|치)?\s*(?:은|는)?\s*(?:말고|아니|아닌|빼고|제외))")
_WORDS = re.compile(
    rf"(?:{_THIRD})(?:\s*(?:까지|말))?|{_LATEST}|{_NINE_MONTHS}|분기(?!점)(?:\s*(?:까지|말))?|"
    r"누적(?:\s*기준)?|3\s*개월(?:\s*치)?|동\s*분기|동기", re.I)
_SAME_PERIOD = re.compile(r"동기|동\s*분기")
_NARRATIVE = re.compile(r"왜|이유|원인|때문|분석|평가|건전|괜찮|요약")
_OUT_OF_SCOPE = re.compile(r"(?<!주)주가|매수|매도|추천|예측|전망|실시간|내년")


@dataclass(frozen=True)
class Quarter:
    """답할 분기 기준."""

    cumulative: bool
    compare: bool
    prior: bool


def mentions_quarter(question: str) -> bool:
    return bool(_MENTION.search(question))


def quarter_phrase(question: str) -> str:
    """이어지는 질문에 붙일 분기 표현."""
    if not mentions_quarter(question):
        return ""
    return "3분기 누적" if _CUMULATIVE.search(question) else "3분기"


def detect_quarter(question: str) -> Quarter | None:
    """분기 질문의 기준. 분기를 묻지 않으면 None."""
    if not mentions_quarter(question):
        return None
    if _OTHER.search(question) or _TREND.search(question):
        raise QueryError(f"분기 자료는 {YEAR}년 3분기와 전년 같은 분기만 있습니다.")
    rest = re.sub(r"\s+", " ", _WORDS.sub(" ", question))
    years = {int(y) for y in _YEAR.findall(rest)}
    if years - {YEAR - 1, YEAR}:
        raise QueryError(f"분기 자료는 {YEAR - 1}~{YEAR}년 3분기만 조회할 수 있습니다.")
    compare = bool(_COMPARE.search(rest) or _SAME_PERIOD.search(question)) or len(years) > 1
    prior = not compare and (years == {YEAR - 1} or bool(re.search(r"작년|전년|지난\s*해", rest)))
    return Quarter(bool(_CUMULATIVE.search(question)), compare, prior)


def _columns(sj_div: str, period: str) -> tuple[str, str]:
    """당기와 비교 대상 금액 열."""
    if sj_div in ("BS", "CF"):
        return "thstrm_amount", "frmtrm_amount"
    if period == "quarter":
        return "thstrm_amount", "frmtrm_q_amount"
    return "thstrm_add_amount", "frmtrm_add_amount"


def _values(fact: dict[str, Any], basis: str, period: str, data_dir: Path) -> tuple[Decimal | None, Decimal | None]:
    """검증된 당기 금액과 같은 원본 행의 (당기, 전년) 값."""
    found: dict[str, tuple[Decimal, Decimal | None]] = {}
    for item in fact["evidence"]:
        rows = _source_rows(data_dir, fact["corp_code"], basis, YEAR, item["source_sha256"], REPORT_CODE)
        row = next((r for r in rows if _row_hash(r) == item["row_sha256"]), None)
        if row is None:
            return None, None
        current, before = (_amount(row, column) for column in _columns(str(row.get("sj_div")), period))
        if current != Decimal(item["amount"]):
            return None, None
        # 전년 말 재무상태표는 자산 = 부채 + 자본이 맞을 때만 사용
        if row.get("sj_div") == "BS" and not _balanced(rows)[1]:
            before = None
        found[item["metric_code"]] = (current, before)

    metric = fact["metric_code"]
    if metric not in DERIVED_DEPS:
        return found[metric]
    result = []
    for index in (0, 1):
        top, bottom = (found[code][index] for code in DERIVED_DEPS[metric])
        result.append((top / bottom * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                      if top is not None and bottom else None)
    return result[0], result[1]


def _amount(row: dict[str, Any], column: str) -> Decimal | None:
    text, valid = normalize_amount(row.get(column))
    return Decimal(text) if valid and text else None


def answer_quarter(repository: FinancialRepository, question: str, quarter: Quarter, *,
                   as_of: str = "20261221", data_dir: Path = Path("data"),
                   choose: Callable[[str, tuple[Company, ...]], list[str]] | None = None) -> dict[str, Any]:
    """품질검증한 3분기 금액을 답하고, 필요하면 전년 값과 비교."""
    if _NARRATIVE.search(question) or _OUT_OF_SCOPE.search(question):
        raise QueryError("분기 자료는 재무 수치 조회와 전년 같은 분기 비교만 지원합니다.")
    if has_both_financial_bases(question):
        results = [answer_quarter(repository, re.sub(other, "", question, flags=re.I), quarter,
                                  as_of=as_of, data_dir=data_dir, choose=choose)
                   for other in (r"별도|(?<![A-Za-z])OFS(?![A-Za-z])", r"연결|(?<![A-Za-z])CFS(?![A-Za-z])")]
        return {**results[0], "question": question, "financial_basis": "CFS+OFS",
                "answer": "\n\n".join(r["answer"] for r in results),
                "facts": [fact for r in results for fact in r["facts"]],
                "notices": list(dict.fromkeys(n for r in results for n in r["notices"]))}

    period = "cumulative" if quarter.cumulative else "quarter"
    cleaned = strip_period(_WORDS.sub(" ", question))
    request = _request(repository, cleaned, as_of=as_of, latest=YEAR, choose=choose)
    request = replace(request, year=YEAR, report_code=REPORT_CODE, period=period,
                      notices=tuple(n for n in request.notices if not n.startswith("사업연도가")))
    base = answer_question(repository, question, as_of=as_of, request_override=request)
    notices = list(base["notices"])
    if not quarter.cumulative and any(
            period_of(f["metric_code"], period) == "quarter" and not lacks_revenue(f) for f in base["facts"]):
        notices.append("손익은 3분기 3개월 금액입니다. 1분기부터 합친 금액은 '3분기 누적'으로 물어보세요.")
    if not (quarter.compare or quarter.prior):
        if notices != base["notices"]:
            head, _, tail = base["answer"].partition("\n\n기준: ")
            base["answer"] = f"{head}\n\n기준: " + " ".join(notices)
        return {**base, "notices": notices}

    basis = base["financial_basis"]
    labels = {"CFS": "연결(CFS)", "OFS": "별도(OFS)", "MIXED": "연결·별도 혼합"}
    name = "3분기 누적" if quarter.cumulative else "3분기"
    title = f"{YEAR - 1}년 {name}" if quarter.prior else f"{YEAR - 1}년 → {YEAR}년 {name}"
    lines = [f"{title} {labels[basis]} {'재무지표' if quarter.prior else '비교'}"]
    facts: list[dict[str, Any]] = []
    current_company = None
    for fact in base["facts"]:
        company = next(c for c in request.companies if c.corp_code == fact["corp_code"])
        metric = fact["metric_code"]
        own = fact.get("financial_basis", basis)
        if company != current_company:
            tag = f" · {labels[own]}" if basis == "MIXED" else ""
            lines.append(f"\n{company.corp_name}({company.stock_code}){tag}")
            current_company = company
        label = METRIC_NAMES[metric]
        if not fact.get("available"):
            lines.append(f"- {label}: {unavailable_text(fact['reason'])}")
            facts.append(fact)
            continue
        kind = period_of(metric, period)
        now, before = _values(fact, own, kind, data_dir)
        # 재무상태표의 비교 대상은 전년 같은 분기가 아닌 전년 말
        balance = kind == "period_end"
        if now is None or (quarter.prior and (before is None or balance)):
            reason = ("전년 같은 분기 말 잔액은 3분기보고서에 없음" if balance and now is not None
                      else "원본에서 전년 값을 확인할 수 없음")
            lines.append(f"- {label}: 조회 불가 ({reason})")
            facts.append({"corp_code": company.corp_code, "stock_code": company.stock_code,
                          "metric_code": metric, "available": False, "reason": reason})
            continue
        if kind == "cumulative" and not quarter.cumulative:
            label = f"{label}(3분기 누적)"
        if quarter.prior:
            lines.append(f"- {label}: {_text(metric, before)}")
            facts.append({**fact, "value": str(before), "values": {str(YEAR - 1): str(before)}})
            continue
        past = f"{YEAR - 1}년 말" if balance else f"{YEAR - 1}년"
        latest = f"{YEAR}년 3분기 말" if balance else f"{YEAR}년"
        shown = _text(metric, before) if before is not None else "확인 불가"
        lines.append(f"- {label}: {past} {shown} → {latest} {_text(metric, now)}")
        values = {str(YEAR): str(now)}
        if before is not None:
            lines.append(f"  · {describe_change(metric, before, now)}")
            values[str(YEAR - 1)] = str(before)
        facts.append({**fact, "values": values})

    if quarter.compare and len(request.companies) > 1 and _RANKING.search(question) and basis != "MIXED":
        names = {c.corp_code: c.corp_name for c in request.companies}
        for metric in request.metrics:
            if period_of(metric, period) == "period_end":
                continue
            own = [f for f in facts if f["metric_code"] == metric]
            entries = [(names[f["corp_code"]], f.get("values") or {}) for f in own if not lacks_revenue(f)]
            lines += rank_changes(question, metric, (YEAR - 1, YEAR), entries,
                                  [names[f["corp_code"]] for f in own if lacks_revenue(f)])
    lines += alternative_lines(request.companies, facts, f"{YEAR}년 {name}")
    links = sorted({url for fact in facts for url in fact.get("sources", [])})
    if links:
        lines.append("\n출처 (OpenDART 3분기보고서):")
        lines.extend(f"- {url}" for url in links)
    notices.append(f"{YEAR - 1}년 금액은 {YEAR}년 3분기보고서에 함께 실린 값이며, "
                   "당시 보고서의 값과 다를 수 있습니다.")
    lines.append("\n기준: " + " ".join(notices))
    return {**base, "year": YEAR - 1 if quarter.prior else YEAR,
            "years": [YEAR - 1] if quarter.prior else [YEAR - 1, YEAR],
            "answer": "\n".join(lines), "facts": facts, "notices": notices,
            "comparisons": [], "rankings": []}
