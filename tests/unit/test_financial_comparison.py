"""재무 질의 두 기업 비교 결론: 정밀도, 누락, 순위, 근거 회귀 테스트."""

from datetime import date
from decimal import Decimal

from dart_agent.agent.financial_query import Company, answer_question


A = Company("00126380", "삼성전자", "005930")
B = Company("00164779", "SK하이닉스", "000660")
SAMPLE = {
    (A.corp_code, "revenue"): 333605938000000,
    (A.corp_code, "operating_profit"): 43601051000000,
    (B.corp_code, "revenue"): 97146675000000,
    (B.corp_code, "operating_profit"): 47206319000000,
}


class Repository:
    def __init__(self, *, amounts=None, statuses=None):
        self.amounts = SAMPLE.copy() if amounts is None else amounts
        self.statuses = {A.corp_code: "pass", B.corp_code: "pass"} if statuses is None else statuses

    def list_companies(self, as_of):
        assert as_of == date(2026, 12, 21)
        return [A, B]

    def financials(self, request):
        results = []
        for company in request.companies:
            if self.statuses.get(company.corp_code) != "pass":
                continue
            for metric in request.db_metrics:
                value = self.amounts.get((company.corp_code, metric))
                if value is None:
                    continue
                results.append({"corp_code": company.corp_code,
                                "metric_code": metric, "amount": Decimal(value),
                                "currency": "KRW", "fs_div": request.financial_basis,
                                "quality_status": "pass", "rcept_no": "20260310002820",
                                "source_sha256": "a" * 64, "row_sha256": "b" * 64})
        return results

    def quality_statuses(self, request):
        return {company.corp_code: self.statuses[company.corp_code]
                for company in request.companies if company.corp_code in self.statuses}


def ask(question, **kwargs):
    return answer_question(Repository(**kwargs), question, as_of="20261221", default_year=2025)


def test_higher_operating_margin_explicit_conclusion():
    result = ask("2025년 삼성전자와 SK하이닉스 중 연결 영업이익률이 높은 기업은?")
    assert "SK하이닉스가 삼성전자보다 35.52%p 높습니다." in result["answer"]
    assert "48.59%" in result["answer"]
    assert "13.07%" in result["answer"]
    assert len(result["comparisons"]) == 1
    comparison = result["comparisons"][0]
    assert comparison["metric_code"] == "operating_margin"
    assert comparison["status"] == "compared"
    assert comparison["higher_corp_code"] == B.corp_code
    assert comparison["lower_corp_code"] == A.corp_code
    assert comparison["difference"] == "35.52"
    assert comparison["unit"] == "%p"
    assert set(comparison["source_corp_codes"]) == {A.corp_code, B.corp_code}
    assert "출처 (OpenDART 사업보고서)" in result["answer"]


def test_lower_operating_margin_explicit_conclusion():
    result = ask("삼성전자와 SK하이닉스 중 2025년 연결 영업이익률이 낮은 곳은?")
    assert "삼성전자가 SK하이닉스보다 35.52%p 낮습니다." in result["answer"]


def test_two_metrics_compared_independently_with_exact_won():
    result = ask("2025년 삼성전자와 SK하이닉스 연결 매출액과 영업이익 비교해줘")
    assert len(result["comparisons"]) == 2
    revenue_diff = 333605938000000 - 97146675000000
    income_diff = 47206319000000 - 43601051000000
    assert f"삼성전자가 SK하이닉스보다 {revenue_diff:,}원 높습니다." in result["answer"]
    assert f"SK하이닉스가 삼성전자보다 {income_diff:,}원 높습니다." in result["answer"]
    assert [item["unit"] for item in result["comparisons"]] == ["원", "원"]


def test_tied_numbers_do_not_claim_winner():
    amounts = {(A.corp_code, "revenue"): 10, (B.corp_code, "revenue"): 10}
    result = ask("삼성전자와 SK하이닉스 2025년 연결 매출액 비교", amounts=amounts)
    assert "같습니다." in result["answer"]
    assert result["comparisons"][0]["status"] == "tie"
    assert result["comparisons"][0]["difference"] == "0"


def test_missing_company_data_never_gets_numeric_conclusion():
    result = ask("삼성전자와 SK하이닉스 2025년 연결 영업이익률 비교",
                 statuses={A.corp_code: "pass", B.corp_code: "fail"})
    assert result["comparisons"][0]["status"] == "unavailable"
    assert "두 기업의 검증된 수치가 모두 없어 비교할 수 없습니다." in result["answer"]
    assert "SK하이닉스가 삼성전자보다" not in result["answer"]


def test_missing_metric_never_gets_numeric_conclusion():
    amounts = {(A.corp_code, "revenue"): 100, (B.corp_code, "revenue"): 500,
               (A.corp_code, "operating_profit"): 20}
    result = ask("삼성전자와 SK하이닉스 2025년 연결 영업이익률 비교", amounts=amounts)
    assert result["comparisons"][0]["status"] == "unavailable"


def test_one_company_has_no_comparison_conclusion():
    result = ask("삼성전자 2025년 연결 영업이익률 비교")
    assert result["comparisons"] == []
    assert "비교 결론:" not in result["answer"]


def test_two_companies_without_comparison_intent_still_reports_values_only():
    result = ask("삼성전자와 SK하이닉스 2025년 연결 영업이익은 각각 얼마야?")
    assert result["comparisons"] == []
    assert "비교 결론:" not in result["answer"]


def test_local_llm_uses_same_deterministic_comparison_and_source():
    """실제 Ollama 호출 없이 로컬 LLM→검증 계획→팩트 비교 경로까지 테스트."""
    import json
    from dart_agent.agent.local_llm_financial import answer_with_local_llm

    class Response:
        def __init__(self, payload):
            self.payload = payload
            self.status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return self.payload

    def get(url, **kwargs):
        assert url.endswith('/api/tags')
        return Response({'models': [{'name': 'qwen3:4b-instruct'}]})

    def post(url, **kwargs):
        assert url.endswith('/api/chat')
        assert kwargs['json']['stream'] is False
        plan = {'intent': 'financial_lookup', 'companies': ['삼성전자', 'SK하이닉스'],
                'year': 2025, 'financial_basis': 'CFS', 'metrics': ['operating_margin']}
        return Response({'done': True, 'done_reason': 'stop',
                         'message': {'content': json.dumps(plan)}})

    result = answer_with_local_llm(
        Repository(), '2025년 삼성전자와 SK하이닉스 중 연결 영업이익률이 높은 기업은?',
        transport_get=get, transport_post=post)
    assert result['interpreter'] == 'ollama_validated'
    assert 'SK하이닉스가 삼성전자보다 35.52%p 높습니다.' in result['answer']
    assert '출처 (OpenDART 사업보고서)' in result['answer']
    assert result['comparisons'][0]['higher_corp_code'] == B.corp_code
