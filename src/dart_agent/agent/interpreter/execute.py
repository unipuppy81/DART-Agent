"""검사를 통과한 요청을 기존 기능으로 실행."""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from dart_agent.agent.company_discovery import answer_free_cash_flow, answer_list_followup
from dart_agent.agent.company_overview import Overview, answer_overview
from dart_agent.agent.conversation_memory import Conversation
from dart_agent.agent.financial_query import METRIC_NAMES, Company, QueryError, answer_question
from dart_agent.agent.interpreter.checks import FIRST_YEAR, LAST_YEAR
from dart_agent.agent.interpreter.schema import EVENTS, METRICS, TABLE_ITEMS
from dart_agent.agent.screening import DEFAULT_LIMIT, MAX_LIMIT, Condition, Plan, Screen, answer_company_ratios
from dart_agent.disclosures.table_search import table_topic

_BASIS_WORDS = {"CFS": "연결", "OFS": "별도"}
_MARKET_WORDS = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}
_RATIOS = ("debt_ratio", "current_ratio", "roe", "roa", "eps")
_UNITS = {"조": 10**12, "억": 10**8, "원": 1, "%": 1, "none": 1}


@dataclass
class Context:
    """실행에 필요한 값. app은 기존 답변 함수를 가진 앱 모듈."""

    app: Any
    repository: Any
    roster: list[Company]
    memory: Conversation
    question: str
    companies: tuple[Company, ...] = ()
    previous_list: bool = False
    as_of: str = "20261221"


def _names(companies: tuple[Company, ...]) -> str:
    return ", ".join(c.corp_name for c in companies)


def period_words(task: dict[str, Any]) -> str:
    """연도와 분기를 기존 해석기가 읽는 말로."""
    years = sorted(set(task.get("years") or []))
    quarter = task.get("quarter", "none")
    if quarter != "none":
        span = "3분기 누적" if quarter == "q3_ytd" else "3분기"
        if len(years) > 1:
            return f"{span} 전년 동기"
        return f"작년 {span}" if years == [LAST_YEAR] else span
    if out := [y for y in years if not FIRST_YEAR <= y <= LAST_YEAR]:
        raise QueryError(f"{out[0]}년 자료는 없습니다. {FIRST_YEAR}~{LAST_YEAR}년 연간과 2026년 3분기만 있습니다.")
    return " ".join(f"{y}년" for y in years)


def _financials(task: dict[str, Any], context: Context) -> tuple[str, dict[str, Any]]:
    metrics = list(dict.fromkeys(task["metrics"]))
    basis = _BASIS_WORDS.get(task.get("basis", ""), "")
    head = " ".join(part for part in (_names(context.companies), basis, period_words(task)) if part)
    results = []
    if base := [m for m in metrics if m in METRIC_NAMES]:
        asked = f"{head} {', '.join(METRIC_NAMES[m] for m in base)}"
        results.append((asked, answer_question(context.repository, asked, as_of=context.as_of)))
    if ratios := tuple(m for m in metrics if m in _RATIOS):
        asked = f"{head} {', '.join(METRICS[m] for m in ratios)}"
        results.append((asked, answer_company_ratios(context.repository, asked, context.companies, ratios,
                                                     as_of=context.as_of)))
    if "free_cash_flow" in metrics:
        asked = f"{head} 잉여현금흐름"
        results.append((asked, answer_free_cash_flow(context.repository, asked, context.companies,
                                                     as_of=context.as_of)))
    asked = " / ".join(a for a, _ in results)
    return asked, {**results[0][1], "answer": "\n\n".join(r["answer"] for _, r in results),
                   "facts": [f for _, r in results for f in r.get("facts") or []], "route": "financial"}


def to_screen(task: dict[str, Any]) -> Screen:
    conditions = []
    for item in task.get("conditions") or []:
        metric, kind, amount = item["metric"], item["kind"], item.get("amount") or {}
        number = Decimal(str(amount.get("number") or 0).replace(",", "")) * _UNITS[amount.get("unit") or "none"]
        op = item.get("op") or "gt"
        if kind.startswith("turn_"):
            conditions.append(Condition(metric, "turn", "gt" if kind == "turn_black" else "lt"))
        elif kind.startswith("streak_"):
            sign = kind in ("streak_black", "streak_red")
            conditions.append(Condition(metric, "streak_sign" if sign else "streak",
                                        "gt" if kind in ("streak_up", "streak_black") else "lt",
                                        number or Decimal(3)))
        else:
            conditions.append(Condition(metric, kind, op, number))
    sort = task.get("sort", "none")
    limit = task.get("limit") or 0
    years = task.get("years") or [LAST_YEAR]
    return Screen(tuple(conditions), sort=sort if sort in METRICS else "", by_growth=bool(task.get("by_growth")),
                  descending=task.get("order", "desc") != "asc", limit=min(limit, MAX_LIMIT) or DEFAULT_LIMIT,
                  limited=bool(limit), market=task.get("market", "none").replace("none", ""), year=max(years),
                  basis=task.get("basis", "none").replace("none", ""))


def _screen(task: dict[str, Any], context: Context) -> tuple[str, dict[str, Any]]:
    if task.get("quarter", "none") != "none":
        raise QueryError("순위와 조건 검색은 연간 자료만 지원합니다.")
    within = context.memory.pool if context.previous_list else None
    plan = Plan(to_screen(task), task.get("topic", ""), within)
    result = context.app._answer_plan(context.repository, context.question, plan, context.roster,
                                      {"as_of": context.as_of, "year": LAST_YEAR})
    return context.question, {**result, "route": "screen"}


