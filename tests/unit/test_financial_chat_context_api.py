"""채팅 API 세션 유지 및 명시적 조건 우선 검증 (모의 DB)."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from dart_agent.agent.financial_query import Company

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from apps.api import financial_app as api


class FakeConnection:
    read_only = False
    def __enter__(self): return self
    def __exit__(self, *_): return False


def test_context_integration_and_new_session(monkeypatch):
    api._SESSIONS.clear()
    monkeypatch.setenv("DART_DATABASE_URL", "postgresql://fake/fake")
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(
        connect=lambda *a, **kw: FakeConnection(),
        Error=type("FakePsycopgError", (Exception,), {}),
    ))
    monkeypatch.setattr(api.PassOnlyFinancialRepository, "list_companies", lambda self, as_of: [
        Company("00126380", "삼성전자", "005930"),
        Company("00164779", "SK하이닉스", "000660"),
    ], raising=False)
    seen = []
    def answer(_repo, question, **_kw):
        seen.append(question)
        return {"answer": "조회됨", "companies": [{"corp_code": "00126380"}],
                "year": 2025, "financial_basis": "CFS", "facts": []}
    monkeypatch.setattr(api, "answer_question", answer)
    client = TestClient(api.app)
    first = client.post("/api/v1/financial-chat", json={
        "question": "삼성전자 2025년 연결 매출액", "mode": "rules"})
    assert first.status_code == 200
    session = first.json()["session_id"]
    assert session and first.json()["context_applied"] is False
    second = client.post("/api/v1/financial-chat", json={
        "question": "그럼 영업이익은?", "mode": "rules", "session_id": session})
    assert second.status_code == 200
    assert second.json()["context_applied"] is True
    assert seen[-1] == "그럼 영업이익은? 005930 2025년 연결"
    fresh = client.post("/api/v1/financial-chat", json={
        "question": "그럼 영업이익은?", "mode": "rules"})
    assert fresh.status_code == 200
    assert fresh.json()["context_applied"] is False


def test_session_expiration(monkeypatch):
    import time
    ctx = api.ConversationContext(("00126380",), 2025, "CFS")
    api._SESSIONS.clear()
    sid = api._save_context(None, ctx)
    assert api._read_context(sid) == ctx
    api._SESSIONS[sid] = (time.monotonic() - api._SESSION_TTL_SECONDS - 1, ctx)
    assert api._read_context(sid) is None
