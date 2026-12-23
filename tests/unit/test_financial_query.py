"""재무 질의 한국어 정형 재무 질의 단위 테스트."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from dart_agent.agent.financial_query import (
    Company, QueryError, answer_question, parse_question,
)
from dart_agent.agent.postgres_financial import PostgresFinancialRepository


COMPANIES = [
    Company("00126380", "삼성전자", "005930"),
    Company("00164779", "SK하이닉스", "000660"),
    Company("00999999", "삼성", "999999"),
]
RECEIPT = "20260310002820"
HASH = "a" * 64


class FakeRepository:
    """허용 View에서 반환된 결과를 흉내 내는 저장소."""

    def __init__(self, *, statuses=None, facts=None):
        self.statuses = statuses or {"00126380": "pass", "00164779": "pass"}
        self.facts = facts or {
            ("00126380", "revenue"): 333605938000000,
            ("00126380", "operating_profit"): 43601051000000,
            ("00164779", "revenue"): 97146675000000,
            ("00164779", "operating_profit"): 47206319000000,
        }

    def list_companies(self, as_of):
        assert as_of == date(2026, 12, 21)
        return COMPANIES

    def financials(self, request):
        results = []
        for c in request.companies:
            if self.statuses.get(c.corp_code) != "pass":
                continue
            for metric in request.db_metrics:
                if (c.corp_code, metric) not in self.facts:
                    continue
                results.append({"corp_code": c.corp_code, "metric_code": metric,
                                "amount": Decimal(self.facts[c.corp_code, metric]),
                                "currency": "KRW", "fs_div": request.financial_basis,
                                "quality_status": "pass", "rcept_no": RECEIPT,
                                "source_sha256": HASH, "row_sha256": "b" * 64})
        return results

    def quality_statuses(self, request):
        return {c.corp_code: self.statuses[c.corp_code] for c in request.companies
                if c.corp_code in self.statuses}


def test_financial_question_with_source():
    answer = answer_question(FakeRepository(), "삼성전자 2025년 연결 매출액과 영업이익")
    assert "333,605,938,000,000원" in answer["answer"]
    assert "43,601,051,000,000원" in answer["answer"]
    assert answer["financial_basis"] == "CFS"
    assert len(answer["facts"]) == 2
    assert all(f["sources"][0].endswith(RECEIPT) for f in answer["facts"])
    assert all(f["row_sha256"] == "b" * 64 for f in answer["facts"])


def test_two_company_comparison():
    answer = answer_question(FakeRepository(), "삼성전자와 SK하이닉스 2025년 연결 매출액 비교")
    assert len(answer["companies"]) == 2
    assert "97,146,675,000,000원" in answer["answer"]
    assert "333,605,938,000,000원" in answer["answer"]


def test_operating_margin_decimal_and_formula():
    answer = answer_question(FakeRepository(), "삼성전자 2025년 연결 영업이익률")
    fact = answer["facts"][0]
    ratio = (Decimal(43601051000000) / Decimal(333605938000000) * 100).quantize(Decimal("0.01"))
    assert fact["value"] == str(ratio)
    assert fact["source_metrics"] == ["operating_profit", "revenue"]
    assert "영업이익" in fact["formula"]
    assert len(answer["facts"]) == 1


def test_no_data_explicit_and_not_fallback_to_ofs():
    answer = answer_question(FakeRepository(statuses={"00126380": "no_data"}),
                             "삼성전자 2025년 연결 매출액")
    assert not answer["facts"][0]["available"]
    assert "원본 자료 없음" in answer["answer"]
    assert answer["financial_basis"] == "CFS"


def test_failed_and_unapproved_warning_are_excluded():
    for status in ("fail", "warning"):
        answer = answer_question(FakeRepository(statuses={"00126380": status}),
                                 "삼성전자 2025년 연결 매출액")
        assert not answer["facts"][0]["available"]
        assert not answer["facts"][0].get("sources")


def test_unavailable_division_by_zero():
    answer = answer_question(FakeRepository(facts={
        ("00126380", "revenue"): 0,
        ("00126380", "operating_profit"): 42,
    }), "삼성전자 2025년 연결 영업이익률")
    assert not answer["facts"][0]["available"]
    assert "분모 0" in answer["facts"][0]["reason"]


def test_default_basis_and_year_are_disclosed():
    answer = answer_question(FakeRepository(), "삼성전자 매출액")
    assert any("연결(CFS)" in s for s in answer["notices"])
    assert any("2025년" in s for s in answer["notices"])


def test_stock_code_and_ofs():
    request = parse_question("005930 2025년 별도 매출액", COMPANIES, as_of="20261221")
    assert [c.stock_code for c in request.companies] == ["005930"]
    assert request.financial_basis == "OFS"


@pytest.mark.parametrize("question", [
    "삼성전자 2025년 연결 별도 매출액",
    "삼성전자 2024년 2025년 연결 매출액 비교",
    "삼성전자 주가 예측",
    "2025년 연결 매출액",
])
def test_unsupported_query_rejected(question):
    with pytest.raises(QueryError):
        parse_question(question, COMPANIES, as_of="20261221")


def test_longest_company_name_wins():
    request = parse_question("삼성전자 2025년 연결 매출액", COMPANIES, as_of="20261221")
    assert len(request.companies) == 1
    assert request.companies[0].corp_name == "삼성전자"


def test_duplicate_company_name_requires_ticker():
    companies = [Company("00000001", "테스트", "111111"), Company("00000002", "테스트", "222222")]
    with pytest.raises(QueryError, match="동명"):
        parse_question("테스트 2025년 연결 매출액", companies, as_of="20261221")
    parsed = parse_question("111111 테스트 2025년 연결 매출액", companies, as_of="20261221")
    assert len(parsed.companies) == 1
    assert parsed.companies[0].stock_code == "111111"


def test_parameterized_sql_and_safe_view():
    class CapturingRepo(PostgresFinancialRepository):
        def __init__(self):
            self.calls = []
        def _rows(self, query, params):
            self.calls.append((query, params))
            return []
    repo = CapturingRepo()
    request = parse_question("삼성전자 2025년 연결 매출액", COMPANIES, as_of="20261221")
    repo.financials(request)
    query, params = repo.calls[0]
    assert "FROM dart.financial_queryable_metrics" in query
    assert "ANY(%s::text[])" in query
    assert "00126380" not in query
    assert params[3] == ["00126380"]


def test_derived_rejects_mismatched_source():
    class DifferentSource(FakeRepository):
        def financials(self, request):
            rows = super().financials(request)
            rows[0]["rcept_no"] = "20260310002821"
            return rows
    answer = answer_question(DifferentSource(), "삼성전자 2025년 연결 영업이익률")
    assert not answer["facts"][0]["available"]
    assert "서로 다른 출처" in answer["answer"]
