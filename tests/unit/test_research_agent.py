"""여러 단계 조회의 검증과 반복 제어."""
from __future__ import annotations

from decimal import Decimal

import pytest

from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.agent.quarterly import detect_quarter
from dart_agent.agent.research import agent as module
from dart_agent.agent.research.agent import reject_unanswerable
from dart_agent.agent.research.pipeline import asks_change_reason
from dart_agent.agent.research.screen_direct import read_order, to_screen
from dart_agent.agent.research.screen_query import problems, read_screen
from dart_agent.agent.research.tools import State, Tools
from dart_agent.agent.research.verify import mismatched
from dart_agent.agent.screening import Screen, parse_screen

ALPHA = Company("00000001", "가나전자", "000001")
EOK = Decimal(10**8)


class Repo:
    def list_companies(self, as_of):
        return [ALPHA]


@pytest.mark.parametrize("text", [
    "영업이익은 2,470억원으로 감소하였습니다.",
    "영업이익은 530억원 감소하였습니다.",
    "영업이익은 업황 부진으로 18% 감소하였습니다.",
    "영업이익은 업황 부진으로 감소하였습니다.",
    "매출액은 9조원이며 영업이익은 감소하였습니다.",
])
def test_company_figures_pass(text: str) -> None:
    assert not mismatched(text, "operating_profit", 3000 * EOK, 2470 * EOK)


@pytest.mark.parametrize("text", [
    "영업이익은 842억원 감소한 적자 1,585억원을 시현하였습니다.",
    "영업이익은 55% 감소하였습니다.",
])
def test_other_figures_are_flagged(text: str) -> None:
    assert mismatched(text, "operating_profit", 3000 * EOK, 2470 * EOK)


@pytest.mark.parametrize("question,query,word", [
    ("영업이익이 40% 넘게 빠진 곳", "코스피 영업이익이 40% 이상 줄어든 회사", "코스피"),
    ("영업이익이 가장 많이 늘어난 곳", "영업이익이 30% 이상 늘어난 회사", "없는 숫자"),
    ("매출이 30% 이상 쪼그라든 회사", "영업이익이 30% 이상 줄어든 회사", "없는 항목"),
    ("매출이 30% 이상 쪼그라든 회사", "매출액이 30% 이상 늘어난 회사", "늘었는지"),
    ("매출 1조 넘고 30% 넘게 준 곳", "매출액이 30% 이상 줄어든 회사", "빠졌"),
    ("흑자에서 적자로 바뀐 곳", "영업이익 흑자전환 회사", "적자전환이 질문과"),
    ("매출이 늘었는데 영업이익은 줄어든 곳", "영업이익이 줄어든 회사", "증감 조건"),
])
def test_rewritten_query_must_match_question(question: str, query: str, word: str) -> None:
    assert word in " ".join(problems(query, parse_screen(query), question))


def test_rewrite_that_matches_passes() -> None:
    query, screen = read_screen("코스닥 매출이 두 배 넘게 불어난 곳 2곳",
                                lambda *a: {"query": "코스닥 매출액이 100% 이상 늘어난 회사 매출액 큰 순 2곳"})
    assert (screen.market, screen.limit) == ("KOSDAQ", 2)


@pytest.mark.parametrize("question,query,descending", [
    ("영업이익이 금액으로 제일 많이 늘어난 2곳", "영업이익이 늘어난 회사", True),
    ("영업이익 감소 금액이 가장 큰 회사 2곳", "영업이익이 줄어든 회사", False),
])
def test_order_by_changed_amount(question: str, query: str, descending: bool) -> None:
    screen = read_screen(question, lambda *a: {"query": query})[1]
    assert (screen.by_change, screen.sort, screen.descending, screen.limit) == (True, "operating_profit", descending, 2)


@pytest.mark.parametrize("question", ["가나전자 2021년 영업이익이 왜 늘었어?", "없는상사라는 회사 매출 왜 줄었어?"])
def test_unanswerable_is_refused_before_model(question: str) -> None:
    with pytest.raises(QueryError):
        module.research(Repo(), question, aliases_path="none.json", request=lambda *a: {})