def event_words(task: dict[str, Any], companies: tuple[Company, ...]) -> str:
    """사건 요청을 기존 해석기가 읽는 말로."""
    years = sorted(set(task.get("years") or []))
    parts = [_names(companies), " ".join(f"{y}년" for y in years) if len(years) < 2 else f"{years[0]}년부터 {years[-1]}년까지",
             _MARKET_WORDS.get(task.get("market", ""), ""), "·".join(EVENTS[e] for e in task["events"])]
    if not companies:
        order = {"amount": "금액 큰 순", "count": "횟수 많은 순"}.get(task.get("sort", ""), "")
        parts += ["회사", order, f"{task['limit']}개" if task.get("limit") else ""]
    return " ".join(p for p in parts if p)


def _events(task: dict[str, Any], context: Context) -> tuple[str, dict[str, Any]]:
    asked = event_words(task, context.companies)
    coverage = context.repository.event_coverage()
    plan = context.app.plan_events(asked, context.roster, coverage, context.memory if context.previous_list else None)
    if plan is None:
        raise QueryError("증자·사채·자사주 조건을 정하지 못했습니다.")
    result = context.app._answer_events(context.repository, asked, plan, coverage, context.roster,
                                        {"as_of": context.as_of, "year": LAST_YEAR})
    return asked, {**result, "route": "event", "event_plan": plan}


def _body(context: Context, question: str) -> Any:
    return context.app.AskBody(question=question[:300], mode="auto", as_of=context.as_of)


def _with_company(context: Context) -> str:
    """원래 질문에 회사명이 없으면 앞에 붙임."""
    if all(c.corp_name in context.question for c in context.companies):
        return context.question
    return f"{_names(context.companies)} {context.question}"


def _table(task: dict[str, Any], context: Context) -> tuple[str, dict[str, Any]]:
    # 항목이 여럿이면 열이 서로 가려지지 않게 하나씩 검색
    if len(task["items"]) > 1:
        done = [_table({**task, "items": [item]}, replace(context, question=f"{_names(context.companies)} {TABLE_ITEMS[item]}"))
                for item in task["items"]]
        return " / ".join(a for a, _ in done), {**done[-1][1], "answer": "\n\n".join(r["answer"] for _, r in done),
                                               "answered": any(r.get("answered", True) for _, r in done)}
    asked = _with_company(context)
    items = " ".join(TABLE_ITEMS[i] for i in task["items"])
    # 원래 질문으로 표를 알 수 없으면 고른 항목으로 검색
    if table_topic(context.question) is None:
        asked = f"{_names(context.companies)} {items}"
    return asked, context.app._answer_document(_body(context, asked), "table", asked, context.roster)


def _filing(task: dict[str, Any], context: Context) -> tuple[str, dict[str, Any]]:
    asked = _with_company(context)
    return asked, context.app._answer_document(_body(context, asked), "filing", asked, context.roster)


def _theme(task: dict[str, Any], context: Context) -> tuple[str, dict[str, Any]]:
    asked = f"{task['topic']} 관련 회사" + (f" {task['limit']}개" if task.get("limit") else "")
    result = context.app.answer_company_discovery(context.repository, asked, task["topic"], context.roster,
                                                  as_of=context.as_of, year=LAST_YEAR)
    return asked, {**result, "route": "discovery"}


def _overview(task: dict[str, Any], context: Context) -> tuple[str, dict[str, Any]]:
    if len(context.companies) > 1:
        raise QueryError("한눈에 보기는 한 번에 한 회사만 보여드립니다.")
    basis = task.get("basis", "none").replace("none", "")
    asked = f"{_names(context.companies)} 한눈에 보기"
    result = answer_overview(context.repository, asked, Overview(context.companies[0], basis), as_of=context.as_of,
                             year=LAST_YEAR)
    return asked, {**result, "route": "overview"}


def _analysis(task: dict[str, Any], context: Context) -> tuple[str, dict[str, Any]]:
    route = "integrated" if task.get("analysis") == "integrated" else "analysis"
    basis = _BASIS_WORDS.get(task.get("basis", ""), "")
    asked = " ".join(p for p in (_names(context.companies), basis, period_words(task), "재무 분석해줘") if p)
    result = context.app._run_route(context.repository, _body(context, asked), route, asked, context.roster)
    return asked, {**result, "route": route}


def _list_financials(task: dict[str, Any], context: Context) -> tuple[str, dict[str, Any]]:
    """앞에서 찾은 회사 목록의 지표."""
    names = ", ".join(METRICS[m] for m in task["metrics"])
    order = " 낮은 순" if task.get("order") == "asc" else " 높은 순"
    count = f" {task['limit']}개" if task.get("limit") else ""
    asked = f"{period_words(task)} {names}{order}{count}".strip()
    result = answer_list_followup(context.repository, asked, context.memory.theme, context.memory.found,
                                  context.roster, as_of=context.as_of, related=not context.memory.screened)
    return asked, {**result, "route": "discovery"}


_RUNNERS = {"financials": _financials, "screen": _screen, "events": _events, "table": _table,
            "filing": _filing, "theme": _theme, "overview": _overview, "analysis": _analysis}


def run_task(task: dict[str, Any], context: Context) -> tuple[str, dict[str, Any]]:
    """실행에 쓴 질문과 답변."""
    if context.previous_list and task["tool"] == "financials":
        return _list_financials(task, context)
    return _RUNNERS[task["tool"]](task, context)
