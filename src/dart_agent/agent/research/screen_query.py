"""모델이 정해진 표현으로 바꿔 쓴 검색 조건을 규칙 해석기로 읽고 원래 질문과 대조."""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Callable

from dart_agent.agent.financial_query import QueryError
from dart_agent.agent.interpreter.checks import _COUNT, asked_metrics
from dart_agent.agent.screening import _SPOKEN, Screen, parse_screen, reject_leftover

PROMPT = """회사 검색 질문에서 검색 조건과 순서만 뽑아 정해진 표현으로 바꿔 씁니다. JSON만 반환합니다.
쓸 수 있는 표현 (이 표현만 씁니다)
- 시장: 코스피, 코스닥
- 항목: 매출액, 영업이익, 당기순이익, 영업이익률, 부채비율, 총자산
- 금액 조건: 매출액 1000억 이상 / 이하 / 초과 / 미만, 영업이익률 10% 이상
- 증감: 영업이익이 늘어난 / 줄어든, 영업이익이 30% 이상 늘어난 / 줄어든 (두 배 늘었으면 100% 이상 늘어난, 반토막은 50% 이상 줄어든)
- 전환: 영업이익 흑자전환, 당기순이익 적자전환
- 순서: 매출액 큰 순, 영업이익 큰 순, 영업이익률 높은 순, 영업이익 증가율 높은 순
- 개수: 2곳
조건은 띄어 이어 쓰고 '회사'를 붙입니다. 질문에 없는 조건, 시장, 숫자는 넣지 않습니다. 이유나 알려 달라는 말은 뺍니다.
예: "코스피에서 덩치 큰 순서로, 작년 벌이가 20% 넘게 꺾인 곳 둘" → {"query":"코스피 영업이익이 20% 이상 줄어든 회사 매출액 큰 순 2곳"}"""
SCHEMA: dict[str, Any] = {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}

_AMOUNT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?=조|억|%|퍼센트|프로|배)")
_UP = re.compile(r"늘|증가|성장|뛴|뛰|불어|오른|올라|급등|폭증|좋아|개선")
_DOWN = re.compile(r"줄|감소|빠|반토막|쪼그|떨어|하락|꺾|급감|악화|내린")
_TURNED = {"gt": re.compile(r"흑자\s*(?:로|전환)"), "lt": re.compile(r"적자\s*(?:로|전환)")}
_RATE_OF = re.compile(r"(?P<name>매출액?|영업\s*이익|(?:당기\s*)?순\s*이익)(?:의)?\s*(?:증가|성장)\s*[률율]")
_METRIC_WORD = re.compile(r"영업\s*이익|순\s*이익|매출")
# 지표 바로 뒤에 적힌 증감
_MOVED = re.compile(r"(?P<name>영업\s*이익(?!\s*률)|순\s*이익(?!\s*률)|매출액?)(?:이|은|는|도)?\s*(?:\S{0,6}\s)?(?:넘게\s*|이상\s*)?"
                    r"(?:늘|증가|성장|줄|감소|불어|뛴|쪼그|빠[졌진]|떨어)")
# 늘거나 줄어든 금액 순서
_BY_CHANGE_AMOUNT = re.compile(r"(?:늘|증가|줄|감소)\S*[\s\"'“”]*금액|금액\S*\s*(?:으로|이)?\s*(?:제일|가장)\s*(?:많이|크게)?\s*(?:늘|줄|증가|감소)")


def _numbers(text: str) -> set[float]:
    for pattern, number in _SPOKEN:
        text = re.sub(pattern, number, text)
    return {float(n.replace(",", "")) for n in _AMOUNT.findall(text)}


def _metric_of_word(word: str) -> str:
    return "revenue" if "매출" in word else "net_income" if "순" in word else "operating_profit"


