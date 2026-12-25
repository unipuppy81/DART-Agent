"""서버 검증 결과만 후속 질문에 상속하는지 확인."""
from __future__ import annotations

from dart_agent.agent.conversation_context import ConversationContext, context_from_result, expand_followup
from dart_agent.agent.financial_query import Company


COMPANIES = [
    Company("00126380", "삼성전자", "005930"),
    Company("00164779", "SK하이닉스", "000660"),
]
CTX = ConversationContext(("00126380",), 2025, "CFS")


def test_followup_inherits_company_year_and_basis():
    assert expand_followup("그럼 영업이익은?", CTX, COMPANIES) == "그럼 영업이익은? 005930 2025년 연결"


def test_short_metric_only_followup():
    assert expand_followup("매출액은?", CTX, COMPANIES) == "매출액은? 005930 2025년 연결"


def test_explicit_new_company_is_not_overwritten():
    assert expand_followup("그럼 SK하이닉스 매출액은?", CTX, COMPANIES) == "그럼 SK하이닉스 매출액은? 2025년 연결"


def test_explicit_year_and_basis_preserved():
    assert expand_followup("그럼 2024년 별도 영업이익은?", CTX, COMPANIES) == "그럼 2024년 별도 영업이익은? 005930"


def test_unrelated_question_has_no_silent_inheritance():
    assert expand_followup("내년 주가를 예측해줘", CTX, COMPANIES) == "내년 주가를 예측해줘"


def test_unknown_previous_company_is_not_invented():
    assert expand_followup("그럼 영업이익은?", ConversationContext(("99999999",), 2025, "CFS"), COMPANIES) == "그럼 영업이익은?"


def test_context_must_come_from_validated_result():
    assert context_from_result({"companies": [{"corp_code": "00126380"}], "year": 2025, "financial_basis": "CFS"}) == CTX
    assert context_from_result({"companies": [{"corp_code": "bad"}], "year": 2025, "financial_basis": "CFS"}) is None
    assert context_from_result({"companies": [{"corp_code": "00126380"}], "year": 2025, "financial_basis": "CFS+OFS"}) is None


def test_multiple_companies_preserved():
    ctx = ConversationContext(("00126380", "00164779"), 2025, "OFS")
    assert expand_followup("그럼 영업이익은?", ctx, COMPANIES) == "그럼 영업이익은? 005930 000660 2025년 별도"


# 후속 질문의 기업 전환과 지표 상속 검증

ROSTER = [
    Company("00126380", "삼성전자", "005930"),
    Company("00164779", "SK하이닉스", "000660"),
    Company("00164742", "LG전자", "066570"),
]

def test_result_metric_is_recorded():
    result = {"companies": [{"corp_code": "00126380"}], "year": 2025,
              "financial_basis": "CFS", "facts": [{"metric_code": "operating_profit", "available": True}]}
    ctx = context_from_result(result)
    assert ctx is not None and ctx.metric_codes == ("operating_profit",)

def test_company_switch_uses_previous_single_metric_case_insensitively():
    ctx = ConversationContext(("00126380",), 2025, "CFS", ("operating_profit",))
    assert expand_followup("lg전자는?", ctx, ROSTER) == "066570 2025년 연결 영업이익은?"
    assert expand_followup("그럼 LG전자는?", ctx, ROSTER) == "066570 2025년 연결 영업이익은?"

def test_company_switch_does_not_guess_multi_metric():
    ctx = ConversationContext(("00126380",), 2025, "CFS", ("revenue", "operating_profit"))
    assert expand_followup("LG전자는?", ctx, ROSTER) == "LG전자는?"

def test_unknown_company_is_not_guessed():
    ctx = ConversationContext(("00126380",), 2025, "CFS", ("revenue",))
    assert expand_followup("알수없는기업은?", ctx, ROSTER) == "알수없는기업은?"

def test_next_metric_updates_context():
    ctx = context_from_result({"companies": [{"corp_code": "00126380"}],
        "year": 2025, "financial_basis": "OFS", "facts": [{"metric_code": "net_income"}]})
    assert expand_followup("LG전자는?", ctx, ROSTER) == "066570 2025년 별도 당기순이익은?"
