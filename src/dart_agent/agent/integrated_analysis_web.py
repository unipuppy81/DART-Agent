"""기존 FastAPI와 분리된 종합 분석 엔드포인트. 원본 재무·공시 자료 수정 없음."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from dart_agent.agent.financial_query import QueryError
from dart_agent.agent.integrated_analysis import run_integrated_analysis
from dart_agent.agent.postgres_financial import PostgresFinancialRepository
from dart_agent.disclosures.filing_rag import FilingRagError


class IntegratedAnalysisBody(BaseModel):
    question: str = Field(min_length=3, max_length=300)
    as_of: str = Field(default="20261221", pattern=r"^[0-9]{8}$")
    default_year: int = Field(default=2025, ge=2015, le=2100)
    mode: Literal["integrated"] = "integrated"
    narrative_mode: Literal["extractive", "local"] = "extractive"
    session_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


def mount_integrated_analysis(app: FastAPI, *, data_dir: Path = Path("data")) -> None:
    if any(getattr(route, "path", "") == "/api/v1/integrated-analysis" for route in app.routes):
        return

    @app.post("/api/v1/integrated-analysis")
    def integrated_analysis(body: IntegratedAnalysisBody) -> dict:
        load_dotenv(dotenv_path=Path.cwd() / ".env")
        url = os.getenv("DART_DATABASE_URL", "").strip()
        if not url:
            raise HTTPException(status_code=503, detail="DART_DATABASE_URL 미설정")
        try:
            import psycopg

            class PassRepository(PostgresFinancialRepository):
                def financials(self, request):
                    return [r for r in super().financials(request)
                            if r.get("quality_status") == "pass"]

            with psycopg.connect(url, connect_timeout=8) as connection:
                connection.read_only = True
                result = run_integrated_analysis(
                    PassRepository(connection), body.question,
                    as_of=body.as_of, default_year=body.default_year,
                    data_dir=data_dir, use_llm=False, narrative_mode=body.narrative_mode,
                )
                return {**result, "session_id": body.session_id}
        except (QueryError, FilingRagError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except (psycopg.Error, OSError):
            raise HTTPException(status_code=503, detail="종합 분석 조회 실패. 서버 로그를 확인하세요.") from None
