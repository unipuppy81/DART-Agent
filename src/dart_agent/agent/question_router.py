"""질문을 알맞은 답변 방식으로 보내는 분기."""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from dart_agent.agent.financial_query import (
    _ALIAS_PATTERN, Company, QueryError, _select_companies, has_metric_alias, reject_unsupported_scope,
)
from dart_agent.agent.llm_financial import UNSUPPORTED, reject_ambiguous_metric_question
from dart_agent.agent.quarterly import mentions_quarter
from dart_agent.disclosures.table_search import other_topics, spoken_item, table_topic
from dart_agent.agent.local_llm_financial import _mask_companies, _request_json

ROUTE_NAMES = {
    "financial": "재무 수치 조회", "discovery": "주제로 회사 찾기", "filing": "공시 본문 검색",
    "analysis": "재무 분석", "integrated": "재무·공시 종합 분석", "table": "공시 표 검색",
    "screen": "순위·조건으로 회사 찾기", "event": "증자·사채·자사주 공시 찾기",
    "overview": "종목 한눈에 보기",
}
GUIDE = ("무엇을 찾을지 정하지 못했습니다. 이렇게 물어보실 수 있습니다.\n"
         "- 한눈에 보기: 삼성전자 한눈에 보여줘\n"
         "- 수치: 삼성전자 2025년 영업이익은?\n"
         "- 회사 찾기: 메모리 관련 회사 매출은?\n"
         "- 순위·조건: 영업이익 상위 20개 회사\n"
         "- 증자·사채·자사주: 최근 유상증자한 회사\n"
         "- 공시 내용: 대성에너지 가스 요금은 왜 바뀌어?\n"
         "- 분석: 기아 2025년 수익성과 안정성을 분석해줘")

_ADVICE = re.compile(r"추천|살까|팔까|사도\s*(?:돼|되|될|괜찮)|오를까|떨어질까|유망|(?:참여|청약|투자|들어가)해?도\s*(?:돼|되|될|괜찮)")
_ANALYSIS = re.compile(r"분석|평가해|진단|점검|종합(?:적|해)")
_BUSINESS = re.compile(r"위험|리스크|사업|공시|전략|경쟁력|강점|약점|종합")
_REASON = re.compile(r"이유|왜|원인|배경|때문|까닭|어떻게(?!\s*(?:됐|되었|변했|달라졌|바뀌었))|방법|방식")

ROUTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"kind": {"type": "string", "enum": ["number", "text", "analysis", "overview", "other"]}},
    "required": ["kind"],
    "additionalProperties": False,
}
ROUTE_PROMPT = """한 회사에 대한 질문을 분류합니다. JSON만 반환합니다.

number: 회사 전체의 매출, 이익, 재산, 빚, 자본, 현금흐름, 이익 비율 금액을 묻는 질문. 일상적인 말로 물어도 포함
text: 사업보고서 본문에 글로 적힌 내용을 묻는 질문. 제품, 사업, 원재료, 거래처, 판매 방법, 위험, 계약, 연구, 이유와 방법
analysis: 회사의 재무 상태가 좋은지 살펴 달라는 질문
overview: 특정 항목을 정하지 않고 회사 자료를 통째로 보여 달라거나 어떤 회사인지 알고 싶다는 질문
other: 날씨, 인사, 농담, 주가 예측, 투자 조언, 회사 분위기나 평판처럼 사업보고서와 관계없는 질문

예: 장사로 얼마 남겼어? → number / 빚이 다 합쳐 얼마야? → number
예: 무엇을 만들어 파는 회사야? → text / 환율이 바뀌면 어떤 영향을 받아? → text / 재료값이 왜 올랐어? → text
예: 재무 상태 괜찮은 편이야? → analysis
예: 여기 궁금해 → overview / 자료 모아서 보여줘 → overview / 실적이랑 배당 같은 거 다 알려줘 → overview / 오늘 비 와? → other / 사내 문화는 좋아? → other"""


def reject_advice(question: str) -> None:
    """투자 판단을 구하는 질문 거부."""
    if _ADVICE.search(question):
        raise QueryError("투자 추천이나 주가 전망은 답하지 않습니다. 재무 수치와 공시 내용은 찾아 드릴 수 있습니다.")


