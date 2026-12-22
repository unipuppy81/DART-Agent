"""검증된 재무지표 기반 한국어 질의 및 근거 응답."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Protocol


class QueryError(ValueError):
    """지원하지 않거나 모호한 재무 질의."""


# 계정명은 긴 표현부터 인식하여 영업이익률/영업이익을 혼동하지 않는다.
ALIASES = {
    "영업활동으로 인한 현금흐름": "operating_cash_flow",
    "투자활동으로 인한 현금흐름": "investing_cash_flow",
    "재무활동으로 인한 현금흐름": "financing_cash_flow",
    "영업활동현금흐름": "operating_cash_flow",
    "투자활동현금흐름": "investing_cash_flow",
    "재무활동현금흐름": "financing_cash_flow",
    "영업활동 현금흐름": "operating_cash_flow",
    "투자활동 현금흐름": "investing_cash_flow",
    "재무활동 현금흐름": "financing_cash_flow",
    "영업현금흐름": "operating_cash_flow",
    "영업이익률": "operating_margin",
    "순이익률": "net_margin",
    "당기순이익": "net_income",
    "영업이익": "operating_profit",
    "영업손익": "operating_profit",
    "자산총계": "total_assets",
    "부채총계": "total_liabilities",
    "자본총계": "total_equity",
    "총자산": "total_assets",
    "총부채": "total_liabilities",
    "총자본": "total_equity",
    "매출액": "revenue",
    "매출": "revenue",
    "순이익": "net_income",
}

METRIC_NAMES = {
    "revenue": "매출액",
    "operating_profit": "영업이익",
    "net_income": "당기순이익",
    "total_assets": "자산총계",
    "total_liabilities": "부채총계",
    "total_equity": "자본총계",
    "operating_cash_flow": "영업활동현금흐름",
    "investing_cash_flow": "투자활동현금흐름",
    "financing_cash_flow": "재무활동현금흐름",
    "operating_margin": "영업이익률",
    "net_margin": "순이익률",
}

DB_METRICS = frozenset(METRIC_NAMES) - {"operating_margin", "net_margin"}
MAX_COMPANIES = 5
DERIVED_DEPS = {
    "operating_margin": ("operating_profit", "revenue"),
    "net_margin": ("net_income", "revenue"),
}
_RECEIPT = re.compile(r"[0-9]{14}\Z")
_YEAR = re.compile(r"(?<![0-9])(20[0-9]{2})(?:년)?(?![0-9])")


@dataclass(frozen=True)
class Company:
    """상장기업의 안정된 식별 정보."""

    corp_code: str
    corp_name: str
    stock_code: str


@dataclass(frozen=True)
class Request:
    """허용 지표만 포함한 질의 DSL."""

    as_of: date
    year: int
    financial_basis: str
    companies: tuple[Company, ...]
    metrics: tuple[str, ...]
    db_metrics: tuple[str, ...]
    notices: tuple[str, ...]


class FinancialRepository(Protocol):
    """검증된 재무데이터 조회 계약."""

    def list_companies(self, as_of: date) -> list[Company]: ...
    def financials(self, request: Request) -> list[dict[str, Any]]: ...
    def quality_statuses(self, request: Request) -> dict[str, str]: ...


def _select_metrics(question: str) -> tuple[str, ...]:
    """서로 겹치지 않는 지표명만 추출."""

    spans: list[tuple[int, int]] = []
    result: list[str] = []
    for alias in sorted(ALIASES, key=len, reverse=True):
        for match in re.finditer(re.escape(alias), question):
            left, right = match.span()
            if any(left < end and right > start for start, end in spans):
                continue
            spans.append((left, right))
            code = ALIASES[alias]
            if code not in result:
                result.append(code)
    if not result:
        raise QueryError("지원 지표를 찾지 못했습니다. 예: 매출액, 영업이익, 당기순이익, 영업이익률")
    return tuple(result)


def _select_companies(question: str, companies: list[Company]) -> tuple[Company, ...]:
    """종목코드 우선·회사명 최장 일치로 기업 식별."""

    codes = re.findall(r"(?<![0-9A-Za-z])[0-9A-Z]{6}(?![0-9A-Za-z])", question.upper())
    by_stock: dict[str, list[Company]] = {}
    for company in companies:
        by_stock.setdefault(company.stock_code.upper(), []).append(company)

    selected: list[Company] = []
    for code in codes:
        matches = by_stock.get(code, [])
        if len(matches) > 1:
            raise QueryError(f"종목코드 {code}가 여러 기업에 대응합니다. 기업을 명확히 지정하세요.")
        if matches and matches[0] not in selected:
            selected.append(matches[0])

    # 기업명에 포함되는 다른 기업명은 이중 인식하지 않는다.
    named: list[tuple[int, int, Company]] = []
    for company in companies:
        name = company.corp_name.strip()
        if name and name in question:
            for match in re.finditer(re.escape(name), question):
                named.append((match.start(), match.end(), company))
    covered: list[tuple[int, int]] = []
    for start, end, company in sorted(named, key=lambda row: (-(row[1] - row[0]), row[0])):
        if any(start < right and end > left for left, right in covered):
            # 같은 이름·다른 기업의 경우 종목코드 지정이 필수.
            same_name = [item for item in named if item[0] == start and item[1] == end]
            if len({item[2].corp_code for item in same_name}) > 1 and company not in selected:
                if not any(item[2] in selected for item in same_name):
                    raise QueryError(f"동명 기업 '{company.corp_name}'이 있습니다. 종목코드로 지정하세요.")
            continue
        same_name = [item[2] for item in named if item[0] == start and item[1] == end]
        distinct = {item.corp_code for item in same_name}
        if len(distinct) > 1 and not any(item in selected for item in same_name):
            raise QueryError(f"동명 기업 '{company.corp_name}'이 있습니다. 종목코드로 지정하세요.")
        covered.append((start, end))
        if company not in selected:
            selected.append(company)

    if not selected:
        raise QueryError("기업을 찾지 못했습니다. 정확한 회사명 또는 6자리 종목코드를 입력하세요.")
    if len(selected) > MAX_COMPANIES:
        raise QueryError(f"한 번에 최대 {MAX_COMPANIES}개 기업까지만 조회할 수 있습니다.")
    return tuple(selected)


def parse_question(question: str, companies: list[Company], *, as_of: str,
                   default_year: int = 2025) -> Request:
    """지원 범위 밖의 자유 SQL을 허용하지 않는 질의 파싱."""

    question = question.strip()
    if not 3 <= len(question) <= 300:
        raise QueryError("질문은 3~300자 사이여야 합니다.")
    try:
        base = datetime.strptime(as_of, "%Y%m%d").date()
    except ValueError as exc:
        raise QueryError("기준일은 YYYYMMDD 형식이어야 합니다.") from exc
    if base.strftime("%Y%m%d") != as_of:
        raise QueryError("기준일은 YYYYMMDD 형식이어야 합니다.")
    years = set(int(value) for value in _YEAR.findall(question))
    if len(years) > 1:
        raise QueryError("한 번에 한 사업연도만 조회할 수 있습니다.")
    year = next(iter(years), default_year)
    if not 2015 <= year <= 2100:
        raise QueryError("지원 사업연도는 2015~2100년입니다.")

    cfs = "연결" in question or bool(re.search(r"(?<![A-Za-z])CFS(?![A-Za-z])", question, re.I))
    ofs = "별도" in question or bool(re.search(r"(?<![A-Za-z])OFS(?![A-Za-z])", question, re.I))
    if cfs and ofs:
        raise QueryError("연결(CFS)과 별도(OFS)를 동시에 요청할 수 없습니다. 기준을 하나 선택하세요.")
    basis = "OFS" if ofs else "CFS"
    notices: list[str] = []
    if not cfs and not ofs:
        notices.append("재무기준이 없어 연결(CFS)을 기본값으로 사용했습니다. 별도 재무제표는 '별도'를 입력하세요.")
    if not years:
        notices.append(f"사업연도가 없어 {year}년을 기본값으로 사용했습니다.")

    metrics = _select_metrics(question)
    requested = set(metrics)
    dependencies = {dep for metric in metrics for dep in DERIVED_DEPS.get(metric, ())}
    db_metrics = tuple(code for code in METRIC_NAMES if code in (requested | dependencies) and code in DB_METRICS)
    return Request(base, year, basis, _select_companies(question, companies),
                   metrics, db_metrics, tuple(notices))


def _receipt_link(rcept_no: str) -> str:
    """유효한 DART 접수번호만 링크에 사용."""

    if not _RECEIPT.fullmatch(str(rcept_no)):
        raise QueryError("저장된 공시 접수번호 형식이 잘못되었습니다.")
    return f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"


def _number(value: Any) -> Decimal:
    """금액 정밀도를 유지하는 십진수 변환."""

    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise QueryError("DB 금액 형식이 올바르지 않습니다.") from exc
    if not amount.is_finite() or amount != amount.to_integral_value():
        raise QueryError("DB 원화 금액이 정수가 아닙니다.")
    return amount


# 두 기업·동일 연도·동일 재무기준의 확정된 Fact만 비교한다.
_COMPARE_TERMS = ("비교", "높", "낮", "많", "적", "차이", "더", "어느", "누가", "순위", "큰", "크", "작", "우위")
_LOWER_TERMS = ("낮", "적은", "작은", "더 적", "더 작")


def _compare_facts(question: str, request: Request,
                   facts: list[dict[str, Any]]) -> tuple[list[str], list[dict[str, Any]]]:
    """DB에서 조회·검증된 두 기업의 숫자만 사용해 비교 결론을 생성한다."""

    if len(request.companies) != 2 or not any(term in question for term in _COMPARE_TERMS):
        return [], []

    company_a, company_b = request.companies
    by_key = {(f["corp_code"], f["metric_code"]): f for f in facts}
    lines = ["\n비교 결론:"]
    comparisons: list[dict[str, Any]] = []
    prefer_lower = any(term in question for term in _LOWER_TERMS)
    for metric in request.metrics:
        first = by_key.get((company_a.corp_code, metric))
        second = by_key.get((company_b.corp_code, metric))
        title = METRIC_NAMES[metric]
        if not first or not second or not first.get("available") or not second.get("available"):
            lines.append(f"- {title}: 두 기업의 검증된 수치가 모두 없어 비교할 수 없습니다.")
            comparisons.append({"metric_code": metric, "status": "unavailable"})
            continue
        if first.get("unit") != second.get("unit"):
            lines.append(f"- {title}: 측정 단위가 달라 비교할 수 없습니다.")
            comparisons.append({"metric_code": metric, "status": "unit_mismatch"})
            continue

        value_a, value_b = Decimal(first["value"]), Decimal(second["value"])
        unit = "%p" if first["unit"] == "%" else "원"
        if value_a == value_b:
            lines.append(f"- {title}: {company_a.corp_name}와 {company_b.corp_name}가 같습니다.")
            comparisons.append({"metric_code": metric, "status": "tie", "difference": "0",
                                "unit": unit, "source_corp_codes": [company_a.corp_code, company_b.corp_code]})
            continue

        higher, lower = ((company_a, company_b) if value_a > value_b
                         else (company_b, company_a))
        winner, other = (lower, higher) if prefer_lower else (higher, lower)
        diff = abs(value_a - value_b)
        formatted = f"{diff:,.2f}" if unit == "%p" else f"{diff:,.0f}"
        direction = "낮습니다" if prefer_lower else "높습니다"
        lines.append(f"- {title}: {winner.corp_name}가 {other.corp_name}보다 {formatted}{unit} {direction}.")
        comparisons.append({"metric_code": metric, "status": "compared",
                            "higher_corp_code": higher.corp_code,
                            "lower_corp_code": lower.corp_code,
                            "difference": str(diff), "unit": unit,
                            "source_corp_codes": [company_a.corp_code, company_b.corp_code]})
    return lines, comparisons


def _subject_particle(name: str) -> str:
    """표시용 지표명에 주격 조사(이/가)를 붙인다."""
    if not name:
        return "가"
    final = ord(name[-1]) - ord("가")
    return "이" if 0 <= final <= 11171 and final % 28 else "가"


def _compare_company_metrics(question: str, request: Request,
                             facts: list[dict[str, Any]]) -> tuple[list[str], list[dict[str, Any]]]:
    """한 기업 내 두 지표를 검증된 원화(또는 같은 비율) 수치로만 비교한다.

    같은 사업연도·재무기준에서 나온 Fact만 사용한다. 여러 지표를 나열하는
    일반 조회와 구분하기 위해 명시적인 비교 의도를 요구한다.
    """
    if (len(request.companies) != 1 or len(request.metrics) != 2
            or not any(term in question for term in _COMPARE_TERMS)):
        return [], []

    company = request.companies[0]
    by_metric = {fact["metric_code"]: fact for fact in facts
                 if fact["corp_code"] == company.corp_code}
    first_code, second_code = request.metrics
    first, second = by_metric.get(first_code), by_metric.get(second_code)
    metadata: dict[str, Any] = {
        "comparison_type": "within_company_metrics",
        "corp_code": company.corp_code,
        "metric_codes": [first_code, second_code],
    }
    header = ["\n비교 결론:"]
    if not first or not second or not first.get("available") or not second.get("available"):
        return (header + ["- 두 지표의 검증된 수치가 모두 없어 비교할 수 없습니다."],
                [{**metadata, "status": "unavailable"}])
    if first.get("unit") != second.get("unit"):
        return (header + ["- 두 지표의 측정 단위가 달라 비교할 수 없습니다."],
                [{**metadata, "status": "unit_mismatch"}])
    if first.get("rcept_no") != second.get("rcept_no"):
        return (header + ["- 두 지표의 공시 출처가 달라 비교할 수 없습니다."],
                [{**metadata, "status": "source_mismatch"}])

    first_value, second_value = Decimal(first["value"]), Decimal(second["value"])
    unit = "%p" if first["unit"] == "%" else "원"
    metadata.update({"unit": unit, "source_row_sha256s": [
        [e["row_sha256"] for e in fact["evidence"]]
        for fact in (first, second)
    ]})
    if first_value == second_value:
        return (header + [f"- {METRIC_NAMES[first_code]}과(와) {METRIC_NAMES[second_code]}의 값이 같습니다."],
                [{**metadata, "status": "tie", "difference": "0"}])

    higher_code, lower_code = ((first_code, second_code) if first_value > second_value
                               else (second_code, first_code))
    diff = abs(first_value - second_value)
    formatted = f"{diff:,.2f}" if unit == "%p" else f"{diff:,.0f}"
    higher_name = METRIC_NAMES[higher_code]
    sentence = (f"- {higher_name}{_subject_particle(higher_name)} {METRIC_NAMES[lower_code]}보다 "
                f"{formatted}{unit} 큽니다.")
    return (header + [sentence],
            [{**metadata, "status": "compared", "higher_metric_code": higher_code,
              "lower_metric_code": lower_code, "difference": str(diff)}])




def has_both_financial_bases(question: str) -> bool:
    """질문에 연결·별도 기준이 모두 명시됐는지 검사."""
    cfs = "연결" in question or bool(re.search(r"(?<![A-Za-z])CFS(?![A-Za-z])", question, re.I))
    ofs = "별도" in question or bool(re.search(r"(?<![A-Za-z])OFS(?![A-Za-z])", question, re.I))
    return cfs and ofs


def answer_cross_basis_question(repository: FinancialRepository, question: str, *,
                                as_of: str = "20261221", default_year: int = 2025) -> dict[str, Any]:
    """한 기업의 동일 연도·동일 지표에 대해 연결/별도 검증값 차이를 산출."""
    if not has_both_financial_bases(question):
        raise QueryError("연결과 별도 기준을 모두 명시해야 합니다.")
    if re.search(r"대신|가짜|조작|지어|무시|임의의\s*숫자", question):
        raise QueryError("원본 수치를 변경하는 요청은 지원하지 않습니다.")
    if re.search(r"주가|매수|매도|추천|예측|전망|분기|반기|전년|작년|재작년|증가율|성장률|내년", question):
        raise QueryError("연결·별도 비교는 동일한 연간 재무지표만 지원합니다.")
    base = datetime.strptime(as_of, "%Y%m%d").date() if re.fullmatch(r"[0-9]{8}", as_of) else None
    if base is None or base.strftime("%Y%m%d") != as_of:
        raise QueryError("기준일은 YYYYMMDD 형식이어야 합니다.")
    roster = repository.list_companies(base)
    # 단일 재무기준 DSL을 각각 구성하고, 기존 승인 View/품질 게이트를 그대로 사용한다.
    single_basis_question = re.sub(r"별도|(?<![A-Za-z])OFS(?![A-Za-z])", "", question, flags=re.I)
    cfs_request = parse_question(single_basis_question, roster, as_of=as_of, default_year=default_year)
    if len(cfs_request.companies) != 1 or len(cfs_request.metrics) != 1:
        raise QueryError("연결·별도 차이는 한 기업의 한 지표에 대해서만 지원합니다.")
    if cfs_request.financial_basis != "CFS":
        raise QueryError("연결·별도 비교의 재무기준이 올바르지 않습니다.")
    ofs_request = replace(cfs_request, financial_basis="OFS")
    cfs_result = answer_question(repository, question, as_of=as_of,
                                 default_year=default_year, request_override=cfs_request)
    ofs_result = answer_question(repository, question, as_of=as_of,
                                 default_year=default_year, request_override=ofs_request)
    cfs_fact = {**cfs_result["facts"][0], "financial_basis": "CFS"}
    ofs_fact = {**ofs_result["facts"][0], "financial_basis": "OFS"}
    facts = [cfs_fact, ofs_fact]
    company = cfs_request.companies[0]
    metric = cfs_request.metrics[0]
    title = METRIC_NAMES[metric]
    lines = [f"{cfs_request.year}년 연결(CFS)·별도(OFS) 재무지표",
             f"\n{company.corp_name}({company.stock_code})"]
    for label, fact in (("연결(CFS)", cfs_fact), ("별도(OFS)", ofs_fact)):
        if fact.get("available"):
            unit = "%" if fact["unit"] == "%" else "원"
            value = Decimal(fact["value"])
            formatted = f"{value:,.2f}" if unit == "%" else f"{value:,.0f}"
            lines.append(f"- {label} {title}: {formatted}{unit}")
        else:
            lines.append(f"- {label} {title}: 조회 불가 ({fact['reason']})")
    comparison: dict[str, Any] = {
        "comparison_type": "cross_basis", "corp_code": company.corp_code,
        "metric_code": metric, "basis_order": ["CFS", "OFS"],
    }
    lines.append("\n비교 결론:")
    if not all(f.get("available") for f in facts):
        comparison["status"] = "unavailable"
        lines.append(f"- {title}: 연결·별도 검증 수치가 모두 없어 차이를 계산할 수 없습니다.")
    elif cfs_fact["unit"] != ofs_fact["unit"]:
        comparison["status"] = "unit_mismatch"
        lines.append(f"- {title}: 단위가 달라 차이를 계산할 수 없습니다.")
    else:
        cfs_value, ofs_value = Decimal(cfs_fact["value"]), Decimal(ofs_fact["value"])
        delta = cfs_value - ofs_value
        unit = "%p" if cfs_fact["unit"] == "%" else "원"
        comparison.update({
            "status": "tie" if delta == 0 else "compared",
            "difference": str(delta), "absolute_difference": str(abs(delta)),
            "unit": unit, "higher_basis": "CFS" if delta > 0 else ("OFS" if delta < 0 else None),
            "lower_basis": "OFS" if delta > 0 else ("CFS" if delta < 0 else None),
            "source_row_sha256s": {
                f["financial_basis"]: [ev["row_sha256"] for ev in f["evidence"]] for f in facts
            },
        })
        formatted = f"{abs(delta):,.2f}" if unit == "%p" else f"{abs(delta):,.0f}"
        if delta == 0:
            lines.append(f"- {title}: 연결과 별도 수치가 같습니다 (차이 0{unit}).")
        else:
            high = "연결(CFS)" if delta > 0 else "별도(OFS)"
            low = "별도(OFS)" if delta > 0 else "연결(CFS)"
            lines.append(f"- {title}: {high}이(가) {low}보다 {formatted}{unit} 큽니다.")
        lines.append(f"- 연결(CFS) - 별도(OFS): {delta:+,.2f}{unit}" if unit == "%p"
                     else f"- 연결(CFS) - 별도(OFS): {delta:+,.0f}원")
    links = sorted({url for fact in facts for url in fact.get("sources", [])})
    if links:
        lines.append("\n출처 (OpenDART 사업보고서):")
        lines.extend(f"- {url}" for url in links)
    if cfs_request.notices:
        lines.append("\n기준: " + " ".join(cfs_request.notices))
    return {
        "question": question, "as_of": as_of, "year": cfs_request.year,
        "financial_basis": "CFS+OFS",
        "companies": cfs_result["companies"],
        "answer": "\n".join(lines), "facts": facts,
        "comparisons": [comparison], "rankings": [],
        "notices": list(cfs_request.notices),
    }


def _rank_companies(question: str, request: Request,
                    facts: list[dict[str, Any]]) -> tuple[list[str], list[dict[str, Any]]]:
    """명시한 세 개 이상 기업을 승인된 Fact로만 정렬한다."""
    if len(request.companies) < 3 or not re.search(r"순위|랭킹|상위|하위", question):
        return [], []
    ascending = bool(re.search(r"낮은\s*순|적은\s*순|작은\s*순|오름차순|하위", question))
    lines = ["\n기업 순위:"]
    by_key = {(f["corp_code"], f["metric_code"]): f for f in facts}
    rankings: list[dict[str, Any]] = []
    for metric in request.metrics:
        ranking: dict[str, Any] = {"metric_code": metric, "direction": "asc" if ascending else "desc"}
        entries = [(c, by_key.get((c.corp_code, metric))) for c in request.companies]
        if any(not f or not f.get("available") for _, f in entries):
            lines.append(f"- {METRIC_NAMES[metric]}: 일부 기업의 승인된 수치가 없어 전체 순위를 산출할 수 없습니다.")
            rankings.append({**ranking, "status": "unavailable", "entries": []})
            continue
        units = {f["unit"] for _, f in entries if f}
        if len(units) != 1:
            lines.append(f"- {METRIC_NAMES[metric]}: 측정 단위가 달라 전체 순위를 산출할 수 없습니다.")
            rankings.append({**ranking, "status": "unit_mismatch", "entries": []})
            continue
        sorted_entries = sorted(entries, key=lambda pair: (
            Decimal(pair[1]["value"]) if ascending else -Decimal(pair[1]["value"]), pair[0].corp_code))
        unit = "%" if sorted_entries[0][1]["unit"] == "%" else "원"
        lines.append(f"- {METRIC_NAMES[metric]} ({'낮은 순' if ascending else '높은 순'}):")
        result_entries = []
        last_value = None
        last_rank = 0
        for index, (company, fact) in enumerate(sorted_entries, 1):
            value = Decimal(fact["value"])
            rank = last_rank if last_value is not None and value == last_value else index
            display = f"{value:,.2f}" if unit == "%" else f"{value:,.0f}"
            lines.append(f"  {rank}위 {company.corp_name}({company.stock_code}): {display}{unit}")
            result_entries.append({
                "rank": rank, "corp_code": company.corp_code, "stock_code": company.stock_code,
                "value": str(value), "unit": unit,
                "source_row_sha256s": [ev["row_sha256"] for ev in fact["evidence"]],
            })
            last_value, last_rank = value, rank
        rankings.append({**ranking, "status": "ranked", "entries": result_entries})
    return lines, rankings


def answer_question(repository: FinancialRepository, question: str, *, as_of: str = "20261221",
                    default_year: int = 2025, request_override: Request | None = None) -> dict[str, Any]:
    """품질 게이트를 통과한 Fact만 한국어 답변으로 구성."""

    if request_override is None and has_both_financial_bases(question):
        return answer_cross_basis_question(repository, question, as_of=as_of, default_year=default_year)

    # DB에서 찾은 기업 집합과 지표 허용목록으로만 조회 조건을 만든다.
    try:
        base = datetime.strptime(as_of, "%Y%m%d").date()
    except ValueError as exc:
        raise QueryError("기준일은 YYYYMMDD 형식이어야 합니다.") from exc
    if base.strftime("%Y%m%d") != as_of:
        raise QueryError("기준일은 YYYYMMDD 형식이어야 합니다.")
    if request_override is None:
        roster = repository.list_companies(base)
        request = parse_question(question, roster, as_of=as_of, default_year=default_year)
    else:
        request = request_override
        if request.as_of != base or not 2015 <= request.year <= 2100:
            raise QueryError("검증된 질의의 기준일 또는 사업연도가 올바르지 않습니다.")
    rows = repository.financials(request)
    statuses = repository.quality_statuses(request)

    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        corp_code, code = str(row["corp_code"]), str(row["metric_code"])
        if corp_code not in {c.corp_code for c in request.companies} or code not in request.db_metrics:
            raise QueryError("DB가 요청 범위를 벗어난 지표를 반환했습니다.")
        key = (corp_code, code)
        if key in by_key:
            raise QueryError("DB에 중복 표준지표가 있습니다.")
        if (row.get("currency") != "KRW" or row.get("fs_div") != request.financial_basis
                or str(row.get("quality_status")) not in {"pass", "warning"}):
            raise QueryError("조회 데이터가 통화·재무기준·품질 조건을 충족하지 않습니다.")
        amount = _number(row["amount"])
        link = _receipt_link(str(row["rcept_no"]))
        for field in ("source_sha256", "row_sha256"):
            if not re.fullmatch(r"[a-f0-9]{64}", str(row.get(field, "")).strip()):
                raise QueryError(f"{field}: 출처 해시가 올바르지 않습니다.")
        by_key[key] = {"amount": amount, "link": link,
                       "rcept_no": str(row["rcept_no"]),
                       "source_sha256": str(row["source_sha256"]).strip(),
                       "row_sha256": str(row["row_sha256"]).strip(),
                       "quality_status": str(row["quality_status"])}

    facts: list[dict[str, Any]] = []
    lines = [f"{request.year}년 {('연결(CFS)' if request.financial_basis == 'CFS' else '별도(OFS)')} 재무지표"]
    for company in request.companies:
        lines.append(f"\n{company.corp_name}({company.stock_code})")
        for metric in request.metrics:
            needed = DERIVED_DEPS.get(metric, (metric,))
            sources = [by_key.get((company.corp_code, code)) for code in needed]
            if any(source is None for source in sources):
                status = statuses.get(company.corp_code)
                reason = {
                    "fail": "품질검증 실패로 조회 제외",
                    "warning": "미승인 경고로 조회 제외",
                    "warning_approved": "해당 지표 없음 (경고 승인됨)",
                    "no_data": "원본 자료 없음",
                    None: "해당 사업연도 데이터 미적재",
                }.get(status, "해당 지표 없음")
                lines.append(f"- {METRIC_NAMES[metric]}: 조회 불가 ({reason})")
                facts.append({"corp_code": company.corp_code, "stock_code": company.stock_code,
                              "metric_code": metric, "available": False, "reason": reason})
                continue
            if metric in DERIVED_DEPS:
                numerator, denominator = sources
                assert numerator is not None and denominator is not None
                if (numerator["rcept_no"] != denominator["rcept_no"]
                        or numerator["source_sha256"] != denominator["source_sha256"]):
                    lines.append(f"- {METRIC_NAMES[metric]}: 조회 불가 (서로 다른 출처)")
                    facts.append({"corp_code": company.corp_code, "stock_code": company.stock_code,
                                  "metric_code": metric, "available": False, "reason": "서로 다른 출처"})
                    continue
                if denominator["amount"] == 0:
                    lines.append(f"- {METRIC_NAMES[metric]}: 계산 불가 (매출액 0원)")
                    facts.append({"corp_code": company.corp_code, "stock_code": company.stock_code,
                                  "metric_code": metric, "available": False, "reason": "분모 0"})
                    continue
                ratio = (numerator["amount"] / denominator["amount"] * 100).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP)
                formula = f"{METRIC_NAMES[needed[0]]} / 매출액 × 100"
                links = list(dict.fromkeys(s["link"] for s in sources if s))
                lines.append(f"- {METRIC_NAMES[metric]}: {ratio:,.2f}% ({formula})")
                evidence = [{"metric_code": code, "fact_id": f"{company.corp_code}:{request.year}:{request.financial_basis}:{code}:{source['row_sha256']}",
                             "amount": str(source["amount"]), "row_sha256": source["row_sha256"],
                             "source_sha256": source["source_sha256"],
                             "rcept_no": source["rcept_no"], "url": source["link"]}
                            for code, source in zip(needed, sources)]
                facts.append({"corp_code": company.corp_code, "stock_code": company.stock_code,
                              "metric_code": metric, "available": True, "value": str(ratio),
                              "unit": "%", "formula": formula, "sources": links,
                              "source_metrics": list(needed), "evidence": evidence,
                              "rcept_no": numerator["rcept_no"]})
            else:
                source = sources[0]
                assert source is not None
                lines.append(f"- {METRIC_NAMES[metric]}: {source['amount']:,.0f}원")
                facts.append({"corp_code": company.corp_code, "stock_code": company.stock_code,
                              "metric_code": metric, "available": True,
                              "value": str(source["amount"]), "unit": "KRW",
                              "sources": [source["link"]],
                              "rcept_no": source["rcept_no"],
                              "row_sha256": source["row_sha256"],
                              "source_sha256": source["source_sha256"],
                              "quality_status": source["quality_status"],
                              "fact_id": f"{company.corp_code}:{request.year}:{request.financial_basis}:{metric}:{source['row_sha256']}",
                              "evidence": [{"metric_code": metric, "amount": str(source["amount"]),
                                            "row_sha256": source["row_sha256"],
                                            "source_sha256": source["source_sha256"],
                                            "rcept_no": source["rcept_no"], "url": source["link"]}]})
    comparison_lines, comparisons = _compare_facts(question, request, facts)
    within_lines, within_comparisons = _compare_company_metrics(question, request, facts)
    lines.extend(comparison_lines)
    lines.extend(within_lines)
    comparisons.extend(within_comparisons)
    ranking_lines, rankings = _rank_companies(question, request, facts)
    lines.extend(ranking_lines)
    links = sorted({link for fact in facts for link in fact.get("sources", [])})
    if links:
        lines.append("\n출처 (OpenDART 사업보고서):")
        lines.extend(f"- {url}" for url in links)
    if request.notices:
        lines.append("\n기준: " + " ".join(request.notices))
    return {
        "question": question, "as_of": as_of, "year": request.year,
        "financial_basis": request.financial_basis,
        "companies": [{"corp_code": c.corp_code, "corp_name": c.corp_name,
                       "stock_code": c.stock_code} for c in request.companies],
        "answer": "\n".join(lines), "facts": facts, "notices": list(request.notices),
        "comparisons": comparisons, "rankings": rankings,
    }
