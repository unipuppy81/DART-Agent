"""거부 검사, 회사 확정, 해석, 검사, 실행의 순서."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from dart_agent.agent.conversation_memory import (
    Conversation, load_aliases, reject_misspelled_company, reject_unknown_company, remember, remember_refused,
    replace_aliases,
)
from dart_agent.agent.financial_query import (
    _ALIAS_PATTERN, _CURRENCY, _DICTATED, _MONTH, _YEAR_END, Company, QueryError, _select_companies,
)
from dart_agent.agent.interpreter.checks import check, normalize, strip_companies
from dart_agent.agent.interpreter.execute import Context, run_task
from dart_agent.agent.interpreter.schema import (
    EVENTS, METRICS, PROMPT, SCHEMA, TABLE_ITEMS, UNSUPPORTED_REASONS,
)
from dart_agent.agent.local_llm_financial import _mask_companies, _request_json
from dart_agent.agent.question_router import reject_advice
from dart_agent.disclosures.filing_rag import FilingRagError

# 지표, 연도, 기준, 조사와 짧은 어미만 남으면 확실한 질문
_PLAIN = re.compile(r"(?:20\d\d\s*년?|연결|별도|기준|은|는|이|가|을|를|의|도|야|요|좀|얼마\S{0,4}|알려\S{0,4}|[\s,?.!~])*")
_TOOL_NAMES = {"overview": "한눈에 보기", "filing": "공시 본문", "analysis": "재무 분석", "screen": "순위·조건 검색"}
_QUARTERS = {"q3": "2026년 3분기", "q3_ytd": "2026년 3분기 누적"}


@dataclass
class Session:
    """한 대화의 기억."""

    memory: Conversation = field(default_factory=Conversation)
    plan: dict[str, Any] | None = None
    question: str = ""


def quick_plan(question: str, named: tuple[Company, ...]) -> dict[str, Any] | None:
    """모델 없이 정할 수 있는 확실한 질문."""
    if not named:
        return None
    rest = strip_companies(question, named)
    if len(named) == 1 and not rest.strip(" ?!.~"):
        return {"unsupported": "none", "target": "named", "tasks": [{"tool": "overview"}]}
    codes = {"매출액": "revenue", "매출": "revenue", "영업이익": "operating_profit", "당기순이익": "net_income",
             "순이익": "net_income", "자산총계": "total_assets", "부채총계": "total_liabilities",
             "자본총계": "total_equity", "영업이익률": "operating_margin", "순이익률": "net_margin",
             "부채비율": "debt_ratio", "유동비율": "current_ratio"}
    pattern = re.compile("|".join(sorted(codes, key=len, reverse=True)))
    metrics = [codes[m.group()] for m in pattern.finditer(rest)]
    if not metrics or not _PLAIN.fullmatch(_ALIAS_PATTERN.sub(" ", pattern.sub(" ", rest))):
        return None
    task: dict[str, Any] = {"tool": "financials", "metrics": list(dict.fromkeys(metrics))}
    if years := sorted({int(y) for y in re.findall(r"20\d\d", rest)}):
        task["years"] = years
    for basis, word in (("CFS", "연결"), ("OFS", "별도")):
        if word in rest:
            task["basis"] = basis
    return {"unsupported": "none", "target": "named", "tasks": [task]}


def describe(plan: dict[str, Any], companies: tuple[Company, ...]) -> str:
    """이해한 질문."""
    target = ", ".join(c.corp_name for c in companies) or (
        "앞에서 찾은 회사" if plan["target"] == "previous_list" else "전체 상장사")
    parts = []
    for task in plan["tasks"]:
        words = [_TOOL_NAMES.get(task["tool"], "")]
        words += [METRICS[m] for m in task.get("metrics") or []]
        words += [TABLE_ITEMS[i] for i in task.get("items") or []]
        words += [EVENTS[e] for e in task.get("events") or []]
        words += [f"'{task['topic']}' 관련 회사"] if task.get("topic") else []
        for item in task.get("conditions") or []:
            amount = item.get("amount") or {}
            unit = "" if amount.get("unit") in (None, "none") else amount["unit"]
            words.append(f"{METRICS[item['metric']]} {amount.get('number', '')}{unit} 조건")
        if task.get("sort") in METRICS:
            words.append(f"{METRICS[task['sort']]} {'낮은' if task.get('order') == 'asc' else '높은'} 순")
        if task.get("quarter", "none") != "none":
            words.append(_QUARTERS[task["quarter"]])
        elif task.get("years"):
            words.append("·".join(f"{y}년" for y in sorted(task["years"])))
        words += [{"CFS": "연결", "OFS": "별도"}.get(task.get("basis", ""), "")]
        words += [f"{task['limit']}곳"] if task.get("limit") else []
        parts.append(" ".join(w for w in words if w))
    return f"{target} · {' / '.join(parts)}"


def _reject_early(question: str) -> None:
    """모델보다 먼저 코드가 거부하는 질문."""
    reject_advice(question)
    if _DICTATED.search(question):
        raise QueryError("정해 준 숫자로는 답하지 않습니다. 공시된 수치만 알려드립니다.")
    if _MONTH.search(_YEAR_END.sub(" ", question)):
        raise QueryError("월별 수치는 지원하지 않습니다.")
    if _CURRENCY.search(question):
        raise QueryError("외화 환산은 지원하지 않습니다.")
    if re.search(r"(?<!주)주가(?!\s*(?:안정|관리))|내년", question):
        raise QueryError(UNSUPPORTED_REASONS["price_or_forecast"])
    if re.search(r"(?<!\d)[124]\s*분기|[상하]반기", question) and not re.search(r"증자|감자|사채|자사\s*주", question):
        raise QueryError("분기 자료는 2026년 3분기와 전년 같은 분기만 있습니다.")


def _named(question: str, roster: list[Company]) -> tuple[Company, ...]:
    try:
        return _select_companies(question, roster)
    except QueryError as exc:
        if "찾지 못했습니다" in str(exc):
            return ()
        raise


def choose(question: str, named: tuple[Company, ...], session: Session,
           request: Callable[..., dict[str, Any]] = _request_json) -> dict[str, Any]:
    """모델이 고른 요청. 검사에 걸리면 한 번만 다시 고르게 하고 그래도 안 되면 되물음."""
    memory = session.memory
    last = memory.last
    has_company = bool(last and last.companies)
    has_list = bool(memory.found)
    earlier = session.question if session.plan else ""
    # 고를 수 있는 대상은 코드가 정함
    targets = ["named"] if named else [
        *(["previous"] if has_company else []), *(["previous_list"] if has_list else []), "all"]
    schema = {**SCHEMA, "properties": {**SCHEMA["properties"], "target": {"type": "string", "enum": targets}}}
    content = f"질문에 회사: {'있음' if named else '없음'}\n질문: {_mask_companies(question, named)}"
    if session.plan:
        state = f"앞에서 찾은 회사 목록 {len(memory.found)}곳" if memory.on_list else "앞에서 회사 하나를 물음"
        content = f"앞 요청: {json.dumps(session.plan, ensure_ascii=False)}\n{state}\n{content}"
    problems: list[str] = []
    for _ in range(2):
        retry = f"\n앞서 고른 답의 문제: {' '.join(problems)} 고쳐서 다시 고르세요." if problems else ""
        plan = request(PROMPT, content + retry, schema)
        if reason := UNSUPPORTED_REASONS.get(plan.get("unsupported")):
            raise QueryError(reason)
        plan = normalize(plan, question, named, previous=session.plan)
        problems = check(plan, question, named, has_company=has_company, has_list=has_list, earlier=earlier)
        if not problems:
            return plan
    raise QueryError("질문을 정확히 이해하지 못해 답하지 않았습니다. 회사와 항목, 연도를 나눠서 다시 물어보세요.\n"
                     f"확인하지 못한 점: {' '.join(dict.fromkeys(problems))}")


def answer(app: Any, repository: Any, question: str, session: Session, *, as_of: str = "20261221",
           request: Callable[..., dict[str, Any]] = _request_json) -> dict[str, Any]:
    """질문 하나에 답하고 이해한 질문을 함께 반환."""
    question = question.strip()
    roster = repository.list_companies(datetime.strptime(as_of, "%Y%m%d").date())
    aliases = load_aliases(app.ALIAS_PATH)
    asked = replace_aliases(question, roster, aliases)
    try:
        reject_unknown_company(question, roster, aliases)
        _reject_early(asked)
        named = _named(asked, roster)
        if not named:
            reject_misspelled_company(asked, roster)
        plan = quick_plan(asked, named)
        interpreter = "rules" if plan else "model"
        plan = plan or choose(asked, named, session, request)
        memory = session.memory
        companies = named or (memory.last.companies if plan["target"] == "previous" and memory.last else ())
        context = Context(app, repository, roster, memory, asked, companies,
                          plan["target"] == "previous_list", as_of)
        done, failed = [], []
        for task in plan["tasks"]:
            try:
                done.append(run_task(task, context))
            except (QueryError, FilingRagError) as exc:
                failed.append(str(exc))
        if not done:
            raise QueryError("\n".join(failed))
    except (QueryError, FilingRagError):
        remember_refused(session.memory, asked, roster)
        raise
    understood = describe(plan, companies)
    text = "\n\n".join([f"이해한 질문: {understood}", *(result["answer"] for _, result in done),
                        *(f"답하지 못한 부분: {message}" for message in failed)])
    used, result = done[-1]
    route = result.get("route") or "filing"
    expanded = used if not companies or any(c.corp_name in used for c in companies) else f"{companies[0].corp_name} {used}"
    remember(memory, expanded, route, result, roster)
    session.plan, session.question = plan, f"{session.question} {asked}"[-600:]
    listed = [c for _, r in done for c in r.get("companies") or [] if isinstance(c, dict)]
    return {"answer": text, "route": done[0][1].get("route") or route, "resolved_question": understood,
            "interpreter": interpreter, "companies": listed, "plan": plan,
            "answered": any(r.get("answered", True) for _, r in done)}
