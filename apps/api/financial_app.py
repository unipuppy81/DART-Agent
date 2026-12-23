"""재무 질의: 로컬 한국어 재무 조회 웹 프로토타입."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from dart_agent.agent.financial_query import QueryError, answer_question
from dart_agent.agent.llm_financial import LLMServiceError, answer_with_llm
from dart_agent.agent.local_llm_financial import answer_with_local_llm
from dart_agent.agent.postgres_financial import PostgresFinancialRepository


app = FastAPI(title="DART-Agent 재무 질의 재무 질의 MVP", version="0.1.0")


class AskBody(BaseModel):
    """임의 SQL 대신 제한된 한국어 질문만 입력."""

    question: str = Field(min_length=3, max_length=300)
    as_of: str = Field(default="20261221", pattern=r"^[0-9]{8}$")
    default_year: int = Field(default=2025, ge=2015, le=2100)
    mode: Literal["local", "llm", "rules", "openai"] = "local"


@app.post("/api/v1/financial-ask")
def financial_ask(body: AskBody) -> dict:
    """로컬 PostgreSQL 읽기 전용 질의."""

    load_dotenv(dotenv_path=Path.cwd() / ".env")
    url = os.getenv("DART_DATABASE_URL", "").strip()
    if not url:
        raise HTTPException(status_code=503, detail="DART_DATABASE_URL 미설정")
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=8) as connection:
            connection.read_only = True
            repository = PostgresFinancialRepository(connection)
            if body.mode in ("local", "llm"):
                return answer_with_local_llm(repository, body.question,
                                             as_of=body.as_of, default_year=body.default_year)
            if body.mode == "openai":
                return answer_with_llm(repository, body.question,
                                       as_of=body.as_of, default_year=body.default_year)
            return answer_question(repository, body.question,
                                   as_of=body.as_of, default_year=body.default_year)
    except QueryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMServiceError as exc:
        # 환경정보가 포함될 수 있는 예외 원문은 브라우저에 노출하지 않는다.
        raise HTTPException(status_code=503, detail="LLM 연결 실패. Ollama 실행 및 설치 모델을 확인하세요.") from exc
    except (psycopg.Error, OSError) as exc:
        # 인증 정보·SQL 내부 정보가 브라우저에 노출되지 않도록 한다.
        raise HTTPException(status_code=503, detail="DB 조회 실패. 서버 로그를 확인하세요.") from exc


_PAGE = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>DART 재무 질의 MVP</title>
<style>
:root{font-family:system-ui,-apple-system,"Malgun Gothic",sans-serif;color:#1d2939;background:#f7f8fa}
main{max-width:800px;margin:55px auto;padding:0 20px}h1{font-size:26px}p{color:#475467;line-height:1.6}
form{display:flex;gap:9px;margin-top:24px}input{padding:15px;flex:1;min-width:0;border-radius:9px;border:1px solid #cbd5e1;font-size:15px}
button{background:#155eef;color:white;border:0;border-radius:9px;padding:12px 20px;cursor:pointer}
.examples{display:flex;gap:8px;flex-wrap:wrap;margin:14px 0 20px}
.examples button{background:white;color:#344054;border:1px solid #d0d5dd;font-size:13px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:white;border:1px solid #eaecf0;border-radius:12px;padding:20px;line-height:1.75;min-height:96px;font-family:inherit}
small{color:#667085}button:disabled{opacity:.5}a{color:#175cd3}
</style></head>
<body><main><h1>DART 재무 질의 MVP</h1>
<p>검증된 2025년 재무지표를 PostgreSQL에서 조회합니다. 원본 공시 접수번호와 링크를 함께 표시합니다.</p>
<form id="ask"><input id="q" required minlength="3" maxlength="300" autocomplete="off"
value="삼성전자 2025년 연결 매출액과 영업이익" aria-label="재무 질문"><button id="go">조회</button></form>
<label style="display:block;margin:10px 0"><input type="checkbox" id="llm" checked style="width:auto;margin-right:6px">로컬 LLM(Ollama)으로 질문 해석 (API 요금 없음)</label>
<div class="examples"><button type="button" data-q="삼성전자 2025년 연결 매출액과 영업이익">삼성전자 실적</button>
<button type="button" data-q="삼성전자와 SK하이닉스 2025년 연결 영업이익률 비교">2개 기업 비교</button>
<button type="button" data-q="SK하이닉스 2025년 별도 당기순이익">별도 순이익</button></div>
<pre id="result">질문을 입력하고 조회하세요.</pre><small>검증 실패와 미승인 경고 자료는 자동으로 제외됩니다. 자유 SQL·예측·매매 추천은 지원하지 않습니다.</small>
<script>
const input=document.getElementById('q'), form=document.getElementById('ask');
const result=document.getElementById('result'), go=document.getElementById('go');
document.querySelectorAll('[data-q]').forEach(b=>b.addEventListener('click',()=>{input.value=b.dataset.q;form.requestSubmit()}));
form.addEventListener('submit',async e=>{e.preventDefault();go.disabled=true;result.textContent='조회 중...';
try { const r=await fetch('/api/v1/financial-ask',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({question:input.value,as_of:'20261221',default_year:2025,mode:document.getElementById('llm').checked?'local':'rules'})});
const data=await r.json();result.textContent=r.ok?data.answer:(data.detail||'조회 실패');
} catch {result.textContent='서버 연결 실패';} finally {go.disabled=false;}});
</script></main></body></html>"""


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    """개발용 로컬 입력 화면."""

    return HTMLResponse(_PAGE)