_RESULTS = re.compile(r"(?<![가-힣])실적")
_RESULT_NAMES = "매출액, 영업이익, 당기순이익"
# '실적'과 함께 적혀도 회사 전체 실적을 묻는 말
_WHOLE = re.compile(
    r"(?:작년|전년|재작년|올해|지난\s*해|20\d\d\s*년?|최근|이번|지난|직전|(?:3|세)\s*개?\s*년(?:\s*(?:간|치))?|"
    r"[1-4]\s*분기|분기|상반기|하반기|반기|누적|연간|연결|별도|기준|동기|보다|대비|비교|추이|변화|증감|늘었\S*|줄었\S*|증가했\S*|감소했\S*|"
    r"어때|어떤지|어떤가|어떻게|됐어|돼|얼마\S*|알려|보여|말해|궁금|해|줘|주세요|줄래|좀|요|야|그럼|그러면|이랑|랑|하고|와|과|둘\s*다|"
    r"(?:이|그|저|해당)\s*(?:회사|기업)(?:들)?|얘네(?:들)?|걔네(?:들)?|에|은|는|이|가|을|를|의|도|[\s?,.!~])*")


def spell_results(question: str, roster: list[Company]) -> str:
    """'실적'을 매출액·영업이익·당기순이익으로 풀어 씀. 부문이나 전망처럼 다른 조건이 있으면 그대로 둠."""
    if not _RESULTS.search(question) or has_metric_alias(question):
        return question
    rest = _RESULTS.sub(" ", question, count=1)
    try:
        companies = _select_companies(question, roster)
    except QueryError:
        companies = ()
    for company in companies:
        rest = rest.replace(company.corp_name, " ").replace(company.stock_code, " ")
    if len(rest) > 60 or not _WHOLE.fullmatch(re.sub(r"\s+", " ", rest)):
        return question
    return _RESULTS.sub(_RESULT_NAMES, question, count=1)


_PART_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"scope": {"type": "string", "enum": ["whole", "product", "region", "customer", "other"]}},
    "required": ["scope"], "additionalProperties": False,
}
_PART_PROMPT = """한 회사의 매출이나 이익에 대한 질문이 무엇을 묻는지 고릅니다. JSON만 반환합니다.

whole: 회사 전체 금액, 그 증감이나 추이, 크기, 흑자나 적자. 일상적인 말로 물어도 포함
product: 어떤 제품, 서비스, 사업, 부문에서 나오는지. 특정 제품이나 사업의 금액이나 비중
region: 어느 나라, 지역에서 나오는지. 수출과 내수, 특정 나라의 금액이나 비중
customer: 어떤 고객이나 거래처에서 나오는지
other: 위에 없는 일부 금액

예: 매출 많이 늘었나? → whole / 매출이 몇 조야? → whole / 영업이익이 적자야? → whole / 매출 좋은 편이야? → whole
예: 매출은 뭘 팔아서 나와? → product / 매출에서 구독이 얼마나 돼? → product / 매출이 제일 많은 나라는? → region
예: 매출을 한 곳에 의존해? → customer"""
# 제품이나 지역으로 나눠 물을 수 있는 금액
_DIVISIBLE = re.compile(r"매출|영업\s*이익|순이익")
_BASIS = re.compile(r"(?:연결|별도|개별|CFS|OFS)?\s*(?:재무제표)?\s*기준(?:으로)?|CFS|OFS|으로", re.I)
# 구성을 답할 수 있는 표 항목
_PART_ITEMS = {"product": "제품별 매출 비중", "region": "지역별 매출 비중"}


@lru_cache(maxsize=256)
def _read_part(masked: str) -> str:
    return str(_request_json(_PART_PROMPT, f"질문: {masked}", _PART_SCHEMA).get("scope"))


