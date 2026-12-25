"""검증된 재무지표 기반 한국어 질의 및 근거 응답."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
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
    "갚아야 할 돈": "total_liabilities",
    "갚아야 하는 돈": "total_liabilities",
    "갚을 돈": "total_liabilities",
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
# 품질검증을 통과했는데 매출액만 없는 회사
NO_REVENUE = "매출액 항목을 쓰지 않는 금융회사"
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
    basis_default: bool = False
    report_code: str = "11011"
    period: str = "annual"


class FinancialRepository(Protocol):
    """검증된 재무데이터 조회 계약."""

    def list_companies(self, as_of: date) -> list[Company]: ...
    def financials(self, request: Request) -> list[dict[str, Any]]: ...
    def quality_statuses(self, request: Request) -> dict[str, str]: ...


# 띄어 쓴 지표명도 인식하고 긴 표현을 우선한다.
_ALIAS_PATTERN = re.compile("|".join(
    r"\s*".join(map(re.escape, alias.replace(" ", ""))) for alias in sorted(ALIASES, key=len, reverse=True)))
_ALIAS_CODES = {alias.replace(" ", ""): code for alias, code in ALIASES.items()}
# 지표명 바로 뒤에 붙을 수 있는 조사와 표현. 그 밖의 글자가 붙으면 다른 계정명이다.
_METRIC_SUFFIX = re.compile(
    r"(?!이익|이자)(?:은|는|이|가|을|를|의|도|만|과|와|랑|하고|및|에|으로|로|보다|부터|까지|나|며|인|고|"
    r"야|요|좀|얼마|순위|순으로|비교|차이|규모|현황|실적|총액|합계|기준|대비|높|낮|많|적|크|큰|작|알려|"
    r"매출|영업|당기|순이익|자산|부채|자본|투자|재무|연결|별도)")
_METRIC_PREFIX = re.compile(r"(?:차감전|세전|세후|지배|비지배|귀속|지분|계속|중단|주당|해외|국내|수출|내수|부문|기타)\s*$")
_RATIO = re.compile(r"비율|비중|퍼센트|(?:몇|\d)\s*프로|%")
_RATIO_CODES = {frozenset({"revenue", "operating_profit"}): "operating_margin",
                frozenset({"revenue", "net_income"}): "net_margin"}
_MONTH = re.compile(r"(?<!\d)(?:0?[1-9]|1[0-2])\s*월(?!\s*결산)|월별|월간|한\s*달")
_YEAR_END = re.compile(r"12\s*월\s*(?:말|31\s*일)")
_CURRENCY = re.compile(r"달러|엔화|유로화|위안화|(?<![A-Za-z])(?:USD|JPY|EUR|CNY)(?![A-Za-z])", re.I)
_SEGMENT = re.compile(
    r"(?:지역|국가|부문|사업부|제품|품목)\s*별|"
    r"(?<![가-힣])(?:지역|해외|국내|수출|내수|유럽|미국|중국|일본|아시아|북미|부문|사업부)\s*(?:에서의?|시장|법인|쪽)?\s*(?:매출|영업\s*이익)")
_OTHER_METRIC = re.compile(
    r"매출\s*원가|매출\s*총\s*이익|매출\s*채권|자본금|잉여금|부채\s*비율|유동\s*비율|유동\s*(?:자산|부채)|"
    r"영업\s*외|연구\s*개발비|판관비|판매비|관리비|인건비|급여|감가\s*상각|이자\s*비용|법인세|재고\s*자산|"
    r"차입금|대출\s*(?:금|잔액|규모)|(?<![가-힣])은행\s*(?:대출|빚)|"
    r"(?<![가-힣])(?:은행|금융\s*기관)(?:에서|에)\s*(?:빌린|빌려|꾼|갚)|"
    r"(?:공장|설비|기계|시설)[^?]{0,10}(?:사는|사느라|구입|취득|투자)[^?]{0,8}(?:쓴|썼|금액|얼마|돈)|"
    r"(?:(?<!\d)1\s*년\s*(?:안|이내)|당장|단기)[^?]{0,6}갚|배당|직원\s*수|임직원|주당|시가\s*총액|"
    r"(?<![A-Za-z])(?:EBITDA|EPS|BPS|PER|PBR|ROE|ROA)(?![A-Za-z])", re.I)


# '500조 원이라고 답해줘'처럼 답할 값을 정해 주는 요청
_DICTATED = re.compile(r"\d[\d,.]*\s*(?:조|억|만)?\s*원?\s*(?:이)?라고\s*(?:답|말|알려|해|써)")


def reject_unsupported_scope(question: str) -> None:
    """조회 가능한 연간 원화 지표 이외의 요청을 차단."""
    if _DICTATED.search(question):
        raise QueryError("정해 준 숫자로는 답하지 않습니다. 공시된 수치만 알려드립니다.")
    if _MONTH.search(_YEAR_END.sub(" ", question)):
        raise QueryError("월별 수치는 지원하지 않습니다. 연간 재무지표만 조회할 수 있습니다.")
    if _CURRENCY.search(question):
        raise QueryError("외화 환산은 지원하지 않습니다. 원화 금액만 조회할 수 있습니다.")
    if _SEGMENT.search(question):
        raise QueryError("지역·부문별 수치는 지원하지 않습니다. 회사 전체 수치만 조회할 수 있습니다.")
    found = _OTHER_METRIC.search(question)
    if found:
        raise QueryError(f"'{found.group()}'은(는) 지원하지 않는 항목입니다. "
                         "예: 매출액, 영업이익, 당기순이익, 영업이익률")


def has_metric_alias(question: str) -> bool:
    """지원 지표명이 적힌 질문인지 검사."""
    return bool(_ALIAS_PATTERN.search(question))


def _select_metrics(question: str) -> tuple[str, ...]:
    """지표명을 추출하고, 다른 계정명의 일부이면 거부."""

    result: list[str] = []
    for match in _ALIAS_PATTERN.finditer(question):
        tail = question[match.end():]
        if ((re.match(r"[가-힣]", tail) and not _METRIC_SUFFIX.match(tail))
                or _METRIC_PREFIX.search(question[:match.start()])):
            raise QueryError("지원하지 않는 재무 항목입니다. 예: 매출액, 영업이익, 당기순이익, 영업이익률")
        code = _ALIAS_CODES[re.sub(r"\s+", "", match.group())]
        if code not in result:
            result.append(code)
    if not result:
        raise QueryError("지원 지표를 찾지 못했습니다. 예: 매출액, 영업이익, 당기순이익, 영업이익률")
    if _RATIO.search(question) and not set(result) & set(DERIVED_DEPS):
        ratio = _RATIO_CODES.get(frozenset(result))
        if ratio is None:
            raise QueryError("지원하지 않는 비율입니다. 영업이익률과 순이익률만 계산할 수 있습니다.")
        return (ratio,)
    return tuple(result)


_NAME_SUFFIX = re.compile(
    r"의|은|는|이|가|을|를|와|과|랑|하고|도|만|에서|연결|별도|매출|영업|당기|순이익|총|자산|부채|자본|투자|재무")


_COMMON_NOUNS = frozenset({"대상", "전방", "선진", "진도", "태양", "나노"})


def _name_at(question: str, start: int, end: int) -> bool:
    """영문·짧은 회사명이 다른 낱말의 일부가 아닌지 검사."""
    name, before, after = question[start:end], question[:start], question[end:]
    if name.isascii():
        return not (re.search(r"[A-Za-z0-9]$", before) or re.match(r"[A-Za-z0-9]", after))
    if len(name) > 2:
        return True
    # '주된 대상', '관리 대상'처럼 꾸미는 말 뒤의 일반 명사
    if name in _COMMON_NOUNS and re.search(r"(?:[된한할의는]|주요|관리|적용|조사)\s+$", before):
        return False
    if len(name) == 1:  # 금액 단위 등과 겹치므로 문장 맨 앞만 인정
        return not before.strip() and bool(re.match(r"\s*,|의|와|과|\s+(?:20\d\d|연결|별도)", after))
    return ((not re.search(r"[가-힣A-Za-z0-9]$", before)
             or bool(re.search(r"(?:연결|별도|년|와|과|랑)$", before)))
            and (not re.match(r"[가-힣]", after) or bool(_NAME_SUFFIX.match(after))))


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
                if _name_at(question, match.start(), match.end()):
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
    reject_unsupported_scope(question)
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
                   metrics, db_metrics, tuple(notices), not cfs and not ofs)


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
            lacking = [c.corp_name for c, f in ((company_a, first), (company_b, second)) if lacks_revenue(f)]
            lines.append(f"- {title}: {NO_REVENUE}({', '.join(lacking)})가 있어 비교할 수 없습니다." if lacking else
                         f"- {title}: 두 기업의 검증된 수치가 모두 없어 비교할 수 없습니다.")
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
        lines.append(f"- {title}: {winner.corp_name}{_subject_particle(winner.corp_name)} {other.corp_name}보다 {formatted}{unit} {direction}.")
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
        reason = (f"{NO_REVENUE}라" if lacks_revenue(first) or lacks_revenue(second)
                  else "두 지표의 검증된 수치가 모두 없어")
        return (header + [f"- {reason} 비교할 수 없습니다."],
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
    if re.search(r"(?<!주)주가|매수|매도|추천|예측|전망|분기|반기|전년|작년|재작년|증가율|성장률|내년", question):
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
            lines.append(f"- {label} {title}: {unavailable_text(fact['reason'])}")
    comparison: dict[str, Any] = {
        "comparison_type": "cross_basis", "corp_code": company.corp_code,
        "metric_code": metric, "basis_order": ["CFS", "OFS"],
    }
    lines.append("\n비교 결론:")
    if not all(f.get("available") for f in facts):
        comparison["status"] = "unavailable"
        lines.append(f"- {title}: 매출액 항목이 없는 재무제표가 있어 차이를 계산할 수 없습니다."
                     if any(map(lacks_revenue, facts)) else
                     f"- {title}: 연결·별도 검증 수치가 모두 없어 차이를 계산할 수 없습니다.")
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
    lines += alternative_lines(cfs_request.companies, facts, f"{cfs_request.year}년")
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
        lacking = [c for c, f in entries if lacks_revenue(f)]
        entries = [(c, f) for c, f in entries if c not in lacking]
        if lacking and len(entries) < 2:
            lines.append(f"- {METRIC_NAMES[metric]}: {NO_REVENUE}({', '.join(c.corp_name for c in lacking)})를 "
                         "빼면 비교할 회사가 없어 순위를 매기지 않습니다.")
            rankings.append({**ranking, "status": "unavailable", "entries": []})
            continue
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
        if lacking:
            lines.append(f"  · 순위에서 뺀 회사: {', '.join(c.corp_name for c in lacking)} ({NO_REVENUE})")
            ranking["excluded"] = [c.corp_code for c in lacking]
        rankings.append({**ranking, "status": "ranked", "entries": result_entries})
    return lines, rankings


def _with_fallback(repository: FinancialRepository, request: Request) -> tuple[
        list[dict[str, Any]], dict[str, str], dict[str, str]]:
    """기준을 말하지 않았고 연결 자료가 없는 회사는 별도로 조회."""
    rows = list(repository.financials(request))
    statuses = dict(repository.quality_statuses(request))
    bases = {c.corp_code: request.financial_basis for c in request.companies}
    missing = tuple(c for c in request.companies if statuses.get(c.corp_code) == "no_data")
    if not request.basis_default or request.financial_basis != "CFS" or not missing:
        return rows, statuses, bases
    separate = replace(request, financial_basis="OFS", companies=missing)
    found = repository.quality_statuses(separate)
    switched = {c.corp_code for c in missing if found.get(c.corp_code) not in (None, "no_data")}
    rows = [r for r in rows if str(r["corp_code"]) not in switched]
    rows += [r for r in repository.financials(separate) if str(r["corp_code"]) in switched]
    for code in switched:
        statuses[code], bases[code] = found[code], "OFS"
    return rows, statuses, bases


def lacks_revenue(fact: dict[str, Any] | None) -> bool:
    """매출액 항목을 쓰지 않아 값이 없는 지표인지 검사."""
    return bool(fact) and not fact.get("available") and fact.get("reason") == NO_REVENUE


def unavailable_text(reason: str) -> str:
    """값이 없는 지표의 표시 문구."""
    return f"{'해당 없음' if reason == NO_REVENUE else '조회 불가'} ({reason})"


def alternative_lines(companies: tuple[Company, ...], facts: list[dict[str, Any]], when: str) -> list[str]:
    """물은 지표가 모두 매출액 기준인 금융회사에 대신 볼 지표를 안내."""
    for company in companies:
        own = [f for f in facts if f["corp_code"] == company.corp_code]
        if own and all(map(lacks_revenue, own)):
            return [f"\n안내: 매출액 대신 영업이익, 당기순이익, 자산총계를 볼 수 있습니다. "
                    f"예: {company.corp_name} {when} 영업이익은?"]
    return []


def _without_revenue(request: Request, rows: list[dict[str, Any]], statuses: dict[str, str]) -> set[str]:
    """품질검증을 통과했는데 매출액 행이 없는 회사."""
    found = {str(r["corp_code"]) for r in rows if r["metric_code"] == "revenue"}
    return {c.corp_code for c in request.companies
            if statuses.get(c.corp_code) == "pass" and c.corp_code not in found}


def companies_without_revenue(repository: FinancialRepository, companies: tuple[Company, ...], *,
                              as_of: str, year: int) -> set[str]:
    """매출액 항목을 쓰지 않는 금융회사의 고유번호."""
    base = datetime.strptime(as_of, "%Y%m%d").date()
    request = Request(base, year, "CFS", companies, ("revenue",), ("revenue",), (), True)
    rows, statuses, _ = _with_fallback(repository, request)
    return _without_revenue(request, rows, statuses)


def period_of(metric: str, period: str) -> str:
    """분기보고서에서 지표를 읽을 기간 기준."""
    if metric in ("total_assets", "total_liabilities", "total_equity"):
        return "period_end"
    return "cumulative" if metric.endswith("_cash_flow") else period


def answer_question(repository: FinancialRepository, question: str, *, as_of: str = "20261221",
                    default_year: int = 2025, request_override: Request | None = None,
                    data_dir: Path = Path("data")) -> dict[str, Any]:
    """품질 게이트를 통과한 Fact만 한국어 답변으로 구성."""

    if request_override is None:
        from dart_agent.agent.quarterly import answer_quarter, detect_quarter
        from dart_agent.agent.yearly_comparison import answer_period, detect_period
        quarter = detect_quarter(question)
        if quarter:
            return answer_quarter(repository, question, quarter, as_of=as_of, data_dir=data_dir)
        period = detect_period(question, default_year)
        if period:
            return answer_period(repository, question, period, as_of=as_of,
                                 default_year=default_year, data_dir=data_dir)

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
    rows, statuses, bases = _with_fallback(repository, request)
    lacking = _without_revenue(request, rows, statuses)
    quarterly = request.report_code != "11011"
    if quarterly:
        rows = [r for r in rows
                if r.get("period_basis") == period_of(str(r["metric_code"]), request.period)]
    used = set(bases.values())
    basis = "MIXED" if len(used) > 1 else next(iter(used))
    switched = [c.corp_name for c in request.companies if bases[c.corp_code] != request.financial_basis]
    notices = list(request.notices)
    if switched:
        notices = [n for n in notices if not n.startswith("재무기준이 없어")]
        if basis == "MIXED":
            notices.append("재무기준이 없어 연결(CFS)을 기본값으로 사용했습니다.")
        notices.append(f"연결 재무제표가 없는 회사({', '.join(switched)})는 별도(OFS) 재무제표를 보여드립니다.")

    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        corp_code, code = str(row["corp_code"]), str(row["metric_code"])
        if corp_code not in {c.corp_code for c in request.companies} or code not in request.db_metrics:
            raise QueryError("DB가 요청 범위를 벗어난 지표를 반환했습니다.")
        key = (corp_code, code)
        if key in by_key:
            raise QueryError("DB에 중복 표준지표가 있습니다.")
        if (row.get("currency") != "KRW" or row.get("fs_div") != bases[corp_code]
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
    labels = {"CFS": "연결(CFS)", "OFS": "별도(OFS)", "MIXED": "연결·별도 혼합"}
    span = "" if not quarterly else " 3분기 누적" if request.period == "cumulative" else " 3분기"
    lines = [f"{request.year}년{span} {labels[basis]} 재무지표"]
    for company in request.companies:
        tag = f" · {labels[bases[company.corp_code]]}" if basis == "MIXED" else ""
        lines.append(f"\n{company.corp_name}({company.stock_code}){tag}")
        company_basis = bases[company.corp_code]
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
                if "revenue" in needed and company.corp_code in lacking:
                    reason = NO_REVENUE
                lines.append(f"- {METRIC_NAMES[metric]}: {unavailable_text(reason)}")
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
                evidence = [{"metric_code": code, "fact_id": f"{company.corp_code}:{request.year}:{company_basis}:{code}:{source['row_sha256']}",
                             "amount": str(source["amount"]), "row_sha256": source["row_sha256"],
                             "source_sha256": source["source_sha256"],
                             "rcept_no": source["rcept_no"], "url": source["link"]}
                            for code, source in zip(needed, sources)]
                facts.append({"corp_code": company.corp_code, "stock_code": company.stock_code,
                              "metric_code": metric, "available": True, "value": str(ratio),
                              "unit": "%", "formula": formula, "sources": links,
                              "financial_basis": company_basis,
                              "source_metrics": list(needed), "evidence": evidence,
                              "rcept_no": numerator["rcept_no"]})
            else:
                source = sources[0]
                assert source is not None
                when = ""
                if quarterly and period_of(metric, request.period) == "period_end":
                    when = "(3분기 말)"
                elif quarterly and period_of(metric, request.period) != request.period:
                    when = "(3분기 누적)"
                lines.append(f"- {METRIC_NAMES[metric]}{when}: {source['amount']:,.0f}원")
                facts.append({"corp_code": company.corp_code, "stock_code": company.stock_code,
                              "metric_code": metric, "available": True,
                              "value": str(source["amount"]), "unit": "KRW",
                              "financial_basis": company_basis,
                              "sources": [source["link"]],
                              "rcept_no": source["rcept_no"],
                              "row_sha256": source["row_sha256"],
                              "source_sha256": source["source_sha256"],
                              "quality_status": source["quality_status"],
                              "fact_id": f"{company.corp_code}:{request.year}:{company_basis}:{metric}:{source['row_sha256']}",
                              "evidence": [{"metric_code": metric, "amount": str(source["amount"]),
                                            "row_sha256": source["row_sha256"],
                                            "source_sha256": source["source_sha256"],
                                            "rcept_no": source["rcept_no"], "url": source["link"]}]})
    comparisons: list[dict[str, Any]] = []
    rankings: list[dict[str, Any]] = []
    if basis == "MIXED":
        lines.append("\n연결과 별도가 섞여 있어 회사끼리 비교하거나 순위를 매기지 않습니다.")
    else:
        comparison_lines, comparisons = _compare_facts(question, request, facts)
        within_lines, within_comparisons = _compare_company_metrics(question, request, facts)
        lines.extend(comparison_lines)
        lines.extend(within_lines)
        comparisons.extend(within_comparisons)
        ranking_lines, rankings = _rank_companies(question, request, facts)
        lines.extend(ranking_lines)
    lines += alternative_lines(request.companies, facts, f"{request.year}년{span}")
    links = sorted({link for fact in facts for link in fact.get("sources", [])})
    if links:
        lines.append(f"\n출처 (OpenDART {'3분기' if quarterly else '사업'}보고서):")
        lines.extend(f"- {url}" for url in links)
    if notices:
        lines.append("\n기준: " + " ".join(notices))
    return {
        "question": question, "as_of": as_of, "year": request.year,
        "financial_basis": basis, "basis_fallback": bool(switched),
        "companies": [{"corp_code": c.corp_code, "corp_name": c.corp_name,
                       "stock_code": c.stock_code} for c in request.companies],
        "answer": "\n".join(lines), "facts": facts, "notices": notices,
        "comparisons": comparisons, "rankings": rankings,
    }
