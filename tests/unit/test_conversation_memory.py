"""앞 대화를 반영한 질문 완성."""
import pytest

from dart_agent.agent.company_discovery import Found
from dart_agent.agent.conversation_memory import (
    Conversation, ConversationStore, Turn, replace_aliases, resolve,
)
from dart_agent.agent.financial_query import Company, QueryError

A = Company("1", "가나전자", "000001")
B = Company("2", "다라식품", "000002")
ROSTER = [A, B, Company("3", "현대자동차", "005380"), Company("4", "현대차증권", "001500")]


def _after(question, route="financial", companies=(A,), metrics=("revenue",), basis="CFS"):
    return Conversation(turns=[Turn(question, route, companies, metrics, basis)])


@pytest.mark.parametrize("memory, question, expected", [
    (_after("가나전자 매출액은?"), "영업이익은?", "가나전자 영업이익은?"),
    (_after("가나전자 매출액은?"), "그 회사 부채총계는?", "가나전자 부채총계는?"),
    (_after("가나전자 매출액은?"), "별도로는?", "가나전자 별도 매출액은?"),
    (_after("가나전자 매출액은?"), "왜?", "가나전자 매출액 변동 왜?"),
    (_after("가나전자 별도 매출액은?", basis="OFS"), "영업이익은?", "가나전자 별도 영업이익은?"),
    (_after("가나전자 매출액은?"), "그럼 다라식품은?", "다라식품 매출액은?"),
    (_after("가나전자 주요 제품은 뭐야?", "filing", metrics=()), "다라식품은?", "다라식품 주요 제품은 뭐야?"),
    (_after("가나전자와 다라식품 매출 비교", companies=(A, B)), "둘 다 영업이익률은?", "가나전자, 다라식품 영업이익률은?"),
    (Conversation(), "영업이익은?", "영업이익은?"),
])
def test_fills_missing_condition(memory, question, expected):
    assert resolve(question, memory, ROSTER).question == expected


def test_explicit_company_and_basis_are_kept():
    memory = _after("가나전자 별도 매출액은?", basis="OFS")
    assert resolve("다라식품 연결 영업이익은?", memory, ROSTER).question == "다라식품 연결 영업이익은?"
    assert resolve("연결 영업이익은?", memory, ROSTER).question == "가나전자 연결 영업이익은?"


def _list_memory():
    found = [Found(c.corp_code, c.corp_name, c.stock_code, "core", "근거", "u") for c in (A, B)]
    return Conversation(turns=[Turn("식품주", "discovery", ())], theme="식품", found=found,
                        shown=[A, B], on_list=True)


def test_list_references():
    memory = _list_memory()
    assert resolve("얘네 free cash flow", memory, ROSTER).on_list
    assert resolve("영업이익률 높은 순으로 3개", memory, ROSTER).on_list
    assert resolve("두 번째 회사는 뭐 만들어?", memory, ROSTER).question == "다라식품 뭐 만들어?"
    with pytest.raises(QueryError, match="2곳"):
        resolve("5번째 회사 매출은?", memory, ROSTER)
    with pytest.raises(QueryError, match="회사를 하나 정해"):
        resolve("원재료는 어디서 사?", memory, ROSTER)


def test_plural_reference_returns_to_list():
    memory = _list_memory()
    memory.add(Turn("가나전자 매출액은?", "financial", (A,), ("revenue",), "CFS"))
    memory.on_list = False
    assert resolve("저 회사들 부채총계 큰 순서", memory, ROSTER).on_list
    assert not resolve("부채총계는?", memory, ROSTER).on_list


def test_aliases_do_not_touch_other_companies():
    aliases = {"현대차": "현대자동차"}
    assert replace_aliases("현대차 매출", ROSTER, aliases) == "현대자동차 매출"
    assert replace_aliases("현대차증권 매출", ROSTER, aliases) == "현대차증권 매출"


def test_store_separates_and_expires_conversations():
    store = ConversationStore(ttl=100)
    first, memory = store.get(None)
    memory.add(Turn("질문", "financial", (A,)))
    assert store.get(first)[1].last.question == "질문"
    assert store.get("모르는 값")[1].last is None
    store._ttl = -1
    assert store.get(first)[1].last is None
