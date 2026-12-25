"""모델이 검색 조건을 직접 채우는 방식. 코드는 형식과 숫자의 출처만 확인."""
from __future__ import annotations

import os
import re
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from dart_agent.agent.financial_query import QueryError
from dart_agent.agent.local_llm_financial import _request_json
from dart_agent.agent.screening import _SPOKEN, DEFAULT_LIMIT, NAMES, Condition, Screen, describe

METRICS = ("revenue", "operating_profit", "net_income", "total_assets", "operating_margin", "debt_ratio")
_UNITS = {"조": 10**12, "억": 10**8, "%": 1, "none": 1}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "market": {"type": "string", "enum": ["all", "KOSPI", "KOSDAQ"]},
        "conditions": {"type": "array", "maxItems": 4, "items": {
            "type": "object",
            "properties": {"metric": {"type": "string", "enum": list(METRICS)},
                           "type": {"type": "string", "enum": ["amount_or_ratio", "change", "turned_profit", "turned_loss"]},
                           "op": {"type": "string", "enum": ["at_least", "at_most", "more_than", "less_than"]},
                           "number": {"type": "string"},
                           "unit": {"type": "string", "enum": ["조", "억", "%", "none"]}},
            "required": ["metric", "type", "op", "number", "unit"]}},
        "order_by": {"type": "string", "enum": list(METRICS)},
        "order_of": {"type": "string", "enum": ["value", "growth_rate", "change_amount"]},
        "direction": {"type": "string", "enum": ["largest", "smallest"]},
        "count": {"type": "integer"},
    },
    "required": ["market", "conditions", "order_by", "order_of", "direction", "count"],
}
PROMPT = """상장사 검색 도구를 호출합니다. 질문의 조건을 JSON 인자로 옮깁니다.

market: 코스피, 코스닥을 말하면 KOSPI, KOSDAQ. 아니면 all
conditions: 질문의 조건을 모두 옮깁니다. 순서를 정하는 말은 조건이 아닙니다.
  metric: revenue 매출, operating_profit 영업이익, net_income 순이익, total_assets 자산, operating_margin 영업이익률, debt_ratio 부채비율
  type: amount_or_ratio 금액이나 비율의 크기 / change 전년보다 늘거나 줄어듦 / turned_profit 흑자 전환 / turned_loss 적자 전환
  op: at_least 이상, at_most 이하, more_than 초과·넘는, less_than 미만
  number, unit: 질문에 적힌 숫자와 단위. 없으면 "0", none
  change는 늘면 양수, 줄면 음수입니다.
    "30% 이상 늘어난" → op at_least, number "30", unit %
    "30% 넘게 줄어든" → op less_than, number "-30", unit %
    "늘어난" → op more_than, number "0" / "줄어든" → op less_than, number "0"
    "두 배 넘게" → more_than "100" % / "반토막 이상" → at_most "-50" %
order_by: 순서를 매기는 항목
order_of: value 크기, growth_rate 증감률, change_amount 늘거나 줄어든 금액
direction: largest 큰·많은·높은·많이 늘어난 / smallest 작은·낮은·많이 줄어든
count: 보여 달라는 개수. 말하지 않으면 10"""
_OPS = {"at_least": "ge", "at_most": "le", "more_than": "gt", "less_than": "lt"}


