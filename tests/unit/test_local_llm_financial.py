"""로컬 Ollama 연동의 보안·품질 게이트 테스트."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest

from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.agent.llm_financial import LLMServiceError
from dart_agent.agent.local_llm_financial import (
    OLLAMA_MODEL_DEFAULT, answer_with_local_llm, check_local_model, request_local_structured_plan,
)


ROSTER = [Company("00126380", "삼성전자", "005930")]


def plan(*, company="삼성전자", year=2025, basis="CFS", metrics=None):
    return {"intent": "financial_lookup", "companies": [company], "year": year,
            "financial_basis": basis, "metrics": metrics or ["operating_profit"]}


class FakeResponse:
    status_code = 200

    def __init__(self, body, *, status_code=200):
        self.body = body
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("서버 오류: 내부 상세정보")

    def json(self):
        return self.body


def tags(url, **kwargs):
    assert url == "http://127.0.0.1:11434/api/tags"
    assert kwargs["timeout"] == (3, 10)
    return FakeResponse({"models": [{"name": OLLAMA_MODEL_DEFAULT}]})


def reply(result=None, *, done=True, done_reason="stop"):
    return FakeResponse({"done": done, "done_reason": done_reason,
                         "message": {"role": "assistant", "content": json.dumps(result or plan())}})


class FakeRepo:
    def __init__(self, status="pass"):
        self.status = status
        self.read_calls = 0

    def list_companies(self, as_of):
        assert as_of == date(2026, 12, 21)
        return ROSTER

    def financials(self, request):
        self.read_calls += 1
        if self.status != "pass":
            return []
        return [{"corp_code": "00126380", "metric_code": "operating_profit",
                 "amount": Decimal("43601051000000"), "currency": "KRW", "fs_div": request.financial_basis,
                 "quality_status": "pass", "rcept_no": "20260310002820",
                 "source_sha256": "a" * 64, "row_sha256": "b" * 64}]

    def quality_statuses(self, request):
        return {"00126380": self.status}


def test_local_endpoint_schema_and_no_secret_in_payload(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    captured = {}

    def post(url, **kwargs):
        captured.update({"url": url, **kwargs})
        return reply()

    result = request_local_structured_plan("삼성전자 2025년 연결 영업이익", 2025,
                                           transport_get=tags, transport_post=post)
    assert result["metrics"] == ["operating_profit"]
    assert captured["url"] == "http://127.0.0.1:11434/api/chat"
    payload = captured["json"]
    assert payload["model"] == OLLAMA_MODEL_DEFAULT
    assert payload["format"]["additionalProperties"] is False
    assert payload["stream"] is False
    assert payload["think"] is False
    assert payload["options"]["temperature"] == 0
    assert "Authorization" not in captured.get("headers", {})
    assert "OPENAI_API_KEY" not in json.dumps(payload)


def test_valid_local_sql_response_and_provenance():
    repo = FakeRepo()
    result = answer_with_local_llm(repo, "삼성전자 2025년 연결 영업에서 벌어들인 이익은?",
                                   transport_get=tags, transport_post=lambda *a, **kw: reply())
    assert "43,601,051,000,000원" in result["answer"]
    assert "https://dart.fss.or.kr" in result["answer"]
    assert result["interpreter"] == "ollama_validated"
    assert result["llm_model"] == OLLAMA_MODEL_DEFAULT
    assert repo.read_calls == 1


@pytest.mark.parametrize("status,notice", [
    ("fail", "품질검증 실패로 조회 제외"),
    ("warning", "미승인 경고로 조회 제외"),
    ("no_data", "원본 자료 없음"),
])
def test_unapproved_data_is_never_shown(status, notice):
    repo = FakeRepo(status=status)
    result = answer_with_local_llm(repo, "삼성전자 2025년 연결 영업이익",
                                   transport_get=tags, transport_post=lambda *a, **kw: reply())
    assert notice in result["answer"]
    assert "43,601,051,000,000" not in result["answer"]


@pytest.mark.parametrize("url", [
    "https://api.openai.com/v1", "http://example.com:11434", "http://127.0.0.2:11434",
    "http://localhost:11434/api", "http://user:pass@localhost:11434", "file:///etc/passwd",
])
def test_remote_or_nonlocal_endpoints_rejected_before_network(url):
    with pytest.raises(LLMServiceError, match="로컬 Ollama 주소"):
        check_local_model(base_url=url, transport_get=lambda *a, **kw: pytest.fail("요청 불가"))


def test_missing_local_model_has_specific_install_command():
    with pytest.raises(LLMServiceError, match="ollama pull qwen3:4b-instruct"):
        check_local_model(transport_get=lambda *a, **kw: FakeResponse({"models": []}))


def test_server_not_running_has_actionable_error():
    def broken(*args, **kwargs):
        raise ConnectionError("기밀 접속 상세")

    with pytest.raises(LLMServiceError, match="서버에 연결할 수 없습니다") as exc:
        check_local_model(transport_get=broken)
    assert "기밀" not in str(exc.value)


def test_incomplete_response_fails():
    with pytest.raises(LLMServiceError, match="완료되지"):
        request_local_structured_plan("삼성전자 2025년 연결 영업이익", 2025,
                                      transport_get=tags, transport_post=lambda *a, **kw: reply(done=False))


def test_invalid_json_fails():
    with pytest.raises(LLMServiceError, match="JSON"):
        request_local_structured_plan("삼성전자 2025년 연결 영업이익", 2025,
                                      transport_get=tags, transport_post=lambda *a, **kw: FakeResponse({
                                          "done": True, "message": {"content": "no json"}}))


def test_bad_llm_plan_never_queries_db():
    repo = FakeRepo()
    with pytest.raises(QueryError):
        answer_with_local_llm(repo, "삼성전자 2025년 연결 영업이익",
                              transport_get=tags, transport_post=lambda *a, **kw: reply({"metrics": ["none"]}))
    assert repo.read_calls == 0


def test_model_sees_masked_company_and_cannot_change_it():
    seen = []

    def post(url, **kwargs):
        seen.append(kwargs["json"]["messages"][1]["content"])
        return reply(plan(company="다른회사", metrics=["operating_profit"]))

    result = answer_with_local_llm(FakeRepo(), "삼성전자 2025년 본업으로 남긴 이익은?",
                                   transport_get=tags, transport_post=post)
    assert "삼성전자" not in seen[0]
    assert [c["corp_name"] for c in result["companies"]] == ["삼성전자"]


def test_unsupported_request_never_calls_model():
    repo = FakeRepo()
    with pytest.raises(QueryError):
        answer_with_local_llm(repo, "삼성전자 내년 주가 예측",
                              transport_get=tags, transport_post=lambda *a, **kw: pytest.fail("호출 불가"))
    assert repo.read_calls == 0


def test_error_does_not_expose_response_body():
    with pytest.raises(LLMServiceError) as exc:
        request_local_structured_plan("삼성전자 2025년 연결 영업이익", 2025,
                                      transport_get=tags,
                                      transport_post=lambda *a, **kw: FakeResponse({}, status_code=500))
    assert "내부 상세정보" not in str(exc.value)


def test_missing_openai_key_does_not_block_local(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert check_local_model(transport_get=tags)[1] == OLLAMA_MODEL_DEFAULT


def test_cloud_model_blocked_even_if_listed_locally():
    with pytest.raises(LLMServiceError, match="로컬 Ollama 모델"):
        check_local_model(model="qwen3:4b-cloud", transport_get=lambda *a, **kw: pytest.fail("호출 불가"))


@pytest.mark.parametrize("suggested", ["unknown", "OFS"])
def test_local_model_basis_mismatch_cannot_change_explicit_cfs(suggested):
    repo = FakeRepo()
    result = answer_with_local_llm(
        repo, "삼성전자 2025년 연결 영업이익 알려줘",
        transport_get=tags,
        transport_post=lambda *a, **kw: reply(plan(basis=suggested)),
    )
    assert "연결(CFS)" in result["answer"]
    assert "43,601,051,000,000원" in result["answer"]
    assert repo.read_calls == 1


# DB/실제 Ollama 없이 빠른 경로 검증

class FastPathRepo:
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
    result = answer_with_local_llm(FastPathRepo(), '삼성전자 2025년 연결 매출액')
    assert result['interpreter'] == 'deterministic_fast_path'
    assert '333,605,938,000,000원' in result['answer']


def test_ambiguous_metric_is_not_guessed():
    with pytest.raises(QueryError, match='모호'):
        answer_with_local_llm(FastPathRepo(), '삼성전자 2025년 실적')


def test_unsupported_question_is_rejected():
    with pytest.raises(QueryError, match='지원 범위'):
        answer_with_local_llm(FastPathRepo(), '삼성전자 2025년 매출액 전망')
