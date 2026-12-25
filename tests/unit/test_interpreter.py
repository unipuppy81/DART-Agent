"""모델 해석 결과의 검사와 변환."""
from __future__ import annotations

from decimal import Decimal

import pytest

from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.agent.interpreter.checks import check, normalize
from dart_agent.agent.interpreter.engine import Session, choose, quick_plan
from dart_agent.agent.interpreter.execute import event_words, period_words, to_screen

ALPHA = Company("00000001", "가나전자", "000001")


def plan(*tasks: dict, target: str = "named") -> dict:
    return {"unsupported": "none", "target": target, "tasks": list(tasks)}


def money(**values) -> dict:
    return {"tool": "financials", "metrics": ["operating_profit"], **values}


def problems(value: dict, question: str, named=(ALPHA,), **state) -> str:
    options = {"has_company": False, "has_list": False, **state}
    return " ".join(check(value, question, named, **options))


@pytest.mark.parametrize("question,task,word", [
    ("가나전자 재작년이랑 작년 영업이익", money(years=[2024]), "연도"),
    ("가나전자 영업이익 흑자로 돌아선 거 맞아?", money(), "두 해"),
    ("가나전자 3분기 영업이익", money(), "분기"),
    ("가나전자 별도 영업이익", money(), "별도"),
    ("가나전자 영업이익이랑 매출액", money(), "지표"),
    ("가나전자 영업이익과 전환사채 금액", money(), "events"),
    ("가나전자 영업이익과 주당 배당금", money(), "table"),
])
def test_missing_condition_is_reported(question: str, task: dict, word: str) -> None:
    assert word in problems(plan(task), question)


def test_complete_request_passes() -> None:
    task = money(years=[2024, 2025], basis="OFS")
    assert not problems(plan(task), "가나전자 별도 영업이익 재작년이랑 작년 비교")


def test_screen_numbers_must_match_question() -> None:
    condition = {"metric": "revenue", "kind": "value", "op": "gt", "amount": {"number": "5", "unit": "조"}}
    screen = {"tool": "screen", "conditions": [condition], "limit": 3}
    assert not problems(plan(screen, target="all"), "매출 5조 넘는 곳 3개", named=())
    assert "없는 숫자" in problems(plan(screen, target="all"), "매출 많은 곳 3개", named=())
    assert "빠졌" in problems(plan(screen, target="all"), "매출 7조 넘는 곳 3개", named=())
    assert to_screen(screen).conditions[0].number == Decimal(5 * 10**12)
    assert to_screen(screen).limit == 3


def test_code_fills_readable_conditions() -> None:
    screen = {"tool": "screen", "sort": "revenue", "years": [2023], "items": ["salary"]}
    task = normalize(plan(screen, target="all"), "코스닥 매출 상위 다섯 곳", ())["tasks"][0]
    assert (task["market"], task["limit"]) == ("KOSDAQ", 5)
    assert "years" not in task and "items" not in task
    task = normalize(plan(money()), "가나전자 3분기 누적 영업이익", (ALPHA,))["tasks"][0]
    assert task["quarter"] == "q3_ytd"
    task = normalize(plan(money()), "가나전자 영업이익 최근 3년", (ALPHA,))["tasks"][0]
    assert task["years"] == [2023, 2024, 2025]


@pytest.mark.parametrize("question,years", [
    ("가나전자 영업이익 재작년이랑 작년 비교", [2024, 2025]),
    ("가나전자 작년에 영업이익 흑자로 돌아섰어?", [2024, 2025]),
])
def test_compared_years_are_filled(question: str, years: list[int]) -> None:
    assert normalize(plan(money()), question, (ALPHA,))["tasks"][0]["years"] == years


def test_event_range_and_cumulative_follow_up() -> None:
    event = {"tool": "events", "events": ["buyback"]}
    assert normalize(plan(event), "가나전자 2025년부터 자사주 취득", (ALPHA,))["tasks"][0]["years"] == [2025, 2026]
    previous = plan(money(quarter="q3"))
    task = normalize(plan(money()), "누적으로는?", (), previous=previous)["tasks"][0]
    assert task["quarter"] == "q3_ytd"
    assert "events" in problems(plan(event, target="all"), "지분 팔아치운 기관", named=())


def test_company_tools_require_company() -> None:
    assert "회사" in problems(plan(money()), "영업이익 얼마", named=())
    assert "screen" in problems(plan({"tool": "screen", "sort": "revenue"}, target="all"), "가나전자 매출 순위")


def test_topic_must_be_written_in_question() -> None:
    task = {"tool": "theme", "topic": "반도체"}
    assert "topic" in problems(plan(task, target="all"), "로봇 만드는 곳", named=())


def test_quick_plan_only_for_certain_questions() -> None:
    assert quick_plan("가나전자", (ALPHA,))["tasks"][0]["tool"] == "overview"
    task = quick_plan("가나전자 2024년 별도 영업이익 알려줘", (ALPHA,))["tasks"][0]
    assert (task["metrics"], task["years"], task["basis"]) == (["operating_profit"], [2024], "OFS")
    assert quick_plan("가나전자 작년보다 영업이익 늘었어?", (ALPHA,)) is None
    assert quick_plan("가나전자 영업이익이랑 전환사채", (ALPHA,)) is None
    assert quick_plan("영업이익 얼마야", ()) is None


def test_period_and_event_words() -> None:
    assert period_words({"years": [2025, 2024]}) == "2024년 2025년"
    assert period_words({"quarter": "q3_ytd", "years": [2025, 2026]}) == "3분기 누적 전년 동기"
    with pytest.raises(QueryError):
        period_words({"years": [2021]})
    assert event_words({"events": ["buyback"], "years": [2026]}, (ALPHA,)) == "가나전자 2026년 자사주 취득"


def test_retries_once_then_asks_back() -> None:
    calls: list[str] = []

    def wrong(prompt, content, schema):
        calls.append(content)
        return plan(money())

    with pytest.raises(QueryError, match="이해하지 못해"):
        choose("가나전자 영업이익과 전환사채", (ALPHA,), Session(), wrong)
    assert len(calls) == 2 and "문제" in calls[1]


def test_unsupported_is_refused() -> None:
    reply = {"unsupported": "price_or_forecast", "target": "named", "tasks": []}
    with pytest.raises(QueryError, match="주가"):
        choose("가나전자 내년엔 어떨까", (ALPHA,), Session(), lambda *args: reply)
