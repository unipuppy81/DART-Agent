"""별도 원문 검색 API. 기존 재무분석 PASS 조회·대화 세션에는 접근하지 않는다."""
from __future__ import annotations

from pathlib import Path
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from dart_agent.disclosures.filing_rag import FilingRagError, search_index
from dart_agent.disclosures.vector_search import combined_retriever


class FilingSearchBody(BaseModel):
    question: str = Field(min_length=3, max_length=300)
    year: int = Field(default=2025, ge=2015, le=2100)


def mount_filing_search(app: FastAPI, *, data_dir: Path = Path("data")) -> None:
    if any(getattr(route, "path", "") == "/api/v1/filing-search" for route in app.routes):
        return
    retriever = combined_retriever(data_dir)

    @app.post("/api/v1/filing-search")
    def filing_search(body: FilingSearchBody) -> dict:
        try:
            return search_index(data_dir, body.question, year=body.year, top_k=4,
                                retriever=retriever)
        except FilingRagError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except OSError:
            raise HTTPException(status_code=503, detail="원문 검색 인덱스를 읽을 수 없습니다.") from None
