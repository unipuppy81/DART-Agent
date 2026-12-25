"""전년 비교: 2025년 사업보고서 원본에 함께 실린 이전 연도 금액을 사용."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable

from dart_agent.agent.financial_query import (
    DERIVED_DEPS, METRIC_NAMES, Company, FinancialRepository, QueryError, Request,
    NO_REVENUE, _select_companies, alternative_lines, answer_question, has_both_financial_bases,
    has_metric_alias, lacks_revenue, parse_question, unavailable_text,
)
from dart_agent.core.hashing import sha256
from dart_agent.financial.account_mapping import METRIC_RULES, match_metric
from dart_agent.processing.amounts import normalize_amount

# 당기, 전기, 전전기 순서
_COLUMNS = ("thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")
_BALANCE = ("total_assets", "total_liabilities", "total_equity")
_PROFIT = ("operating_profit", "net_income")
_YEAR = re.compile(r"(?<!\d)(20\d\d)\s*년?(?!\d)")
_TREND = re.compile(r"(?<!\d)(?:3|세)\s*(?:개\s*년|개년|년\s*(?:간|치|동안))|최근\s*(?:3|세)\s*년|추이")
_CHANGE = (r"(?:증감|증가|감소|성장)(?:률|율|폭|액)?|늘(?:었|어)\S*|줄(?:었|어)\S*|"
           r"(?:올랐|내렸|떨어졌|성장했|증가했|감소했)\S*")
_THAN = r"(?:보다|대비|에\s*비(?:해|하면)(?:서)?|이?랑\s*비교\S*|과\s*비교\S*|와\s*비교\S*)"
_COMPARE = re.compile(rf"(?:작년|전년|지난\s*해|재작년|그\s*전\s*해|20\d\d\s*년)\s*{_THAN}|{_CHANGE}")
# 두 해를 견줘야 답할 수 있는 말
_TURNED = re.compile(r"(?:흑자|적자)\s*(?:로\s*)?(?:전환|돌아)")
_BOTH = re.compile(r"(?=.*(?<!재)작년)(?=.*(?:재작년|전년))")
_PAST = re.compile(r"재작년|전년")
# 주제어와 섞이지 않는 시점 표현
_WHEN = re.compile(
    rf"(?:작년|전년|지난\s*해|재작년|20\d\d(?!\d)\s*년?)\s*{_THAN}|작년|전년|재작년|지난\s*해|"
    r"(?:최근\s*)?(?<!\d)(?:3|세)\s*(?:개\s*년|개년|년\s*(?:간|치|동안)?)\s*(?:추이)?|"
    r"(?:늘|줄)(?:었|어)\S*")
# 지표를 읽기 전에 지우는 기간·증감 표현
_STRIP = re.compile(
    rf"(?:작년|전년|지난\s*해|재작년|올해)(?:\s*{_THAN})?|(?<!\d)20\d\d(?!\d)\s*년?(?:\s*{_THAN})?|"
    rf"(?:최근|지난)?\s*(?<!\d)(?:3|세)\s*(?:개\s*년|개년|년\s*(?:간|치|동안)?)|최근|추이|"
    rf"몇\s*(?:%|퍼센트|프로)|얼마나|{_CHANGE}")


@dataclass(frozen=True)
class Period:
    """답할 사업연도. 둘 이상이면 증감 비교."""

    years: tuple[int, ...]


def detect_period(question: str, latest: int = 2025) -> Period | None:
    """이전 연도나 증감을 묻는 질문의 연도. 최신 연도만 묻는 질문은 None."""
    oldest = latest - 2
    years = sorted({int(y) for y in _YEAR.findall(question)})
    both = not years and bool(_BOTH.search(question))
    compare = bool(_COMPARE.search(question) or _TURNED.search(question)) or both
    trend = bool(_TREND.search(question))
    if not (compare or trend):
        if len(years) > 1:
            return Period(tuple(years)) if oldest <= years[0] and years[-1] <= latest else None
        if years:
            return Period((years[0],)) if oldest <= years[0] < latest else None
        if _PAST.search(question):
            return Period((latest - 1,))
        return None
    if years and (years[0] < oldest or years[-1] > latest):
        raise QueryError(f"{oldest}~{latest}년만 비교할 수 있습니다.")
    if trend:
        return Period(tuple(range(oldest, latest + 1)))
    if len(years) > 1:
        return Period(tuple(years))
    if "재작년" in question and not both:
        return Period((oldest, latest))
    if years:
        year = years[0]
        if year < latest and re.search(rf"{year}\s*년?\s*{_THAN}", question):
            return Period((year, latest))
        if year == oldest:
            raise QueryError(f"{oldest}년보다 이전 자료가 없어 증감을 계산할 수 없습니다.")
        return Period((year - 1, year))
    # '작년보다'는 가장 최근 사업보고서와 그 전 해의 비교
    return Period((latest - 1, latest))


def _source_rows(data_dir: Path, corp_code: str, basis: str, year: int, digest: str,
                 report_code: str = "11011") -> list[dict[str, Any]]:
    """저장한 원본. 해시가 다르면 사용하지 않음."""
    path = Path(data_dir) / "raw" / "full_financials" / str(year) / report_code / corp_code / basis / f"{digest}.json"
    try:
        content = path.read_bytes()
    except OSError:
        return []
    if hashlib.sha256(content).hexdigest() != digest:
        return []
    return [r for r in json.loads(content).get("list") or [] if isinstance(r, dict)]


def _row_hash(row: dict[str, Any]) -> str:
    return sha256(json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _amounts(row: dict[str, Any]) -> list[Decimal | None]:
    values = []
    for column in _COLUMNS:
        text, valid = normalize_amount(row.get(column))
        values.append(Decimal(text) if valid and text else None)
    return values


def _balanced(rows: list[dict[str, Any]]) -> list[bool]:
    """열별 자산 = 부채 + 자본 확인. 확인할 수 없는 열은 제외."""
    found: dict[str, list[Decimal | None]] = {}
    for rule in METRIC_RULES:
        if rule.code in _BALANCE:
            matched = [r for r in rows if match_metric({k: str(v) for k, v in r.items()}, rule)]
            if matched:
                found[rule.code] = _amounts(matched[0])
    result = []
    for column in range(len(_COLUMNS)):
        assets, debts, equity = (found.get(code, [None] * len(_COLUMNS))[column] for code in _BALANCE)
        result.append(None not in (assets, debts, equity) and abs(assets - debts - equity) <= 1)
    return result


def history_of(fact: dict[str, Any], basis: str, year: int, data_dir: Path) -> dict[int, Decimal]:
    """검증된 당기 금액과 같은 원본 행의 연도별 값."""
    columns: dict[str, list[Decimal | None]] = {}
    for item in fact["evidence"]:
        rows = _source_rows(data_dir, fact["corp_code"], basis, year, item["source_sha256"])
        row = next((r for r in rows if _row_hash(r) == item["row_sha256"]), None)
        if row is None:
            return {}
        values = _amounts(row)
        if values[0] != Decimal(item["amount"]):
            return {}
        if item["metric_code"] in _BALANCE:
            usable = _balanced(rows)
            values = [v if index == 0 or usable[index] else None for index, v in enumerate(values)]
        columns[item["metric_code"]] = values

    history: dict[int, Decimal] = {}
    metric = fact["metric_code"]
    for index in range(len(_COLUMNS)):
        if metric in DERIVED_DEPS:
            top, bottom = (columns[code][index] for code in DERIVED_DEPS[metric])
            if top is not None and bottom:
                history[year - index] = (top / bottom * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        elif columns[metric][index] is not None:
            history[year - index] = columns[metric][index]
    return history


def change_rate(metric: str, before: Decimal, after: Decimal) -> Decimal | None:
    """증가율(%). 비율 지표는 %p 차이. 0 이하에서 출발하면 계산하지 않음."""
    if metric in DERIVED_DEPS:
        return after - before
    if before <= 0 or after < 0:
        return None
    return ((after - before) / before * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def strip_period(question: str) -> str:
    """기간과 증감 표현을 지운 질문."""
    return re.sub(r"\s+", " ", _STRIP.sub(" ", question)).strip()


def mentions_past(question: str) -> bool:
    return bool(_WHEN.search(question))


def strip_when(question: str) -> str:
    """주제어는 두고 시점 표현만 삭제."""
    return re.sub(r"\s+", " ", _WHEN.sub(" ", question)).strip()


def _text(metric: str, value: Decimal) -> str:
    return f"{value:,.2f}%" if metric in DERIVED_DEPS else f"{value:,.0f}원"


def describe_change(metric: str, before: Decimal, after: Decimal) -> str:
    """증감 설명. 0 이하에서 출발하면 증가율을 내지 않음."""
    gap = after - before
    if metric in DERIVED_DEPS:
        return "변화 없음" if not gap else f"{abs(gap):,.2f}%p {'상승' if gap > 0 else '하락'}"
    if not gap:
        return "변화 없음"
    amount = f"{abs(gap):,.0f}원 {'증가' if gap > 0 else '감소'}"
    if metric in _PROFIT:
        if before < 0 < after:
            return f"흑자전환, {amount}"
        if after < 0 < before:
            return f"적자전환, {amount}"
        if before < 0 and after < 0:
            return f"적자 {'축소' if gap > 0 else '확대'}, {abs(gap):,.0f}원"
    rate = change_rate(metric, before, after)
    return amount if rate is None else f"{amount}, {rate:+,.2f}%"


def _request(repository: FinancialRepository, question: str, *, as_of: str, latest: int,
             choose: Callable[[str, tuple[Company, ...]], list[str]] | None) -> Request:
    """기간 표현을 지운 질문으로 최신 연도 조회 조건 구성."""
    cleaned = strip_period(question)
    roster = repository.list_companies(datetime.strptime(as_of, "%Y%m%d").date())
    if has_metric_alias(cleaned) or choose is None:
        return parse_question(cleaned, roster, as_of=as_of, default_year=latest)
    from dart_agent.agent.llm_financial import validate_plan

    companies = _select_companies(cleaned, roster)
    plan = {"intent": "financial_lookup", "companies": [c.stock_code for c in companies],
            "year": latest, "financial_basis": "unknown", "metrics": choose(cleaned, companies)}
    return validate_plan(cleaned, plan, roster, as_of=as_of, default_year=latest)


_RANKING = re.compile(r"더\s*(?:많이|크게|빨리)?\s*(?:늘|증가|성장|올|줄|감소)|순위|순으로|누가|어느|어디")
_DECREASE = re.compile(r"줄|감소|하락|내렸|떨어|낮은|적은")


def _both_bases(repository: FinancialRepository, question: str, period: Period,
                **options: Any) -> dict[str, Any]:
    """연결과 별도를 각각 비교해 함께 표시."""
    results = [answer_period(repository, re.sub(other, "", question, flags=re.I), period, **options)
               for other in (r"별도|(?<![A-Za-z])OFS(?![A-Za-z])", r"연결|(?<![A-Za-z])CFS(?![A-Za-z])")]
    return {**results[0], "question": question, "financial_basis": "CFS+OFS",
            "answer": "\n\n".join(r["answer"] for r in results),
            "facts": [fact for r in results for fact in r["facts"]],
            "notices": list(dict.fromkeys(n for r in results for n in r["notices"]))}


def rank_changes(question: str, metric: str, years: tuple[int, ...],
                 entries: list[tuple[str, dict[str, str]]], lacking: list[str] | None = None) -> list[str]:
    """회사별 증감 순위. entries는 (회사명, 연도별 값), lacking은 매출액 항목이 없는 회사명."""
    if lacking and not entries:
        return []
    first, last = str(years[0]), str(years[-1])
    rated, skipped = [], []
    for name, values in entries:
        rate = (change_rate(metric, Decimal(values[first]), Decimal(values[last]))
                if first in values and last in values else None)
        if rate is None:
            skipped.append(name)
        else:
            rated.append((name, rate))
    ascending = bool(_DECREASE.search(question))
    rated.sort(key=lambda item: item[1], reverse=not ascending)
    unit = "%p" if metric in DERIVED_DEPS else "%"
    kind = "변화" if metric in DERIVED_DEPS else "증가율"
    name = METRIC_NAMES.get(metric, "잉여현금흐름")
    lines = [f"\n{name} {kind} {'낮은' if ascending else '높은'} 순 ({first}→{last}년)"]
    lines += [f"  {number}위 {name}: {rate:+,.2f}{unit}" for number, (name, rate) in enumerate(rated, 1)]
    if skipped:
        lines.append(f"  · 계산할 수 없어 뺀 회사: {', '.join(skipped)}")
    if lacking:
        lines.append(f"  · 순위에서 뺀 회사: {', '.join(lacking)} ({NO_REVENUE})")
    return lines


def answer_period(repository: FinancialRepository, question: str, period: Period, *,
                  as_of: str = "20261221", default_year: int = 2025, data_dir: Path = Path("data"),
                  choose: Callable[[str, tuple[Company, ...]], list[str]] | None = None) -> dict[str, Any]:
    """최신 연도를 품질검증한 뒤 같은 원본의 이전 연도 값과 함께 답변."""
    if has_both_financial_bases(question):
        return _both_bases(repository, question, period, as_of=as_of, default_year=default_year,
                           data_dir=data_dir, choose=choose)
    request = _request(repository, question, as_of=as_of, latest=default_year, choose=choose)
    request = replace(request, notices=tuple(n for n in request.notices if not n.startswith("사업연도가")))
    base = answer_question(repository, question, as_of=as_of, default_year=default_year,
                           request_override=request)
    basis, years = base["financial_basis"], period.years
    labels = {"CFS": "연결(CFS)", "OFS": "별도(OFS)", "MIXED": "연결·별도 혼합"}
    title = " → ".join(f"{y}년" for y in years)
    lines = [f"{title} {labels[basis]} {'비교' if len(years) > 1 else '재무지표'}"]
    facts: list[dict[str, Any]] = []
    current = None
    for fact in base["facts"]:
        company = next(c for c in request.companies if c.corp_code == fact["corp_code"])
        metric = fact["metric_code"]
        # 별도로 바꿔 조회한 회사의 원본 위치
        own = fact.get("financial_basis", basis)
        if company != current:
            tag = f" · {labels[own]}" if basis == "MIXED" else ""
            lines.append(f"\n{company.corp_name}({company.stock_code}){tag}")
            current = company
        name = METRIC_NAMES[metric]
        if not fact.get("available"):
            lines.append(f"- {name}: {unavailable_text(fact['reason'])}")
            facts.append(fact)
            continue
        history = history_of(fact, own, default_year, data_dir)
        known = [y for y in years if y in history]
        if not known or len(known) < len(years) and len(years) == 1:
            reason = "원본에서 이전 연도 값을 확인할 수 없음"
            lines.append(f"- {name}: 조회 불가 ({reason})")
            facts.append({"corp_code": company.corp_code, "stock_code": company.stock_code,
                          "metric_code": metric, "available": False, "reason": reason})
            continue
        shown = " → ".join(f"{y}년 {_text(metric, history[y]) if y in history else '확인 불가'}" for y in years)
        lines.append(f"- {name}: {shown}")
        for before, after in zip(known, known[1:]):
            span = f"{before}→{after}년 " if len(years) > 2 else ""
            lines.append(f"  · {span}{describe_change(metric, history[before], history[after])}")
        facts.append({**fact, "value": str(history[known[-1]]),
                      "values": {str(y): str(history[y]) for y in known}})
    if len(years) > 1 and len(request.companies) > 1 and _RANKING.search(question):
        if basis == "MIXED":
            lines.append("\n연결과 별도가 섞여 있어 순위를 매기지 않습니다.")
        else:
            names = {c.corp_code: c.corp_name for c in request.companies}
            for metric in request.metrics:
                own = [f for f in facts if f["metric_code"] == metric]
                entries = [(names[f["corp_code"]], f.get("values") or {}) for f in own if not lacks_revenue(f)]
                lines += rank_changes(question, metric, years, entries,
                                      [names[f["corp_code"]] for f in own if lacks_revenue(f)])
    lines += alternative_lines(request.companies, facts, f"{years[-1]}년")
    links = sorted({url for fact in facts for url in fact.get("sources", [])})
    if links:
        lines.append("\n출처 (OpenDART 사업보고서):")
        lines.extend(f"- {url}" for url in links)
    notices = list(base["notices"])
    if years[0] < default_year:
        notices.append(f"{default_year}년 이전 금액은 {default_year}년 사업보고서에 함께 실린 값이며, "
                       "당시 보고서의 값과 다를 수 있습니다.")
    if notices:
        lines.append("\n기준: " + " ".join(notices))
    return {**base, "year": years[-1], "years": list(years), "answer": "\n".join(lines),
            "facts": facts, "notices": notices, "comparisons": [], "rankings": []}
