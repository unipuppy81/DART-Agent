"""로컬 전용 DART 재무 채팅: Ollama 해석 → 검증 SQL → OpenDART 근거."""

from __future__ import annotations

import os
import secrets
import threading
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from dart_agent.agent.financial_query import (
    QueryError, _select_companies, answer_question, companies_without_revenue, has_metric_alias,
)
from dart_agent.agent.yearly_comparison import mentions_past, strip_when
from dart_agent.agent.conversation_context import (ConversationContext, context_from_result, expand_followup)
from dart_agent.agent.llm_financial import LLMServiceError
from dart_agent.agent.local_llm_financial import answer_with_local_llm
from dart_agent.agent.postgres_financial import PostgresFinancialRepository
from dart_agent.agent.analysis_orchestrator import run_analysis_agent
from dart_agent.agent.company_discovery import (
    MARGIN_NOTE, answer_company_discovery, answer_free_cash_flow, answer_list_followup, judge_candidate, parse_theme,
    sector_pattern, theme_candidates,
)
from dart_agent.agent.conversation_memory import (
    _ORDINAL, Conversation, ConversationStore, load_aliases, reject_misspelled_company, reject_partial_name, reject_unknown_company, reject_unnamed_company,
    remember, remember_refused, replace_aliases, resolve,
)
from dart_agent.agent.company_overview import Overview, answer_overview, plan_overview, read_basis
from dart_agent.agent.event_search import (
    EventPlan, answer_company_events, answer_event_search, company_events, event_evidence, heading, plan_events,
    read_kinds,
)
from dart_agent.agent.free_cash_flow import mentions_fcf
from dart_agent.agent.integrated_analysis import run_integrated_analysis
from dart_agent.agent.screening import (
    Plan, answer_company_ratios, answer_screen, company_ratios, mixed_metrics, plan_screen,
)
from dart_agent.agent.question_router import (
    GUIDE, ROUTE_NAMES, names_company, omitted_note, part_item, reject_advice, route_question, spell_results, table_item,
)
from dart_agent.disclosures.filing_answer import answer_from_filing
from dart_agent.disclosures.filing_rag import FilingRagError
from dart_agent.disclosures.table_search import answer_from_tables, table_topic
from dart_agent.disclosures.vector_search import combined_retriever
from dart_agent.storage.postgres_events import Coverage, find_events, read_coverage


app = FastAPI(title="DART 재무 채팅", version="0.3.0", docs_url=None, redoc_url=None)

# 로컬 단일 프로세스의 임시 대화 메모리: 서버 재시작 시 초기화된다.
_SESSION_LOCK = threading.Lock()
_SESSIONS: dict[str, tuple[float, ConversationContext]] = {}
_MEMORY = ConversationStore()
DATA_DIR = Path("data")
ALIAS_PATH = Path(__file__).resolve().parents[2] / "configs" / "company_aliases.json"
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

    def event_coverage(self):
        """증자·사채·자사주 공시를 모은 기간."""
        return read_coverage(self.connection)

    def events(self, kinds, start, end, corp_codes=None):
        return find_events(self.connection, kinds, start, end, corp_codes)


class AskBody(BaseModel):
    question: str = Field(min_length=3, max_length=300)
    as_of: str = Field(default="20261221", pattern=r"^[0-9]{8}$")
    default_year: int = Field(default=2025, ge=2015, le=2100)
    mode: Literal["auto", "local", "rules", "analysis"] = "local"


class ChatBody(AskBody):
    session_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


def _route_result(result: dict, route: str, session_id: str | None, question: str, expanded: str) -> dict:
    return {**result, "route": route, "route_name": ROUTE_NAMES[route], "session_id": session_id,
            "resolved_question": expanded, "context_applied": expanded != question}


def _answer_auto(repository: PassOnlyFinancialRepository, body: AskBody, session_id: str | None) -> dict:
    """앞 대화를 반영해 질문을 완성하고 알맞은 방식으로 답변."""
    question = body.question.strip()
    try:
        base = datetime.strptime(body.as_of, "%Y%m%d").date()
    except ValueError as exc:
        raise QueryError("기준일이 올바르지 않습니다.") from exc
    roster = repository.list_companies(base)
    session_id, memory = _MEMORY.get(session_id)
    aliases = load_aliases(ALIAS_PATH)
    asked = replace_aliases(question, roster, aliases)
    try:
        reject_unknown_company(question, roster, aliases)
        reject_partial_name(question, asked, roster, aliases)
        reject_unnamed_company(asked, memory, roster)
        return _answer_remembered(repository, body, session_id, memory, roster, asked)
    except QueryError as exc:
        remember_refused(memory, asked, roster)
        exc.session_id = session_id
        raise


