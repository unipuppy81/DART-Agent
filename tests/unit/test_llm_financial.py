"""재무 질의 LLM 해석기의 허용 목록·격리·API 연동 테스트."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.agent.llm_financial import (
    LLMServiceError, answer_with_llm, request_structured_plan, validate_plan,
)

ROSTER = [
    Company("00126380", "삼성전자", "005930"),
    Company("00164779", "SK하이닉스", "000660"),
]


def plan(*, companies=None, year=2025, basis="CFS", metrics=None, intent="financial_lookup"):
    return {"intent": intent, "companies": companies or ["삼성전자"],
            "year": year, "financial_basis": basis, "metrics": metrics or ["operating_profit"]}


class FakeRepo:
    def __init__(self, status="pass"):
        self.status = status
        self.read_calls = []

    def list_companies(self, as_of):
        assert as_of == date(2026, 12, 21)
        return ROSTER

    def financials(self, request):
        self.read_calls.append(request)
        if self.status != "pass":
            return []
        return [{"corp_code": "00126380", "metric_code": "operating_profit",
                 "amount": Decimal("43601051000000"), "currency": "KRW", "fs_div": request.financial_basis,
                 "quality_status": "pass", "rcept_no": "20260310002820",
                 "source_sha256": "a" * 64, "row_sha256": "b" * 64}]

    def quality_statuses(self, request):
        return {"00126380": self.status}


class StubResponse:
    def __init__(self, payload, status="completed"):
        self.payload, self.status = payload, status

    def raise_for_status(self):
        pass

    def json(self):
        import json
        return {"status": self.status, "output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps(self.payload)}]}]}


def test_api_payload_is_structured_and_nonpersistent():
    captured = {}

    def transport(url, **kwargs):
        captured.update({"url": url, **kwargs})
        return StubResponse(plan())

    output = request_structured_plan("삼성전자 2025년 연결 영업이익", 2025,
                                     api_key="fake_test_key", transport=transport)
    assert output["metrics"] == ["operating_profit"]
    assert captured["json"]["store"] is False
    assert captured["json"]["text"]["format"]["strict"] is True
    assert captured["json"]["instructions"]
    assert captured["url"] == "https://api.openai.com/v1/responses"


def test_llm_metric_synonym_and_grounded_answer():
    repo = FakeRepo()
    response = answer_with_llm(
        repo, "삼성전자 2025년 연결 영업에서 벌어들인 이익은?",
        api_key="fake", transport=lambda *args, **kwargs: StubResponse(plan()),
    )
    assert response["interpreter"] == "llm_validated"
    assert "43,601,051,000,000원" in response["answer"]
    assert "https://dart.fss.or.kr" in response["answer"]
    assert len(repo.read_calls) == 1


def test_fail_status_does_not_leak_numbers():
    repo = FakeRepo(status="fail")
    result = answer_with_llm(
        repo, "삼성전자 2025년 연결 영업이익",
        api_key="fake", transport=lambda *args, **kwargs: StubResponse(plan()))
    assert "43,601,051,000,000" not in result["answer"]
    assert "품질검증 실패로 조회 제외" in result["answer"]


def test_unapproved_warning_does_not_leak_numbers():
    repo = FakeRepo(status="warning")
    result = answer_with_llm(
        repo, "삼성전자 2025년 연결 영업이익",
        api_key="fake", transport=lambda *args, **kwargs: StubResponse(plan()))
    assert "43,601,051,000,000" not in result["answer"]
    assert "미승인 경고" in result["answer"]


@pytest.mark.parametrize("question,payload", [
    ("삼성전자 2025년 연결 영업이익", plan(year=2024)),
    ("삼성전자 2025년 연결 영업이익", plan(metrics=["revenue"])),
    ("삼성전자 2025년 연결 영업이익", plan(companies=["SK하이닉스"])),
    ("삼성전자 2025년 연결 영업이익", plan(companies=["없는기업"])),
    ("삼성전자 2025년 연결 영업이익", plan(intent="unsupported")),
    ("삼성전자 2025년 연결 영업이익", plan(metrics=["wrong_metric"])),
    ("삼성전자 2025년 연결 영업이익", plan(metrics=["operating_profit", "operating_profit"])),
    ("삼성전자 2024년 2025년 연결 영업이익", plan()),
    ("삼성전자 2025년 연결 별도 영업이익", plan()),
    ("삼성전자 2025년 주가 예측", plan()),
])
def test_wrong_or_unsupported_plans_are_rejected(question, payload):
    with pytest.raises(QueryError):
        validate_plan(question, payload, ROSTER, as_of="20261221", default_year=2025)


def test_missing_key_fails_before_call(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(LLMServiceError, match="OPENAI_API_KEY"):
        request_structured_plan("삼성전자 2025년 영업이익", 2025)


def test_missing_company_not_in_question():
    with pytest.raises(QueryError, match="질문에 없는 기업"):
        validate_plan("다른기업 2025년 연결 영업이익", plan(), ROSTER,
                      as_of="20261221", default_year=2025)


@pytest.mark.parametrize("question, suggested_basis, expected_basis", [
    ("삼성전자 2025년 연결 영업이익", "unknown", "CFS"),
    ("삼성전자 2025년 연결 영업이익", "OFS", "CFS"),
    ("삼성전자 2025년 별도 영업이익", "unknown", "OFS"),
    ("삼성전자 2025년 별도 영업이익", "CFS", "OFS"),
    ("삼성전자 영업이익", "unknown", "CFS"),
    ("삼성전자 영업이익", "OFS", "CFS"),
])
def test_user_basis_is_authoritative(question, suggested_basis, expected_basis):
    request = validate_plan(question, plan(basis=suggested_basis), ROSTER,
                            as_of="20261221", default_year=2025)
    assert request.financial_basis == expected_basis
    if "연결" not in question and "별도" not in question:
        assert any("연결(CFS)을 기본값" in notice for notice in request.notices)


@pytest.mark.parametrize("invalid_basis", [None, "invalid", 1, [], {}])
def test_invalid_model_basis_is_rejected(invalid_basis):
    with pytest.raises(QueryError, match="기준 형식"):
        validate_plan("삼성전자 2025년 연결 영업이익", plan(basis=invalid_basis),
                      ROSTER, as_of="20261221", default_year=2025)


def test_untrusted_result_rejected_without_sql():
    repo = FakeRepo()
    with pytest.raises(QueryError, match="없는 기업|없는 기업|기업을|누락|변경"):
        answer_with_llm(repo, "삼성전자 2025년 연결 영업이익",
                        api_key="fake", transport=lambda *a, **kw: StubResponse(plan(companies=["SK하이닉스"])))
    assert repo.read_calls == []


def test_http_error_is_sanitized():
    def transport(*args, **kwargs):
        raise RuntimeError("Bearer SECRET_CRITICAL_KEY")
    with pytest.raises(LLMServiceError) as exc:
        request_structured_plan("삼성전자 2025년 연결 영업이익", 2025,
                                api_key="fake", transport=transport)
    assert "SECRET_CRITICAL_KEY" not in str(exc.value)