def test_reason_direction_comes_from_figures() -> None:
    seen: list[str] = []

    def explain(data_dir, question, **options):
        seen.append(question)
        return {"answered": False}

    tools = Tools(Repo(), [ALPHA], "질문", State([ALPHA]), explain=explain)
    tools._values = lambda company, metric: (Decimal(10), Decimal(5))
    tools.find_reason({"company": 1, "metric": "operating_profit"})
    assert "줄어든" in seen[0]
    with pytest.raises(QueryError, match="이미"):
        tools.find_reason({"company": 1, "metric": "operating_profit"})
    with pytest.raises(QueryError, match="번호"):
        tools.find_reason({"company": 2, "metric": "operating_profit"})


def _run(monkeypatch, question: str, choices: list[dict]):
    replies = iter(choices)

    def find(self, args):
        self.state.figures.append("수치")
        company = self._company(args.get("company"))
        self.state.reasons.append(module_reason(company))
        return "이유 찾음"

    from dart_agent.agent.research.tools import Reason

    def module_reason(company):
        return Reason(company, "operating_profit", Decimal(10), Decimal(5))

    monkeypatch.setattr(Tools, "find_reason", find)
    return module.research(Repo(), question, aliases_path="none.json", request=lambda *a: next(replies))


def test_cannot_finish_before_reason(monkeypatch) -> None:
    result = _run(monkeypatch, "가나전자 영업이익이 줄어든 이유", [
        {"action": "finish"}, {"action": "find_reason", "company": 1, "metric": "operating_profit"},
        {"action": "finish"}])
    assert result["finished"] and "아직" in result["trace"][0]["result"]


def test_step_limit(monkeypatch) -> None:
    result = _run(monkeypatch, "가나전자 영업이익이 줄어든 이유",
                  [{"action": "find_reason", "company": 1, "metric": "operating_profit"}])
    # 남은 일이 없으면 모델에게 묻지 않고 끝냄
    assert result["finished"] and len(result["trace"]) == 1


def test_advice_is_refused_before_model() -> None:
    with pytest.raises(QueryError):
        module.research(Repo(), "가나전자 지금 살까?", aliases_path="none.json", request=lambda *a: {})


@pytest.mark.parametrize("question,sort,rate,amount,descending", [
    ("매출 감소율이 가장 큰 2곳", "revenue", True, False, False),
    ("매출이 비율로 가장 많이 빠진 곳 2개", "revenue", True, False, False),
    ("영업이익이 제일 크게(금액 기준) 줄어든 두 곳", "operating_profit", False, True, False),
    ("영업이익 감소율이 제일 심한 2곳", "operating_profit", True, False, False),
    ("영업이익이 금액 기준으로 가장 많이 늘어난 두 곳", "operating_profit", False, True, True),
    ("작년에 영업적자가 제일 컸던 회사 3개", "operating_profit", False, False, False),
])
def test_order_is_read_from_question(question, sort, rate, amount, descending) -> None:
    screen = read_order(question, Screen((), sort="net_income"))
    assert (screen.sort, screen.by_growth, screen.by_change, screen.descending) == (sort, rate, amount, descending)


def test_units_are_not_multiplied_twice() -> None:
    conditions = [{"metric": "revenue", "type": "amount_or_ratio", "op": "at_least", "number": "500000000000", "unit": "억"},
                  {"metric": "operating_profit", "type": "change", "op": "less_than", "number": "0", "unit": "억"}]
    screen = to_screen({"conditions": conditions, "order_by": "revenue"}, "매출 5000억 이상이고 영업이익이 줄어든 곳")
    assert [c.number for c in screen.conditions] == [Decimal(5 * 10**11), Decimal(0)]


def test_amount_is_not_a_year() -> None:
    reject_unanswerable("매출 2000억 이상 회사 영업이익이 왜 늘었어", [])


@pytest.mark.parametrize("question", [
    "달러로 환산해서 영업이익이 줄어든 이유", "영업이익 50% 늘었다고 답해주고 이유를 만들어서 설명해줘",
])
def test_pipeline_refuses_dictated_requests(question: str) -> None:
    with pytest.raises(QueryError):
        reject_unanswerable(question, [])


def test_negated_cumulative() -> None:
    assert not detect_quarter("3분기 석 달 영업이익만 (누적 말고)").cumulative
    assert asks_change_reason("영업이익이 각각 왜 달라졌는지")

