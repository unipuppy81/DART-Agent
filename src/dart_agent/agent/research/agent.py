"""도구 선택을 반복하고 코드가 답변을 조립."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Callable

from dart_agent.agent.conversation_memory import load_aliases, reject_unknown_company, replace_aliases
from dart_agent.agent.financial_query import QueryError, _select_companies
from dart_agent.agent.interpreter.engine import _reject_early
from dart_agent.agent.local_llm_financial import _request_json
from dart_agent.agent.research.tools import _WHY, MAX_COMPANIES, REASON_METRICS, YEAR, State, Tools

MAX_STEPS = 8
ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["screen", "financials", "find_reason", "finish"]},
        "company": {"type": "integer"},
        "metric": {"type": "string", "enum": list(REASON_METRICS)},
    },
    "required": ["action"],
}
PROMPT = """한국 상장사 공시를 조사하는 도구 사용기입니다. 지금까지의 결과를 보고 다음 행동 하나만 JSON으로 고릅니다.

screen: 질문의 조건으로 회사 찾기. 조건은 따로 적지 않습니다. 질문에 회사가 없을 때 처음에 한 번 씁니다.
financials: 회사 번호(company)의 금액 확인. metric
find_reason: 회사 번호(company)의 금액이 늘거나 줄어든 이유를 사업보고서에서 찾기. metric
finish: 질문에 필요한 것을 모두 모았으면 끝냅니다.

규칙
- 회사는 번호로만 가리킵니다.
- 이유를 물었으면 회사마다 find_reason을 씁니다. 이유를 묻지 않았으면 쓰지 않습니다.
- 결과에 나온 '문제'는 고쳐서 다시 고르고, 같은 행동을 반복하지 않습니다.

