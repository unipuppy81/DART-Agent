"""네트워크·실제 DB 없이 검증하는 채팅 웹 API 회귀 테스트."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
web = importlib.import_module("apps.api.financial_app")
client = TestClient(web.app)


def test_page_has_chat_and_safe_text_rendering():
    response = client.get("/")
    assert response.status_code == 200
    assert "DART 재무 채팅" in response.text
    assert "textContent" in response.text
    assert 'value="local"' in response.text
    assert 'value="rules"' in response.text
    assert "http://127.0.0.1:11434" not in response.text


def test_reject_untrusted_modes_and_long_question():
    assert client.post("/api/v1/financial-ask", json={"question": "삼성전자 2025년 매출액", "mode": "openai"}).status_code == 422
    assert client.post("/api/v1/financial-ask", json={"question": "가" * 301}).status_code == 422


def test_missing_database_config(monkeypatch):
    monkeypatch.delenv("DART_DATABASE_URL", raising=False)
    monkeypatch.setattr(web, "load_dotenv", lambda **kwargs: None)
    res = client.post("/api/v1/financial-ask", json={"question":"삼성전자 2025년 매출액"})
    assert res.status_code == 503
    assert "DART_DATABASE_URL" in res.json()["detail"]


def test_pass_only_filter(monkeypatch):
    from dart_agent.agent.postgres_financial import PostgresFinancialRepository
    def fake_rows(self, req):
        return [{"quality_status": "pass", "value": 1}, {"quality_status": "warning", "value": 2},
                {"quality_status": "fail", "value": 3}, {"quality_status": "no_data", "value": 4}]
    monkeypatch.setattr(PostgresFinancialRepository, "financials", fake_rows)
    repo = web.PassOnlyFinancialRepository(object())
    assert repo.financials(object()) == [{"quality_status": "pass", "value": 1}]


def test_api_uses_read_only_connection_and_filtered_repository(monkeypatch):
    class FakeConnection:
        read_only = False
        def __enter__(self): return self
        def __exit__(self, *args): return False
    connection = FakeConnection()
    def connect(url, connect_timeout):
        assert url == "postgresql://fake"
        assert connect_timeout == 8
        return connection
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=connect, Error=Exception))
    monkeypatch.setenv("DART_DATABASE_URL", "postgresql://fake")
    monkeypatch.setattr(web, "load_dotenv", lambda **kwargs: None)
    def answer(repository, question, *, as_of, default_year):
        assert isinstance(repository, web.PassOnlyFinancialRepository)
        assert repository.connection is connection
        assert connection.read_only is True
        assert question == "삼성전자 2025년 매출액"
        assert as_of == "20261221"
        assert default_year == 2025
        return {"answer": "확인 완료"}
    monkeypatch.setattr(web, "answer_with_local_llm", answer)
    res = client.post("/api/v1/financial-ask", json={"question":"삼성전자 2025년 매출액"})
    assert res.status_code == 200
    assert res.json()["answer"] == "확인 완료"


def test_api_rules_mode(monkeypatch):
    class FakeConnection:
        def __enter__(self): return self
        def __exit__(self, *args): return False
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=lambda *a, **kw: FakeConnection(), Error=Exception))
    monkeypatch.setenv("DART_DATABASE_URL", "postgresql://fake")
    monkeypatch.setattr(web, "load_dotenv", lambda **kwargs: None)
    monkeypatch.setattr(web, "answer_question", lambda repo, q, **kw: {"answer": "규칙 기반 응답"})
    res=client.post("/api/v1/financial-ask", json={"question":"삼성전자 2025년 매출액", "mode": "rules"})
    assert res.status_code == 200
    assert res.json()["answer"] == "규칙 기반 응답"
