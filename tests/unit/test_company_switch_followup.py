"""후속 질문의 기업 전환과 지표 상속 검증."""
from dart_agent.agent.conversation_context import ConversationContext, context_from_result, expand_followup
from dart_agent.agent.financial_query import Company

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
