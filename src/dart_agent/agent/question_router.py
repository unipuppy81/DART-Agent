"""질문을 알맞은 답변 방식으로 보내는 분기."""
from __future__ import annotations

import re
from typing import Any

from dart_agent.agent.financial_query import (
    Company, QueryError, _select_companies, has_metric_alias, reject_unsupported_scope,
)
from dart_agent.agent.llm_financial import UNSUPPORTED, reject_ambiguous_metric_question
from dart_agent.agent.local_llm_financial import _mask_companies, _request_json

ROUTE_NAMES = {
    "financial": "재무 수치 조회", "discovery": "주제로 회사 찾기", "filing": "공시 본문 검색",
    "analysis": "재무 분석", "integrated": "재무·공시 종합 분석",
}
GUIDE = ("무엇을 찾을지 정하지 못했습니다. 이렇게 물어보실 수 있습니다.\n"
         "- 수치: 삼성전자 2025년 영업이익은?\n"
         "- 회사 찾기: 메모리 관련 회사 매출은?\n"
         "- 공시 내용: 대성에너지 가스 요금은 왜 바뀌어?\n"
         "- 분석: 기아 2025년 수익성과 안정성을 분석해줘")

_ADVICE = re.compile(r"추천|살까|팔까|사도\s*(?:돼|되|될|괜찮)|오를까|떨어질까|유망")
_ANALYSIS = re.compile(r"분석|평가해|진단|점검|종합(?:적|해)")
_BUSINESS = re.compile(r"위험|리스크|사업|공시|전략|경쟁력|강점|약점|종합")
_REASON = re.compile(r"이유|왜|원인|배경|때문|까닭|어떻게|방법|방식")

ROUTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"kind": {"type": "string", "enum": ["number", "text", "analysis", "other"]}},
    "required": ["kind"],
    "additionalProperties": False,
}
ROUTE_PROMPT = """한 회사에 대한 질문을 분류합니다. JSON만 반환합니다.

number: 회사 전체의 매출, 이익, 재산, 빚, 자본, 현금흐름, 이익 비율 금액을 묻는 질문. 일상적인 말로 물어도 포함
text: 사업보고서 본문에 글로 적힌 내용을 묻는 질문. 제품, 사업, 원재료, 거래처, 판매 방법, 위험, 계약, 연구, 이유와 방법
analysis: 회사의 재무 상태를 전체적으로 살펴 달라는 질문
other: 날씨, 인사, 농담, 주가 예측, 투자 조언처럼 사업보고서와 관계없는 질문

예: 장사로 얼마 남겼어? → number / 빚이 다 합쳐 얼마야? → number
예: 무엇을 만들어 파는 회사야? → text / 환율이 바뀌면 어떤 영향을 받아? → text / 재료값이 왜 올랐어? → text
예: 재무 상태 괜찮은 편이야? → analysis / 오늘 비 와? → other"""


def reject_advice(question: str) -> None:
    """투자 판단을 구하는 질문 거부."""
    if _ADVICE.search(question):
        raise QueryError("투자 추천이나 주가 전망은 답하지 않습니다. 재무 수치와 공시 내용은 찾아 드릴 수 있습니다.")


def route_by_rule(question: str) -> str | None:
    """낱말만으로 확실한 경우의 방식."""
    if UNSUPPORTED.search(question):
        return "financial"  # 지원하지 않는 이유를 재무 조회가 안내
    if _ANALYSIS.search(question):
        return "integrated" if _BUSINESS.search(question) else "analysis"
    if _REASON.search(question):
        return "filing"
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
    if route:
        return route
    companies = _select_companies(question, roster)
    plan = _request_json(ROUTE_PROMPT, f"질문: {_mask_companies(question, companies)}", ROUTE_SCHEMA, **options)
    route = {"number": "financial", "text": "filing", "analysis": "analysis"}.get(plan.get("kind"))
    if route is None:
        raise QueryError(GUIDE)
    return route


def names_company(question: str, roster: list[Company]) -> bool:
    """질문에 회사명이나 종목코드가 있는지 검사."""
    try:
        return bool(_select_companies(question, roster))
    except QueryError as exc:
        # 동명·개수 초과는 회사가 언급된 경우
        return "찾지 못했습니다" not in str(exc)
