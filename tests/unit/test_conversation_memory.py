"""앞 대화를 반영한 질문 완성."""
import pytest

from dart_agent.agent.company_discovery import Found
from dart_agent.agent.conversation_memory import (
    Conversation, ConversationStore, Turn, reject_unknown_company, reject_unnamed_company, replace_aliases, resolve,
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


@pytest.mark.parametrize("question", [
    "매출 늘어난 회사 찾아줘", "영업이익 큰 회사 알려줘", "배당 많이 주는 회사 찾아줘",
])
def test_company_search_does_not_reuse_previous_company(question):
    roster = [Company("00126380", "삼성전자", "005930")]
    memory = Conversation()
    memory.add(Turn("삼성전자 매출은?", "financial", (roster[0],), ("revenue",)))
    with pytest.raises(QueryError, match="주제"):
        resolve(question, memory, roster)


@pytest.mark.parametrize("question", [
    "매출은?", "이 회사 매출이 늘었어?", "주요 고객 회사 알려줘", "뭐 하는 회사야?",
])
def test_followup_still_reuses_previous_company(question):
    roster = [Company("00126380", "삼성전자", "005930")]
    memory = Conversation()
    memory.add(Turn("삼성전자 매출은?", "financial", (roster[0],), ("revenue",)))
    assert resolve(question, memory, roster).question.startswith("삼성전자")


LISTED = [Company("1", "KB금융", "105560"), Company("2", "신한지주", "055550"), Company("3", "삼성생명", "032830")]


@pytest.mark.parametrize("question, message", [
    ("동양생명 순이익은?", "동양생명"), ("그럼 신한카드는?", "신한지주의 자료"), ("국민은행 영업이익은?", "KB금융의 자료"),
    ("메리츠화재 순이익은?", "메리츠화재"), ("가나다증권 매출은?", "가나다증권"),
])
def test_unknown_company_is_not_replaced_by_the_last_one(question, message):
    with pytest.raises(QueryError, match=message):
        reject_unknown_company(question, LISTED, {"삼성생보": "삼성생명", "신한금융지주": "신한지주"})


@pytest.mark.parametrize("question", [
    "삼성생명 순이익은?", "신용카드 매출은?", "생명보험 비중은?", "은행 회사 뭐 있어?", "증권사 순이익 순위", "영업이익은?",
    "저축은행 중 ROE 높은 곳", "KB금융과 신한지주 비교", "신한금융지주 순이익은?",
])
def test_ordinary_words_are_not_companies(question):
    reject_unknown_company(question, LISTED, {"삼성생보": "삼성생명", "신한금융지주": "신한지주"})


def test_short_alias_needs_a_particle():
    aliases = {"신한": "신한지주"}
    assert replace_aliases("신한 순이익은?", LISTED, aliases) == "신한지주 순이익은?"
    assert replace_aliases("신한은 어때?", LISTED, aliases) == "신한지주은 어때?"
    assert replace_aliases("신한울 원전", LISTED, aliases) == "신한울 원전"


def test_two_companies_asked_one_by_one_are_compared():
    memory = Conversation(turns=[Turn("신한지주 순이익은?", "financial", (LISTED[1],), ("net_income",)),
                                 Turn("KB금융 순이익은?", "financial", (LISTED[0],), ("net_income",))])
    question = resolve("둘이 순이익 비교해줘", memory, LISTED).question
    assert "신한지주" in question and "KB금융" in question


@pytest.mark.parametrize("question", [
    "하닉 영업이익은?", "현백 작년 영업익", "당근마켓 순이익은?", "작년 당근마켓 직원 수는?", "당근마켓 자사주 샀어?",
])
def test_unknown_word_before_value_is_not_the_last_company(question):
    with pytest.raises(QueryError, match="회사명으로 확인하지 못"):
        reject_unnamed_company(question, _after("가나전자 매출액"), [A])


@pytest.mark.parametrize("question", [
    "영업이익은?", "그럼 부채비율은?", "올해 3분기 누적 영업이익은?", "별도 기준으로는 매출 얼마야", "그 회사 직원 수는?",
    "최근 3년 영업이익 추이", "작년이랑 비교하면 순이익 늘었어?", "코스닥 영업이익 상위 10개", "원재료는 뭐야?", "왜?",
])
def test_ordinary_followups_are_kept(question):
    reject_unnamed_company(question, _after("가나전자 매출액"), [A])


def test_first_question_has_nothing_to_inherit():
    reject_unnamed_company("당근마켓 순이익은?", Conversation(), [A])


_NAMES = [Company(str(i), name, f"{i:06d}") for i, name in enumerate(
    ("SK", "SK바이오사이언스", "POSCO홀딩스", "포스코인터내셔널", "HD현대일렉트릭", "삼성전자", "현대자동차", "LG", "LG이노텍", "에코프로", "에코프로비엠"), 1)]
_SHORT = {"포스코": "POSCO홀딩스", "현대차": "현대자동차"}


@pytest.mark.parametrize("question, near", [
    ("포스코인터 매출액은?", "포스코인터내셔널"), ("SK바이오사 매출은?", "SK바이오사이언스"), ("LG이노 영업이익은?", "LG이노텍"),
    ("에코프로비 매출액은?", "에코프로비엠"), ("SK없는회사이름은 매출이 얼마야?", ""),
])
def test_partial_name_is_not_answered_as_another_company(question, near):
    from dart_agent.agent.conversation_memory import reject_partial_name
    with pytest.raises(QueryError, match="찾지 못했습니다") as refused:
        reject_partial_name(question, replace_aliases(question, _NAMES, _SHORT), _NAMES, _SHORT)
    assert near in str(refused.value)


@pytest.mark.parametrize("question", ["삼성전자매출액", "삼성전자가 번 돈", "현대차그룹 매출은?", "현대차랑 삼성전자 비교", "SK 매출액은?", "삼성전자총정리해줘",
                                      "LG이노텍은 매출이 얼마야?", "포스코 매출액은?"])
def test_full_names_pass(question):
    from dart_agent.agent.conversation_memory import reject_partial_name
    reject_partial_name(question, replace_aliases(question, _NAMES, _SHORT), _NAMES, _SHORT)


def test_missing_middle_of_a_name_is_suggested():
    from dart_agent.agent.conversation_memory import reject_misspelled_company
    with pytest.raises(QueryError, match="HD현대일렉트릭"):
        reject_misspelled_company("HD일렉트릭 매출액은?", _NAMES)
