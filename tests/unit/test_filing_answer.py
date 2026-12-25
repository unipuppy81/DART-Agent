"""공시 답변의 근거 확인."""
import pytest

from dart_agent.disclosures import filing_answer
from dart_agent.disclosures.filing_answer import best_sentence, generate_answer, support

PASSAGES = [
    {"text": "시장은 꾸준히 성장하고 있습니다. 경쟁이 심해지고 있습니다.", "section_path": "사업의 개요",
     "paragraph_no": 1, "source_url": "u"},
    {"text": "당사의 원재료는 밀가루와 팜유입니다. 2025년 매입액은 1,200억 원입니다.", "section_path": "원재료",
     "paragraph_no": 2, "source_url": "u"},
]


def _model(monkeypatch, **plan):
    monkeypatch.setattr(filing_answer, "_request_json",
                        lambda *a, **k: {"passages": [2], "answerable": True, "answer": "", **plan})


def test_answer_keeps_original_quote(monkeypatch):
    _model(monkeypatch, answer="원재료는 밀가루와 팜유입니다.")
    made = generate_answer("원재료는?", PASSAGES)
    assert made["evidence"][0]["quote"] == "당사의 원재료는 밀가루와 팜유입니다."
    assert made["evidence"][0]["paragraph_no"] == 2


def test_wrong_passage_number_is_corrected(monkeypatch):
    _model(monkeypatch, passages=[1], answer="원재료는 밀가루와 팜유입니다.")
    assert generate_answer("원재료는?", PASSAGES)["evidence"][0]["paragraph_no"] == 2


@pytest.mark.parametrize("plan", [
    {"answer": "원재료는 브라질에서 수입한 커피콩입니다."},
    {"answer": "2025년 매입액은 1,500억 원입니다."},
    {"answerable": False, "answer": "원재료는 밀가루와 팜유입니다."},
    {"answer": ""},
])
def test_unsupported_answer_is_dropped(monkeypatch, plan):
    _model(monkeypatch, **plan)
    assert generate_answer("질문", PASSAGES) is None


def test_numbers_must_exist_in_passage():
    assert support("매입액은 1,200억 원입니다", PASSAGES[1]["text"]) > 0.6
    assert support("매입액은 1,201억 원입니다", PASSAGES[1]["text"]) == 0
    assert best_sentence("매입액은 1,200억 원", PASSAGES[1]["text"]).startswith("2025년")


def test_seller_is_not_given_for_supplier_question(monkeypatch):
    passages = [{**PASSAGES[0], "text": "당사는 상해 법인과 심양 법인에 제품을 공급하고 있습니다."}]
    _model(monkeypatch, passages=[1], answer="상해 법인과 심양 법인에 공급하고 있습니다.")
    assert generate_answer("원재료를 어디서 사 와?", passages) is None
    assert generate_answer("제품을 어디에 공급해?", passages)


@pytest.mark.parametrize("sentence, answered", [
    ("시장의 대부분은 가나전자, 다라전자 같은 글로벌 기업들이 차지하고 있습니다.", False),
    ("당사의 고객은 가나전자, 다라전자 같은 글로벌 기업들입니다.", True),
    ("국내 시장은 가나전자, 다라전자 같은 글로벌 기업들입니다.", True),
])
def test_market_description_is_not_the_companys_own(monkeypatch, sentence, answered):
    from dart_agent.disclosures import filing_answer as module
    monkeypatch.setattr(module, "_request_json", lambda *a, **k: {
        "passages": [1], "answerable": True, "answer": "가나전자, 다라전자 같은 글로벌 기업들입니다."})
    made = module.generate_answer("마바반도체 주요 고객은?", [{"text": sentence}], company="마바반도체")
    assert bool(made) is answered