def _answer_remembered(repository: PassOnlyFinancialRepository, body: AskBody, session_id: str,
                       memory: Conversation, roster: list, asked: str) -> dict:
    """별칭을 바꾼 질문에 답하고 대화에 기억."""
    question = body.question.strip()
    options = {"as_of": body.as_of, "year": body.default_year}

    coverage = repository.event_coverage() if memory.event or read_kinds(asked)[0] else None
    event = plan_events(asked, roster, coverage, memory)
    if event is not None:
        reject_advice(asked)
        result = _answer_events(repository, asked, event, coverage, roster, options)
        named = ", ".join(c.corp_name for c in event.companies)
        expanded = asked if not named or names_company(asked, roster) else f"{named} {asked}"
        remember(memory, expanded, "event", {**result, "event_plan": event}, roster)
        for key in ("found", "pool", "screen", "within"):
            result.pop(key, None)
        return _route_result(result, "event", session_id, question, expanded)

    plan = plan_screen(asked, roster, memory, year=body.default_year)
    if plan is not None:
        reject_advice(asked)
        result = _answer_plan(repository, asked, plan, roster, options)
        remember(memory, asked, "screen", result, roster)
        for key in ("found", "pool", "screen", "within"):
            result.pop(key, None)
        return _route_result(result, "screen", session_id, question, asked)

    # 증감 표현이 주제어에 섞이지 않게 제거
    compared = has_metric_alias(asked) and mentions_past(asked)
    whole = plan_overview(asked, roster) is not None
    # '1위 회사'는 주제가 아니라 앞에서 보여준 목록의 순서
    listed = bool(memory.shown and _ORDINAL.search(asked))
    theme = None if whole or listed else parse_theme(strip_when(asked) if compared else asked, roster)
    if theme is not None:
        result, route, expanded = answer_company_discovery(
            repository, asked, theme, roster, **options), "discovery", asked
    else:
        reject_advice(asked)
        reject_misspelled_company(asked, roster)
        asked = spell_results(asked, roster)
        resolved = resolve(asked, memory, roster,
                           lambda companies: companies_without_revenue(repository, companies, **options))
        # '1위 회사 실적은?'처럼 회사를 채운 뒤에야 알 수 있는 질문
        expanded = resolved.question if resolved.on_list else spell_results(resolved.question, roster)
        if len(expanded) > 300:
            raise QueryError("앞 대화를 포함한 질문이 300자를 넘었습니다. 질문을 짧게 적어 주세요.")
        if resolved.on_list:
            result, route = answer_list_followup(
                repository, expanded, memory.theme, memory.found, roster,
                related=not memory.screened, **options), "discovery"
        elif not names_company(expanded, roster):
            raise QueryError(GUIDE)
        elif overview := plan_overview(expanded, roster):
            result, route = answer_overview(repository, expanded, overview, **options), "overview"
        elif mixed := mixed_metrics(expanded):
            result, route = answer_company_ratios(
                repository, expanded, _select_companies(expanded, roster), mixed, **options), "financial"
        elif mentions_fcf(expanded):
            result, route = answer_free_cash_flow(
                repository, expanded, _select_companies(expanded, roster), **options), "financial"
        elif ratios := company_ratios(expanded):
            result, route = answer_company_ratios(
                repository, expanded, _select_companies(expanded, roster), ratios, **options), "financial"
        else:
            route = route_question(expanded, roster)
            if route == "overview":
                overview = Overview(_select_companies(expanded, roster)[0], read_basis(expanded))
                result = answer_overview(repository, expanded, overview, **options)
            else:
                result = _run_route(repository, body, route, expanded, roster)
                route = result.pop("route", route)
                if result.pop("whole_breakdown", False) and expanded != asked:
                    # 앞 회사에만 있던 제품 이름은 빼고 이해한 질문으로 표시
                    expanded = f"{result['company']} 제품별 매출 비중은?"
    remember(memory, expanded, route, result, roster)
    result.pop("found", None)
    if note := omitted_note(expanded, route):
        result = {**result, "answer": f"{result['answer']}\n\n{note}"}
    return _route_result(result, route, session_id, question, expanded)


def _answer_events(repository: PassOnlyFinancialRepository, question: str, plan: EventPlan, coverage: Coverage,
                   roster: list, options: dict) -> dict:
    """회사별 사건, 전체 검색, 사건이 있는 회사의 재무 순위 중 알맞은 답."""
    if plan.companies:
        return answer_company_events(repository, question, plan, coverage)
    if plan.theme:
        found = answer_company_discovery(repository, f"{plan.theme} 관련 회사", plan.theme, roster, **options)["found"]
        inside = {item.corp_code for item in found} & set(plan.within or (c.corp_code for c in roster))
        plan = replace(plan, within=tuple(inside), theme="", scope=f"'{plan.theme}' 관련 회사")
    if plan.screen is None:
        return answer_event_search(repository, question, plan, roster, coverage)
    evidence = event_evidence(company_events(repository, plan), roster)
    if not evidence:
        raise QueryError(f"{heading(plan)}가 없습니다. ({plan.start}~{plan.end})")
    screen = replace(plan.screen, notes=(*plan.screen.notes, *plan.notes))
    result = answer_screen(repository, question, screen, roster, within=tuple(evidence), evidence=evidence,
                           label=heading(plan), **options)
    return {**result, "answer": f"{result['answer']}\n- 사건 자료는 {plan.start}~{plan.end}에 결정해 공시한 계획입니다."}