def problems(query: str, screen: Screen, question: str) -> list[str]:
    """바꿔 쓴 조건이 원래 질문과 다른 점."""
    found = []
    original, written = _numbers(question), _numbers(query)
    implied = ({100.0} if re.search(r"두\s*배|2\s*배", question) else set()) | (
        {50.0} if "반토막" in question else set())
    if lost := original - written - ({2.0} if 100.0 in implied else set()):
        found.append(f"질문의 숫자 {sorted(lost)}가 빠졌습니다.")
    if added := written - original - implied:
        found.append(f"질문에 없는 숫자 {sorted(added)}입니다.")
    for market, word in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
        if (word in question) != (screen.market == market):
            found.append(f"{word} 조건이 질문과 다릅니다.")
    used = {c.metric for c in screen.conditions} | ({screen.sort} if screen.sort else set())
    named = asked_metrics(question) | {"revenue"}
    if re.search(r"벌이|흑자|적자|이익", question):
        named |= {"operating_profit", "net_income"}
    if invented := used - named:
        found.append(f"질문에 없는 항목 {sorted(invented)}입니다.")
    for condition in screen.conditions:
        if condition.kind == "growth" and not (_UP if condition.op in ("gt", "ge") and condition.number >= 0
                                               else _DOWN).search(question):
            found.append("늘었는지 줄었는지가 질문과 다릅니다.")
    for condition in screen.conditions:
        other = "lt" if condition.op == "gt" else "gt"
        if condition.kind == "turn" and not _TURNED[condition.op].search(question) and _TURNED[other].search(question):
            found.append("흑자전환과 적자전환이 질문과 다릅니다.")
    moved = {c.metric for c in screen.conditions if c.kind != "value"} | ({screen.sort} if screen.by_growth or screen.by_change else set())
    if missing := {_metric_of_word(m["name"]) for m in _MOVED.finditer(question)} - moved:
        found.append(f"질문의 증감 조건 {sorted(missing)}이 빠졌습니다.")
    turns = {c.op for c in screen.conditions if c.kind == "turn"}
    if len(turns) > 1:
        found.append("흑자전환과 적자전환을 함께 넣었습니다.")
    return found


def read_screen(question: str, request: Callable[..., dict[str, Any]]) -> tuple[str, Screen]:
    """바꿔 쓴 조건과 해석. 두 번 모두 질문과 다르면 거부."""
    changed = _BY_CHANGE_AMOUNT.search(question)
    amount_of = _METRIC_WORD.search(question) if changed else None
    if changed and not amount_of:
        raise QueryError("무엇이 늘거나 줄어든 금액 순서인지 적어 주세요. 예: 영업이익이 금액으로 가장 많이 늘어난 곳")
    note = ""
    reason = ""
    for _ in range(2):
        query = str(request(PROMPT, f"질문: {question}{note}", SCHEMA).get("query") or "").strip()
        try:
            screen = parse_screen(query)
            if screen is None:
                raise QueryError("조건을 읽지 못했습니다.")
            # 증감률 순서는 조건에 쓴 항목으로
            grown = {c.metric for c in screen.conditions if c.kind == "growth" and c.number}
            if screen.by_growth and len(grown) == 1:
                screen = replace(screen, sort=grown.pop())
            if screen.by_growth and (rate := _RATE_OF.search(question)):
                screen = replace(screen, sort=_metric_of_word(rate["name"]))
            if amount_of:
                screen = replace(screen, by_change=True, by_growth=False, sort=_metric_of_word(amount_of[0]),
                                 descending=not _DOWN.search(changed[0]))
            if count := _COUNT.search(question):
                screen = replace(screen, limit=int(count[1] or count[2]), limited=True)
            reject_leftover(screen)
            if wrong := problems(query, screen, question):
                raise QueryError(" ".join(wrong))
            return query, screen
        except QueryError as exc:
            reason = str(exc).splitlines()[0]
            note = f"\n앞서 쓴 '{query}'의 문제: {reason} 고쳐서 다시 쓰세요."
    raise QueryError(f"검색 조건을 정확히 이해하지 못했습니다. {reason}")
