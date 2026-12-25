"""질문 자동 분기와 채팅 이어 묻기."""
import importlib
import sys
from pathlib import Path

import pytest

from dart_agent.agent import question_router
from dart_agent.agent.company_discovery import Found
from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.agent.question_router import reject_advice, route_by_rule, route_question, spell_results

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
web = importlib.import_module("apps.api.financial_app")
ROSTER = [Company("00000001", "가나전자", "000001")]


@pytest.fixture(autouse=True)
def _no_table_item(monkeypatch):
    monkeypatch.setattr(question_router, "spoken_item", lambda question: None)


def test_spoken_table_question_goes_to_table(monkeypatch):
    monkeypatch.setattr(question_router, "_request_json", lambda *a: {"kind": "other"})
    monkeypatch.setattr(question_router, "spoken_item", lambda question: "직원 평균 급여")
    assert route_question("가나전자 들어가면 보통 얼마 받아?", ROSTER) == "table"


@pytest.mark.parametrize("item, route", [("배당성향", "financial"), ("수주잔고", "financial"),
                                         ("소액주주 비율", "table")])
def test_amount_question_is_not_read_as_dividend(monkeypatch, item, route):
    monkeypatch.setattr(question_router, "_request_json", lambda *a: {"kind": "number"})
    monkeypatch.setattr(question_router, "spoken_item", lambda question: item)
    assert route_question("가나전자 마지막에 남은 이익은?", ROSTER) == route


@pytest.mark.parametrize("question, route", [
    ("가나전자 2025년 매출액은?", "financial"),
    ("가나전자 매출원가는?", "financial"),
    ("가나전자 영업이익이 줄어든 이유는?", "filing"),
    ("가나전자 수익성을 분석해줘", "analysis"),
    ("가나전자 실적과 사업 위험을 분석해줘", "integrated"),
    ("가나전자 원재료는 뭐야?", None),
])
def test_rules(question, route):
    assert route_by_rule(question) == route


@pytest.mark.parametrize("kind, route", [("number", "financial"), ("text", "filing"), ("analysis", "analysis")])
def test_model_decides_unclear_question(monkeypatch, kind, route):
    seen = []
    monkeypatch.setattr(question_router, "_request_json",
                        lambda prompt, content, schema: seen.append(content) or {"kind": kind})
    assert route_question("가나전자 원재료는 뭐야?", ROSTER) == route
    assert "가나전자" not in seen[0]


def test_unrelated_and_advice_are_refused(monkeypatch):
    monkeypatch.setattr(question_router, "_request_json", lambda *a: {"kind": "other"})
    with pytest.raises(QueryError, match="이렇게 물어보실"):
        route_question("가나전자 근처 맛집", ROSTER)
    with pytest.raises(QueryError, match="투자 추천"):
        reject_advice("가나전자 지금 사도 돼?")


class _Repo:
    def list_companies(self, as_of):
        return ROSTER


def _ask(question, session_id=None):
    return web._answer_auto(_Repo(), web.ChatBody(question=question, mode="auto"), session_id)


def test_found_companies_are_remembered_until_company_question(monkeypatch):
    item = Found("00000001", "가나전자", "000001", "core", "근거", "u")
    found = {"theme": "메모리", "found": [item], "companies": [vars(item)]}
    monkeypatch.setattr(web, "answer_company_discovery", lambda *a, **k: {"answer": "목록", **found})
    monkeypatch.setattr(web, "answer_list_followup",
                        lambda repo, q, theme, items, roster, **k: {**found, "answer": theme})
    monkeypatch.setattr(web, "answer_with_local_llm", lambda *a, **k: {"answer": "수치"})
    first = _ask("메모리 관련 회사 알려줘")
    session = first["session_id"]
    assert first["route"] == "discovery" and "found" not in first
    assert _ask("매출액 순서로 보여줘 top10", session)["answer"] == "메모리"
    ordinal = _ask("1위 회사 매출액은?", session)
    assert ordinal["resolved_question"] == "가나전자 매출액은?"
    assert ordinal["route_name"] == "재무 수치 조회"
    assert _ask("영업이익은?", session)["resolved_question"] == "가나전자 영업이익은?"


@pytest.mark.parametrize("question, expected", [
    ("가나전자 실적", "가나전자 매출액, 영업이익, 당기순이익"),
    ("가나전자 3분기 실적 작년보다 늘었어?", "가나전자 3분기 매출액, 영업이익, 당기순이익 작년보다 늘었어?"),
    ("실적은?", "매출액, 영업이익, 당기순이익은?"),
    ("가나전자 반도체 실적", "가나전자 반도체 실적"),
    ("가나전자 생산실적", "가나전자 생산실적"),
    ("가나전자 실적 전망", "가나전자 실적 전망"),
])
def test_results_mean_three_metrics(question, expected):
    assert spell_results(question, ROSTER) == expected


@pytest.mark.parametrize("question", ["가나전자 매출액은?", "가나전자 작년 매출 얼마야?", "가나전자 최근 3년 영업이익 추이는?",
                                      "별도 기준으로 가나전자 2025년 매출액을 알려주세요.", "가나전자 OFS 순이익 알려줘",
                                      "별도 기준으로 가나전자 2025년 부채총계를 알려주세요.", "가나전자 유럽 지역 매출액은?"])
def test_plain_amount_questions_do_not_use_the_model(monkeypatch, question):
    router = importlib.import_module("dart_agent.agent.question_router")
    monkeypatch.setattr(router, "_read_part", lambda masked: pytest.fail("모델 호출"))
    assert router.asked_part(question, _Repo().list_companies(None)) is None


@pytest.mark.parametrize("question, scope, route", [
    ("가나전자 매출은 어떤 제품에서 나와?", "product", "table"),
    ("가나전자 매출은 어느 나라에서 많이 나와?", "region", "table"),
    ("가나전자 매출이 한 고객에 몰려 있어?", "customer", "filing"),
    ("가나전자 영업이익은 어느 사업에서 나와?", "product", "filing"),
    ("가나전자 매출 큰 편이야?", "whole", "financial"),
])
def test_part_of_the_amount_is_not_answered_with_the_total(monkeypatch, question, scope, route):
    router = importlib.import_module("dart_agent.agent.question_router")
    monkeypatch.setattr(router, "_read_part", lambda masked: scope)
    assert router.route_question(question, _Repo().list_companies(None)) == route


def test_part_of_a_quarter_is_refused(monkeypatch):
    router = importlib.import_module("dart_agent.agent.question_router")
    monkeypatch.setattr(router, "_read_part", lambda masked: "region")
    with pytest.raises(router.QueryError, match="분기의 제품·지역별"):
        router.route_question("가나전자 3분기 매출은 어느 나라에서 나와?", _Repo().list_companies(None))