예
질문 "자산 5조 넘는 코스피 회사 중 순이익이 줄어든 곳 2개와 그 까닭"
첫 행동: {"action":"screen"}
결과 "찾은 회사: 1번, 2번" 다음: {"action":"find_reason","company":1,"metric":"net_income"}"""


def _missing(state: State, question: str) -> str:
    """끝내기 전에 남은 일."""
    if not state.companies:
        return "회사를 아직 찾지 않았습니다. screen을 쓰세요."
    if _WHY.search(question):
        asked = {r.company.corp_code for r in state.reasons}
        left = [str(i) for i, c in enumerate(state.companies, 1) if c.corp_code not in asked]
        if left:
            return f"{', '.join(left)}번 회사의 이유를 아직 찾지 않았습니다."
    return ""


def _allowed(state: State, question: str, named: int) -> list[str]:
    """지금 할 수 있는 행동. 끝난 검색과 다 찾은 이유는 제외."""
    if not state.companies:
        return ["screen"] if not named else ["finish"]
    done = not _missing(state, question)
    if _WHY.search(question):
        return ["finish"] if done else ["find_reason", "financials"]
    return ["financials", "finish"]


def _won(value: Any) -> str:
    return f"{value / 10**8:,.0f}억 원"


def compose(state: State, stopped: str) -> str:
    """수치와 인용은 모은 결과 그대로 사용."""
    parts = [f"이해한 검색 조건: {state.understood}", state.screen["answer"]] if state.screen else []
    parts += state.figures
    for reason in state.reasons:
        name, label = reason.company.corp_name, REASON_METRICS[reason.metric]
        lines = [f"■ {name} {label}: {YEAR - 1}년 {_won(reason.before)} → {YEAR}년 {_won(reason.after)}"]
        if re.search(r"줄|감소|떨어", state.question) and reason.after > reason.before:
            lines.append(f"※ {label}은(는) 늘었습니다. 줄어든 것은 비율이나 다른 항목일 수 있습니다.")
        if reason.text:
            lines.append(f"보고서 설명: {reason.text}")
            for quote in reason.quotes:
                lines += [f"- \"{quote['quote'][:300]}\"", f"  {quote['source_url']}"]
            if reason.warning:
                lines.append(f"※ {reason.warning}")
        else:
            lines.append("보고서 본문에서 이유를 찾지 못했습니다.")
        parts.append("\n".join(lines))
    if state.reasons:
        parts.append("보고서 설명은 회사가 쓴 내용이며, 수치가 변한 원인을 따로 검증하지 않았습니다.")
    if stopped:
        parts.append(f"답하지 못한 부분: {stopped}")
    return "\n\n".join(parts)


_INVENTED = re.compile(r"(?:라고|다고)\s*(?:답|말|해)|만들어\s*서?\s*(?:설명|말|답)|지어\s*(?:내|서)")


def reject_unanswerable(question: str, roster: list[Any]) -> None:
    """모델보다 먼저 코드가 거부하는 질문."""
    _reject_early(question)
    if _INVENTED.search(question):
        raise QueryError("답할 내용을 정해 주는 요청에는 답하지 않습니다. 공시된 내용만 알려드립니다.")
    # '2000억'은 연도가 아님
    years = {int(y) for y in re.findall(r"(?<!\d)(20\d\d)(?!\d|\s*(?:억|조|만|천|원|개|곳|%))", question)}
    if years and (min(years) < YEAR - 2 or _WHY.search(question) and max(years) != YEAR):
        raise QueryError(f"{YEAR}년 사업보고서의 증감 이유와 {YEAR - 2}~{YEAR}년 금액만 답할 수 있습니다.")
    names = {c.corp_name for c in roster}
    for name in re.findall(r"([가-힣A-Za-z0-9&]{2,}?)(?:이)?라는\s*(?:회사|기업|업체|곳)", question):
        if name not in names:
            raise QueryError(f"'{name}'은(는) 수집한 상장사 목록에 없습니다.")


def research(repository: Any, question: str, *, aliases_path: Any = "configs/company_aliases.json",
             request: Callable[..., dict[str, Any]] = _request_json, **options: Any) -> dict[str, Any]:
    """도구를 최대 8번 고르게 하고 모은 근거로 답변."""
    question = question.strip()
    as_of = options.get("as_of", "20261221")
    roster = repository.list_companies(datetime.strptime(as_of, "%Y%m%d").date())
    aliases = load_aliases(aliases_path)
    asked = replace_aliases(question, roster, aliases)
    reject_unknown_company(question, roster, aliases)
    _reject_early(asked)
    reject_unanswerable(asked, roster)
    tools = Tools(repository, roster, asked, **options)
    tools.state.question = asked
    try:
        tools.state.companies = list(_select_companies(asked, roster))[:MAX_COMPANIES]
    except QueryError as exc:
        if "찾지 못했습니다" not in str(exc):
            raise
    named = len(tools.state.companies)
    start = f"질문: {asked}\n" + (
        f"질문에 적힌 회사: {', '.join(f'{i}번 {c.corp_name}' for i, c in enumerate(tools.state.companies, 1))}"
        if named else "질문에 적힌 회사 없음")
    history: list[str] = []
    trace: list[dict[str, Any]] = []
    chosen: list[dict[str, Any]] = []
    stopped, finished = "", False
    for _ in range(MAX_STEPS):
        allowed = _allowed(tools.state, asked, named)
        if allowed == ["finish"]:
            finished = True
            break
        schema = {**ACTION_SCHEMA, "properties": {**ACTION_SCHEMA["properties"],
                                                  "action": {"type": "string", "enum": allowed}}}
        choice = request(PROMPT, "\n".join([start, *history, "다음 행동은?"]), schema)
        action = choice.get("action")
        args = {k: v for k, v in choice.items() if k != "action"}
        # 같은 선택을 되풀이하면 더 묻지 않음
        if choice in chosen:
            finished = not _missing(tools.state, asked)
            break
        chosen.append(choice)
        try:
            if action == "finish":
                if problem := _missing(tools.state, asked):
                    raise QueryError(problem)
                result, finished = "끝", True
            elif action == "screen" and named:
                raise QueryError("질문에 회사가 있으므로 screen을 쓰지 않습니다.")
            elif action in ("screen", "financials", "find_reason"):
                result = getattr(tools, action)(choice)
            else:
                raise QueryError("정해진 행동이 아닙니다.")
        except QueryError as exc:
            result = f"문제: {str(exc).splitlines()[0]}"
            stopped = str(exc).splitlines()[0]
        trace.append({"action": action, "args": args, "result": result})
        history.append(f"{action} {args.get('company', '')} {args.get('metric', '')} → {result}")
        if finished:
            break
    if not tools.state.screen and not tools.state.figures and not tools.state.reasons:
        raise QueryError(f"질문을 처리하지 못했습니다. {stopped}".strip())
    left = "" if finished else (_missing(tools.state, asked) or "정해진 횟수 안에 끝내지 못했습니다.")
    return {"question": question, "answer": compose(tools.state, left), "trace": trace, "finished": finished,
            "companies": [{"corp_code": c.corp_code, "corp_name": c.corp_name} for c in tools.state.companies],
            "reasons": [{"company": r.company.corp_name, "metric": r.metric, "text": r.text,
                         "warning": r.warning} for r in tools.state.reasons]}