def asked_part(question: str, roster: list[Company]) -> str | None:
    """전체 금액이 아니라 일부나 구성을 묻는지 확인. 회사, 지표, 기간 말고 남는 말이 있을 때만 모델이 읽음."""
    if not _DIVISIBLE.search(question):
        return None
    try:
        reject_unsupported_scope(question)
    except QueryError:
        return None  # 지원하지 않는 이유를 재무 조회가 안내
    companies = _select_companies(question, roster)
    if len(companies) != 1:
        return None
    masked = _mask_companies(question, companies).strip()
    rest = re.sub(r"\s+", " ", _BASIS.sub(" ", _ALIAS_PATTERN.sub(" ", masked.replace("회사", " "))))
    if len(rest) <= 60 and _WHOLE.fullmatch(rest):
        return None
    scope = _read_part(masked)
    return scope if scope in ("product", "region", "customer", "other") else None


def part_item(question: str, roster: list[Company]) -> str | None:
    """매출 구성을 묻는 질문에 맞는 표 항목."""
    scope = asked_part(question, roster)
    return _PART_ITEMS.get(scope) if scope and re.search(r"매출", question) else None


def route_by_rule(question: str) -> str | None:
    """낱말만으로 확실한 경우의 방식."""
    if table_topic(question) and mentions_quarter(question):
        return "table"  # 분기 지원 여부는 표 검색이 안내
    if UNSUPPORTED.search(question) or mentions_quarter(question):
        return "financial"  # 지원하지 않는 이유를 재무 조회가 안내
    if _ANALYSIS.search(question):
        return "integrated" if _BUSINESS.search(question) else "analysis"
    if _REASON.search(question):
        return "filing"
    if table_topic(question):
        return "table"
    if has_metric_alias(question):
        return "financial"
    try:
        reject_unsupported_scope(question)
        reject_ambiguous_metric_question(question)
    except QueryError:
        return "financial"
    return None


def route_question(question: str, roster: list[Company], **options: Any) -> str:
    """회사명이 있는 질문의 방식. 규칙으로 정하지 못하면 로컬 LLM이 분류."""
    route = route_by_rule(question)
    if route == "financial" and (mentions_quarter(question) or not UNSUPPORTED.search(question)) and asked_part(
            question, roster):
        if mentions_quarter(question):
            raise QueryError("분기의 제품·지역별 금액은 자료가 없습니다. 연도로 물으면 사업보고서에서 찾아 드립니다.")
        return "table" if part_item(question, roster) else "filing"
    if route:
        return route
    companies = _select_companies(question, roster)
    plan = _request_json(ROUTE_PROMPT, f"질문: {_mask_companies(question, companies)}", ROUTE_SCHEMA, **options)
    route = {"number": "financial", "text": "filing", "analysis": "analysis", "overview": "overview"}.get(plan.get("kind"))
    if route == "overview" and len(companies) > 1:
        return "analysis"
    if route in (None, "financial"):
        item = table_item(question, roster)
        # 금액 질문은 순이익이나 현금흐름을 배당·수주로 오해하기 쉬워 사람과 지분 항목만 사용
        if item and (route is None or item.startswith(("직원", "최대주주", "소액주주"))):
            return "table"
    if route is None:
        raise QueryError(GUIDE)
    return route


def table_item(question: str, roster: list[Company]) -> str | None:
    """규칙이 모르는 말투로 표 항목을 묻는지 확인."""
    return spoken_item(_mask_companies(question, _select_companies(question, roster)).strip())


def omitted_note(question: str, route: str) -> str:
    """함께 물었지만 이번 방식이 답하지 않는 항목의 안내."""
    # 순환 참조를 피해 여기서 불러옴
    from dart_agent.agent.event_search import read_kinds

    missed: list[str] = []
    if route == "financial":
        try:
            label = read_kinds(question)[1]
        except QueryError:
            label = "자사주"
        missed += [f"{label} 공시"] if label else []
        topic = table_topic(question)
        missed += [topic.name] if topic and topic.name != "매출구성" else []
    elif route == "table":
        missed += other_topics(question)
    if not missed:
        return ""
    return f"※ 이 답에 포함하지 않은 항목: {', '.join(missed)}. 따로 물어보세요."


def names_company(question: str, roster: list[Company]) -> bool:
    """질문에 회사명이나 종목코드가 있는지 검사."""
    try:
        return bool(_select_companies(question, roster))
    except QueryError as exc:
        # 동명·개수 초과는 회사가 언급된 경우
        return "찾지 못했습니다" not in str(exc)
