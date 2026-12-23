"""로컬 전용 DART 재무 채팅: Ollama 해석 → 검증 SQL → OpenDART 근거."""

from __future__ import annotations

import os
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from dart_agent.agent.financial_query import QueryError, answer_question
from dart_agent.agent.conversation_context import (ConversationContext, context_from_result, expand_followup)
from dart_agent.agent.llm_financial import LLMServiceError
from dart_agent.agent.local_llm_financial import answer_with_local_llm
from dart_agent.agent.postgres_financial import PostgresFinancialRepository
from dart_agent.agent.analysis_orchestrator import run_analysis_agent


app = FastAPI(title="DART 재무 채팅", version="0.3.0", docs_url=None, redoc_url=None)

# 로컬 단일 프로세스의 임시 대화 메모리: 서버 재시작 시 초기화된다.
_SESSION_LOCK = threading.Lock()
_SESSIONS: dict[str, tuple[float, ConversationContext]] = {}
_SESSION_TTL_SECONDS = 2 * 60 * 60
_SESSION_LIMIT = 128


def _read_context(session_id: str | None) -> ConversationContext | None:
    if not session_id:
        return None
    with _SESSION_LOCK:
        record = _SESSIONS.get(session_id)
        if not record:
            return None
        if time.monotonic() - record[0] > _SESSION_TTL_SECONDS:
            _SESSIONS.pop(session_id, None)
            return None
        return record[1]


def _save_context(session_id: str | None, context: ConversationContext | None) -> str | None:
    if context is None:
        return session_id
    with _SESSION_LOCK:
        now = time.monotonic()
        for key, (stamp, _) in list(_SESSIONS.items()):
            if now - stamp > _SESSION_TTL_SECONDS:
                _SESSIONS.pop(key, None)
        if session_id not in _SESSIONS:
            session_id = secrets.token_urlsafe(24)
        _SESSIONS[session_id] = (now, context)
        if len(_SESSIONS) > _SESSION_LIMIT:
            oldest = min(_SESSIONS, key=lambda key: _SESSIONS[key][0])
            _SESSIONS.pop(oldest, None)
    return session_id
PAGE = Path(__file__).resolve().parents[1] / "web" / "index.html"


class PassOnlyFinancialRepository(PostgresFinancialRepository):
    """DB가 반환한 행 중 pass 결과만 채팅 답변으로 전달.

    주의: 이 필터는 기존 승인 View와 함께 작동한다. 공개 채팅에 warning
    승인 자료까지 포함하지 않기 위한 추가 방어다.
    """

    def financials(self, request):
        return [row for row in super().financials(request)
                if row.get("quality_status") == "pass"]


class AskBody(BaseModel):
    question: str = Field(min_length=3, max_length=300)
    as_of: str = Field(default="20261221", pattern=r"^[0-9]{8}$")
    default_year: int = Field(default=2025, ge=2015, le=2100)
    mode: Literal["local", "rules", "analysis"] = "local"


class ChatBody(AskBody):
    session_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


@app.post("/api/v1/financial-ask")
def financial_ask(body: AskBody) -> dict:
    """읽기 전용 연결을 만들고 승인된 재무 질의만 실행."""
    load_dotenv(dotenv_path=Path.cwd() / ".env")
    url = os.getenv("DART_DATABASE_URL", "").strip()
    if not url:
        raise HTTPException(status_code=503, detail="DB 연결 설정이 없습니다. DART_DATABASE_URL을 설정하세요.")
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=8) as connection:
            connection.read_only = True
            repository = PassOnlyFinancialRepository(connection)
            if body.mode == "analysis":
                return run_analysis_agent(repository, body.question, as_of=body.as_of,
                                          default_year=body.default_year, use_llm=True)
            if body.mode == "local":
                return answer_with_local_llm(repository, body.question,
                                             as_of=body.as_of, default_year=body.default_year)
            return answer_question(repository, body.question,
                                   as_of=body.as_of, default_year=body.default_year)
    except QueryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMServiceError as exc:
        raise HTTPException(status_code=503, detail="Ollama 연결에 실패했습니다. 모델과 서버 상태를 확인하세요.") from exc
    except (psycopg.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail="DB 조회에 실패했습니다. 서버 로그를 확인하세요.") from exc


@app.post("/api/v1/financial-chat")
def financial_chat(body: ChatBody) -> dict:
    """서버가 확정한 이전 질의의 맥락만 상속하며, DB 조회는 매번 재검증한다."""
    load_dotenv(dotenv_path=Path.cwd() / ".env")
    url = os.getenv("DART_DATABASE_URL", "").strip()
    if not url:
        raise HTTPException(status_code=503, detail="DB 연결 설정이 없습니다. DART_DATABASE_URL을 설정하세요.")
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=8) as connection:
            connection.read_only = True
            repository = PassOnlyFinancialRepository(connection)
            prior = _read_context(body.session_id)
            # 조회기업은 DB에 존재하는 공식 목록과 대조한다.
            roster = repository.list_companies(datetime.strptime(body.as_of, "%Y%m%d").date())
            expanded = expand_followup(body.question, prior, roster)
            if len(expanded) > 300:
                raise QueryError("문맥을 포함한 질문이 300자를 초과했습니다. 질문을 짧게 작성하세요.")
            if body.mode == "analysis":
                result = run_analysis_agent(repository, expanded, as_of=body.as_of,
                                            default_year=body.default_year, use_llm=True)
                # 분석 결과에는 확정된 기업·연도·재무기준이 있으나 기본 문맥 객체와
                # 다른 구조이므로 기존 문맥을 변경하지 않는다.
                return {**result, "session_id": body.session_id,
                        "resolved_question": expanded, "context_applied": expanded != body.question.strip()}
            if body.mode == "local":
                result = answer_with_local_llm(repository, expanded,
                    as_of=body.as_of, default_year=body.default_year)
            else:
                result = answer_question(repository, expanded,
                    as_of=body.as_of, default_year=body.default_year)
            new_context = context_from_result(result)
            session_id = _save_context(body.session_id, new_context)
            return {**result, "session_id": session_id, "resolved_question": expanded,
                    "context_applied": expanded != body.question.strip()}
    except QueryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="기준일이 올바르지 않습니다.") from exc
    except LLMServiceError as exc:
        raise HTTPException(status_code=503, detail="Ollama 연결에 실패했습니다. 모델과 서버 상태를 확인하세요.") from exc
    except (psycopg.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail="DB 조회에 실패했습니다. 서버 로그를 확인하세요.") from exc


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


# DART_COMPANY_CATALOG_EXTENSION
from dart_agent.agent.company_catalog_web import mount_catalog
mount_catalog(app)

# 공시 본문 근거 검색 (재무 수치와 별도의 색인)
from dart_agent.disclosures.filing_web import mount_filing_search
mount_filing_search(app)

# PASS 재무지표 + 동일 사업보고서 근거 결합 분석
from dart_agent.agent.integrated_analysis_web import mount_integrated_analysis
mount_integrated_analysis(app)