def _written(question: str) -> set[Decimal]:
    for pattern, number in _SPOKEN:
        question = re.sub(pattern, number, question)
    found = {Decimal(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", question)}
    # 말로 적은 배수
    return found | {Decimal(0), Decimal(50), Decimal(100), Decimal(200)}


def _won(question: str) -> set[Decimal]:
    """질문에 적힌 금액을 원으로. 모델이 단위를 바꿔 적어도 같은 금액이면 인정."""
    for pattern, number in _SPOKEN:
        question = re.sub(pattern, number, question)
    found = set()
    for match in re.finditer(r"(?:(\d[\d,]*(?:\.\d+)?)\s*조\s*)?(?:(\d[\d,]*)\s*(천)?\s*억)|(\d[\d,]*(?:\.\d+)?)\s*조", question):
        trillion = Decimal((match[1] or match[4] or "0").replace(",", ""))
        hundred = Decimal((match[2] or "0").replace(",", "")) * (1000 if match[3] else 1)
        found.add(trillion * _UNITS["조"] + hundred * _UNITS["억"])
    return found


_METRIC_WORD = re.compile(r"(?P<operating_margin>영업\s*이익\s*률)|(?P<operating_profit>영업\s*(?:이익|손익|손실|적자|흑자))|"
                          r"(?P<net_income>순\s*(?:이익|손익|손실|적자))|(?P<revenue>매출)")
_RATE = re.compile(r"(?:증가|성장|감소|증감)\s*[률율]|비율\s*(?:로|기준)")
_CHANGED_AMOUNT = re.compile(r"(?:증가|감소|증감)\s*액|금액\s*(?:\S{0,2}\s*)?(?:기준|으로|\))|[\(（]\s*금액")
_MOST = r"(?:가장|제일|많이|크게|심하게)\s*(?:\([^)]*\)\s*)?"
_DOWN_ORDER = re.compile(rf"감소\s*[률율액]|{_MOST}(?:줄|감소|빠[진졌]|떨어|깎)")
_UP_ORDER = re.compile(rf"(?:증가|성장)\s*[률율액]|{_MOST}(?:늘|증가|성장|뛴|뛰|오른|불어)")
_BIG_LOSS = re.compile(r"(?:적자|손실)(?:액)?\s*(?:규모)?\s*(?:가|이)?\s*(?:가장|제일)\s*(?:컸|큰|크|많)")


def _metric_before(question: str, end: int) -> str:
    found = [m.lastgroup for m in _METRIC_WORD.finditer(question[:end])]
    return found[-1] if found else ""


def read_order(question: str, screen: Screen) -> Screen:
    """증감률·증감액과 늘고 줄어든 방향은 질문에 적힌 말로 정함."""
    if loss := _BIG_LOSS.search(question):
        metric = _metric_before(question, loss.end()) or "operating_profit"
        kept = screen.conditions
        if not re.search(r"전환|돌아", question):
            # 손실 크기를 묻는데 전환으로 좁히지 않음
            kept = tuple(c for c in kept if not (c.metric == metric and c.kind == "turn"))
        if not any(c.metric == metric for c in kept):
            kept = (*kept, Condition(metric, "value", "lt"))
        screen = replace(screen, conditions=kept)
        return replace(screen, sort=metric, by_growth=False, by_change=False, descending=False)
    rate, amount = _RATE.search(question), _CHANGED_AMOUNT.search(question)
    down, up = _DOWN_ORDER.search(question), _UP_ORDER.search(question)
    if not (rate or amount):
        return screen
    order = down or up
    metric = _metric_before(question, (order or rate or amount).end())
    screen = replace(screen, by_growth=bool(rate), by_change=not rate, sort=metric or screen.sort)
    return replace(screen, descending=not down) if order else screen


def to_screen(plan: dict[str, Any], question: str) -> Screen:
    """모델의 인자를 검색 조건으로. 질문에 없는 숫자는 거부."""
    written, amounts = _written(question), _won(question)
    signed = bool(re.search(r"흑자|적자|손실|마이너스|플러스", question))
    conditions = []
    for item in plan.get("conditions") or []:
        metric, kind, unit = item.get("metric"), item.get("type"), item.get("unit")
        if metric not in METRICS or unit not in _UNITS:
            raise QueryError("검색 조건의 형식이 다릅니다.")
        if kind in ("turned_profit", "turned_loss"):
            conditions.append(Condition(metric, "turn", "gt" if kind == "turned_profit" else "lt"))
            continue
        try:
            number = Decimal(str(item.get("number") or 0).replace(",", ""))
        except InvalidOperation as exc:
            raise QueryError("검색 조건의 숫자를 읽지 못했습니다.") from exc
        # 부호를 묻지 않았는데 0과 견주는 크기 조건은 순서를 조건으로 옮긴 것
        if kind != "change" and number == 0 and not signed:
            continue
        # 증감 조건은 비율이라 금액 단위를 곱하지 않음
        if kind == "change":
            if unit in ("조", "억") and number and _CHANGED_AMOUNT.search(question):
                # 금액 순서를 조건으로 옮긴 것은 방향만 남김
                number, unit = Decimal(0), "none"
            if unit in ("조", "억") and number:
                raise QueryError("늘거나 줄어든 금액을 조건으로는 찾지 못합니다. 순서로 물어보세요.")
            factor = 1
        else:
            # 이미 원으로 바꿔 적은 금액
            factor = 1 if abs(number) in amounts else _UNITS[unit]
        if abs(number) not in written and abs(number * factor) not in amounts:
            raise QueryError(f"질문에 없는 숫자 {number}입니다.")
        op = _OPS.get(item.get("op"), "gt")
        conditions.append(Condition(metric, "growth" if kind == "change" else "value", op, number * factor))
    sort, of = plan.get("order_by"), plan.get("order_of")
    if sort not in METRICS:
        raise QueryError("순서를 정할 항목이 없습니다.")
    count = plan.get("count")
    market = plan.get("market")
    screen = Screen(tuple(conditions), sort=sort, by_growth=of == "growth_rate", by_change=of == "change_amount",
                  descending=plan.get("direction") != "smallest",
                  limit=count if type(count) is int and 1 <= count <= 50 else DEFAULT_LIMIT, limited=True,
                  market=market if market in ("KOSPI", "KOSDAQ") else "")
    return read_order(question, screen)


# 조건 읽기에만 쓰는 모델
MODEL = os.getenv("DART_SCREEN_MODEL", "qwen3:8b")


def _small_context(url: str, json: dict[str, Any], **kwargs: Any) -> Any:
    """8GB 그래픽카드에 올라가도록 문맥을 줄임."""
    import requests

    return requests.post(url, json={**json, "options": {**json["options"], "num_ctx": 4096}}, **kwargs)


def request_model(prompt: str, content: str, schema: dict[str, Any]) -> dict[str, Any]:
    return _request_json(prompt, content, schema, model=MODEL, transport_post=_small_context)


def understood(screen: Screen) -> str:
    """답에 함께 보여줄 검색 조건."""
    market = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}.get(screen.market, "전체 상장사")
    conditions = ", ".join(describe(c, screen.year) for c in screen.conditions) or "조건 없음"
    if screen.by_change:
        order = f"{NAMES[screen.sort]} {'늘어난' if screen.descending else '줄어든'} 금액 큰 순"
    elif screen.by_growth:
        order = f"{NAMES[screen.sort]} {'증가율 높은' if screen.descending else '감소율 큰'} 순"
    else:
        order = f"{NAMES[screen.sort]} {'큰' if screen.descending else '작은'} 순"
    return f"{market} · {conditions} · {order} {screen.limit}곳"


def read_screen(question: str, request: Callable[..., dict[str, Any]] = request_model) -> Screen:
    return to_screen(request(PROMPT, f"질문: {question}", SCHEMA), question)
