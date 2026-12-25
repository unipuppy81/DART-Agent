"""증감 이유를 묻는 질문: 회사 확정 또는 조건 검색 후 회사마다 이유를 찾는 고정 순서."""
from __future__ import annotations

import re
from typing import Any

from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.agent.research.screen_direct import read_screen, understood
from dart_agent.agent.research.agent import compose, reject_unanswerable
from dart_agent.agent.research.tools import _WHY, MAX_COMPANIES, State, Tools
from dart_agent.agent.screening import answer_screen

_WORDS = (("operating_profit", ("영업이익", "영업익", "영업손", "영업 이익")), ("net_income", ("순이익", "순익", "순손", "순 이익")),
          ("revenue", ("매출",)))
_CHANGED = re.compile(r"늘|줄|증가|감소|성장|전환|달라|바뀌|바뀐|변했|변동|불어|뛴|뛰|빠[졌진]|떨어|올랐|오른|급등|급감|폭증|반토막|쪼그|적자|흑자")
_SEARCH = re.compile(r"회사|기업|업체|종목|상장사|곳|코스피|코스닥")


def asked_metric(question: str) -> str:
    """이유를 물은 지표. 이유라는 말에 가장 가까운 지표."""
    end = max((question.rfind(w) for w in ("이유", "왜", "원인", "배경", "때문", "까닭")), default=-1)
    best, place = "operating_profit", -1
    for metric, words in _WORDS:
        found = max(question.rfind(w, 0, end if end >= 0 else len(question)) for w in words)
        if found > place:
            best, place = metric, found
    return best


def asks_change_reason(question: str) -> bool:
    """매출이나 이익이 늘거나 줄어든 이유를 묻는 질문."""
    return bool(_WHY.search(question) and _CHANGED.search(question)
                and any(word in question for _, words in _WORDS for word in words))


def asks_search(question: str) -> bool:
    return bool(_SEARCH.search(question))


def search_companies(repository: Any, question: str, roster: list[Company]) -> dict[str, Any]:
    """규칙이 읽지 못한 조건 질문을 모델이 읽어 검색."""
    reject_unanswerable(question, roster)
    if re.search(r"또는|거나|분기|반기", question):
        raise QueryError("'또는' 조건과 분기 검색은 지원하지 않습니다.")
    screen = read_screen(question)
    result = answer_screen(repository, question, screen, roster)
    return {**result, "answer": f"이해한 검색 조건: {understood(screen)}\n\n{result['answer']}"}


def explain_changes(repository: Any, question: str, roster: list[Company], companies: tuple[Company, ...] = ()) -> dict[str, Any]:
    """회사가 없으면 조건으로 찾고, 회사마다 이유(또는 금액)를 붙임."""
    reject_unanswerable(question, roster)
    tools = Tools(repository, roster, question, State(question=question))
    tools.state.companies = list(companies)[:MAX_COMPANIES]
    if not tools.state.companies:
        tools.screen({})
    metric = asked_metric(question)
    failed: list[str] = []
    for number in range(1, len(tools.state.companies) + 1):
        step = tools.find_reason if _WHY.search(question) else tools.financials
        try:
            step({"company": number, "metric": metric})
        except QueryError as exc:
            failed.append(f"{tools.state.companies[number - 1].corp_name}: {str(exc).splitlines()[0]}")
    state = tools.state
    if not (state.screen or state.reasons or state.figures):
        raise QueryError("\n".join(failed))
    return {"answer": compose(state, " ".join(failed)), "screen": state.screen,
            "companies": [{"corp_code": c.corp_code, "corp_name": c.corp_name, "stock_code": c.stock_code}
                          for c in state.companies],
            "reasons": [{"company": r.company.corp_name, "metric": r.metric, "text": r.text, "warning": r.warning}
                        for r in state.reasons]}
