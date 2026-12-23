"""검증된 이전 질의의 기업·사업연도·재무기준만 후속 질문에 상속한다."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Sequence

from dart_agent.agent.financial_query import Company, QueryError, METRIC_NAMES, _select_companies

_YEAR = re.compile(r"(?<!\d)20\d{2}(?:년)?(?!\d)")
_STOCK = re.compile(r"(?<![0-9A-Za-z])[0-9A-Z]{6}(?![0-9A-Za-z])")
_REFERENTIAL = re.compile(r"그럼|그러면|그 회사|그 기업|그 기업들|그 두 회사|그것|거기|앞서|방금|이번에는|그때")
_GENERIC = re.compile(r"^(?:그럼\s*)?(?:20\d{2}년\s*)?(?:연결|별도|CFS|OFS)?\s*(?:매출액?|영업이익(?:률)?|당기순이익|순이익률|자산총계|부채총계|자본총계|영업활동\s*현금흐름|투자활동\s*현금흐름|재무활동\s*현금흐름)(?:은|는|이|가|을|를|도|과|와|에 대해|얼마(?:야|인가요|입니까)?|\?|\s)*$")


@dataclass(frozen=True)
class ConversationContext:
    """서버에서 실제 조회가 완료된 답변의 조건만 저장한다."""

    corp_codes: tuple[str, ...]
    year: int
    financial_basis: str
    metric_codes: tuple[str, ...] = ()


def context_from_result(result: dict[str, Any]) -> ConversationContext | None:
    """사용자 입력이 아닌 서버에서 확정된 조회 메타데이터를 사용한다."""
    companies = result.get("companies")
    year = result.get("year")
    basis = result.get("financial_basis")
    if (not isinstance(companies, list) or not 1 <= len(companies) <= 5
            or type(year) is not int or not 2015 <= year <= 2100
            or basis not in ("CFS", "OFS")):
        return None
    codes = tuple(str(c.get("corp_code", "")) for c in companies if isinstance(c, dict))
    if len(codes) != len(companies) or any(not re.fullmatch(r"\d{8}", x) for x in codes):
        return None
    # 서버가 실제 구성한 Fact의 지표만 문맥에 기록한다. 사용자 입력이나 LLM의
    # 자유 텍스트에서 지표를 추측하지 않는다.
    facts = result.get("facts", [])
    metrics: list[str] = []
    if isinstance(facts, list):
        for fact in facts:
            if not isinstance(fact, dict):
                continue
            code = fact.get("metric_code")
            if isinstance(code, str) and code in METRIC_NAMES and code not in metrics:
                metrics.append(code)
    return ConversationContext(codes, year, basis, tuple(metrics))


def _company_only_followup(question: str, context: ConversationContext,
                           roster: Sequence[Company]) -> str | None:
    """`LG전자는?`처럼 기업만 바꾸는 후속 질문에는 직전 단일 지표를 적용한다.

    지표가 여러 개였거나 공식 기업명과 일치하지 않으면 추측하지 않는다.
    """
    if len(context.metric_codes) != 1:
        return None
    metric = context.metric_codes[0]
    if metric not in METRIC_NAMES:
        return None
    company_tokens: list[tuple[str, Company]] = []
    for company in roster:
        company_tokens.append((company.corp_name, company))
        company_tokens.append((company.stock_code, company))
    matches: dict[str, Company] = {}
    for token, company in company_tokens:
        if not token:
            continue
        expression = (r"^(?:(?:그럼|그러면|이번에는)\s*)?"
                      + re.escape(token)
                      + r"(?:은|는|도|이|가)?\s*(?:어때요?|얼마(?:야|인가요)?)?\s*\?*$")
        if re.fullmatch(expression, question, flags=re.I):
            matches[company.corp_code] = company
    # 동명이거나 모호한 기업명은 자동 확정하지 않는다.
    if len(matches) != 1:
        return None
    selected = next(iter(matches.values()))
    basis = "연결" if context.financial_basis == "CFS" else "별도"
    return f"{selected.stock_code} {context.year}년 {basis} {METRIC_NAMES[metric]}은?"


def expand_followup(question: str, context: ConversationContext | None,
                    roster: Sequence[Company]) -> str:
    """후속 질문의 생략된 조건을 복원하되, 명시한 조건은 절대 덮어쓰지 않는다.

    무관한 새 질문에 이전 기업을 멋대로 붙이지 않도록 지시어나 짧은 지표 질문에 한정한다.
    """
    original = question.strip()
    if context is None or not original:
        return original
    switched = _company_only_followup(original, context, roster)
    if switched is not None:
        return switched
    if not (_REFERENTIAL.search(original) or _GENERIC.fullmatch(original)):
        return original

    # 이미 다른 기업이 명시되었으면 이전 기업 목록을 물려주지 않는다.
    try:
        mentioned = _select_companies(original, list(roster))
    except QueryError as exc:
        if "기업을 찾지 못했습니다" in str(exc):
            mentioned = ()
        else:
            # 동명 기업과 기업 수 초과는 기존 파서가 판단하도록 원문을 보존.
            return original
    tokens = [original]
    if not mentioned:
        by_code = {company.corp_code: company for company in roster}
        previous = [by_code.get(code) for code in context.corp_codes]
        if not all(previous):
            return original
        # 여러 기업을 상속할 때도 기존의 5기업 제한 안에서만 사용한다.
        tokens.append(" ".join(company.stock_code for company in previous if company))
    if not _YEAR.search(original):
        tokens.append(f"{context.year}년")
    if (context.financial_basis in ("CFS", "OFS")
            and not re.search(r"연결|별도|(?<![A-Za-z])(?:CFS|OFS)(?![A-Za-z])", original, re.I)):
        tokens.append("연결" if context.financial_basis == "CFS" else "별도")
    return " ".join(tokens)
