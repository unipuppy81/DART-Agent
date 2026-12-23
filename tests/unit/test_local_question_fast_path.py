"""DB/실제 Ollama 없이 빠른 경로 검증."""
from datetime import date
from decimal import Decimal

import pytest

from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.agent.local_llm_financial import answer_with_local_llm


class FakeRepo:
    def list_companies(self, as_of):
        assert as_of == date(2026, 12, 21)
        return [Company('00126380', '삼성전자', '005930')]

    def financials(self, request):
        if 'revenue' not in request.db_metrics:
            return []
        return [{'corp_code': '00126380', 'metric_code': 'revenue',
                 'amount': Decimal('333605938000000'), 'currency': 'KRW',
                 'fs_div': 'CFS', 'quality_status': 'pass',
                 'rcept_no': '20260310002820',
                 'row_sha256': 'a' * 64, 'source_sha256': 'b' * 64}]

    def quality_statuses(self, request):
        return {'00126380': 'pass'}


def test_explicit_metric_uses_rules_without_ollama(monkeypatch):
    import requests
    monkeypatch.setattr(requests, 'get', lambda *a, **k: pytest.fail('Ollama 불필요'))
    monkeypatch.setattr(requests, 'post', lambda *a, **k: pytest.fail('Ollama 불필요'))
    result = answer_with_local_llm(FakeRepo(), '삼성전자 2025년 연결 매출액')
    assert result['interpreter'] == 'deterministic_fast_path'
    assert '333,605,938,000,000원' in result['answer']


def test_ambiguous_metric_is_not_guessed():
    with pytest.raises(QueryError, match='모호'):
        answer_with_local_llm(FakeRepo(), '삼성전자 2025년 실적')


def test_unsupported_question_is_rejected():
    with pytest.raises(QueryError, match='지원 범위'):
        answer_with_local_llm(FakeRepo(), '삼성전자 2025년 매출액 전망')