def _answer_plan(repository: PassOnlyFinancialRepository, question: str, plan: Plan, roster: list,
                 options: dict) -> dict:
    """전체 상장사, 앞의 목록, 주제와 관련된 회사 중 정해진 범위에서 순위·조건 검색."""
    if not plan.theme:
        return answer_screen(repository, question, plan.screen, roster, within=plan.within, **options)
    if not sector_pattern(plan.theme):
        year = options["year"]
        result = answer_screen(repository, question, plan.screen, roster, theme=plan.theme,
                               within=tuple(theme_candidates(plan.theme, year)),
                               pick=lambda code: judge_candidate(plan.theme, code, year), **options)
        return {**result, "searched_theme": True}
    found = answer_company_discovery(repository, f"{plan.theme} 관련 회사", plan.theme, roster, **options)["found"]
    found = [item for item in found if item.relation == "core"] or found
    evidence = {item.corp_code: item for item in found}
    result = answer_screen(repository, question, plan.screen, roster, within=tuple(evidence), theme=plan.theme,
                           evidence=evidence, **options)
    return {**result, "searched_theme": True}


def _answer_document(body: AskBody, route: str, question: str, roster: list) -> dict:
    """표와 본문 중 한쪽에서 답을 못 찾으면 다른 쪽에서 검색. 답한 방식을 route로 표시."""
    options = {"year": body.default_year}
    known = table_topic(question) is not None
    if route == "table":
        item = None if known else part_item(question, roster) or table_item(question, roster)
        result = answer_from_tables(DATA_DIR, question, item=item, **options)
        if result["answered"]:
            return {**result, "route": "table"}
    text = answer_from_filing(DATA_DIR, question, retriever=combined_retriever(DATA_DIR), **options)
    if route == "filing" and not text["answered"] and not known:
        item = table_item(question, roster)
        result = answer_from_tables(DATA_DIR, question, item=item, **options) if item else None
        if result and result["answered"]:
            return {**result, "route": "table"}
    return {**text, "route": "filing"}


def _run_route(repository: PassOnlyFinancialRepository, body: AskBody, route: str, question: str,
               roster: list) -> dict:
    if route in ("filing", "table"):
        return _answer_document(body, route, question, roster)
    if route == "integrated":
        return run_integrated_analysis(repository, question, as_of=body.as_of,
                                       default_year=body.default_year, data_dir=DATA_DIR, use_llm=False)
    if route == "analysis":
        return run_analysis_agent(repository, question, as_of=body.as_of,
                                  default_year=body.default_year, use_llm=True, data_dir=DATA_DIR)
    result = answer_with_local_llm(repository, question, as_of=body.as_of, default_year=body.default_year,
                                   data_dir=DATA_DIR)
    if any(f.get("metric_code") == "operating_margin" and f.get("available") and float(f["value"]) > 100
           for f in result.get("facts") or []):
        result = {**result, "answer": f"{result['answer']}\n\n※ {MARGIN_NOTE}"}
    return result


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
            if body.mode == "auto":
                return _answer_auto(repository, body, None)
            if body.mode == "analysis":
                return run_analysis_agent(repository, body.question, as_of=body.as_of,
                                          default_year=body.default_year, use_llm=True)
            if body.mode == "local":
                return answer_with_local_llm(repository, body.question,
                                             as_of=body.as_of, default_year=body.default_year)
            return answer_question(repository, body.question,
                                   as_of=body.as_of, default_year=body.default_year)
    except (QueryError, FilingRagError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMServiceError as exc:
        raise HTTPException(status_code=503, detail="Ollama 연결에 실패했습니다. 모델과 서버 상태를 확인하세요.") from exc
    except (psycopg.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail="DB 조회에 실패했습니다. 서버 로그를 확인하세요.") from exc


@app.post("/api/v1/financial-chat")
def financial_chat(body: ChatBody):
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
            if body.mode == "auto":
                return _answer_auto(repository, body, body.session_id)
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
    except (QueryError, FilingRagError) as exc:
        # 답하지 못해도 대화는 이어지도록 식별자를 함께 반환
        return JSONResponse({"detail": str(exc), "session_id": getattr(exc, "session_id", body.session_id)}, status_code=400)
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

# 공개 모드의 접근 제어
if os.getenv("DART_PUBLIC_MODE"):
    from apps.api.public_access import install, is_public
    if is_public():
        install(app)
