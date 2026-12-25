"""함께 물은 항목을 말없이 빠뜨리지 않기."""
import pytest

from dart_agent.agent.question_router import omitted_note
from dart_agent.disclosures.table_search import focus_columns
from dart_agent.disclosures.tables import Table


@pytest.mark.parametrize("question,route,word", [
    ("가나전자 영업이익과 전환사채 금액", "financial", "전환사채 공시"),
    ("가나전자 직원 수랑 배당금", "table", "직원"),
])
def test_missed_item_is_told(question, route, word):
    note = omitted_note(question, route)
    assert "포함하지 않은 항목" in note and word in note


@pytest.mark.parametrize("question,route", [
    ("가나전자 영업이익", "financial"), ("가나전자 부채비율", "financial"),
    ("가나전자 소액주주 지분율", "table"), ("가나전자 배당금", "table"),
])
def test_single_item_has_no_note(question, route):
    assert omitted_note(question, route) == ""
