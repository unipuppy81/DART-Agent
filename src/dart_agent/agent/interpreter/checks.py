"""모델이 고른 요청을 질문과 대조하는 검사."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from dart_agent.agent.event_search import read_kinds
from dart_agent.agent.financial_query import Company
from dart_agent.agent.interpreter.schema import TARGETS, TOOLS
from dart_agent.agent.quarterly import detect_quarter, mentions_quarter
from dart_agent.agent.screening import _ONE, _OTHER, _SPOKEN, _metric_of
from dart_agent.agent.yearly_comparison import _COMPARE, detect_period
from dart_agent.disclosures.table_search import table_topic

COMPANY_TOOLS = frozenset({"financials", "overview", "table", "filing", "analysis"})
GLOBAL_TOOLS = frozenset({"screen", "theme"})
FIRST_YEAR, LAST_YEAR = 2023, 2025
_RELATIVE = ((r"재작년", 2024), (r"(?<!재)작년|전년|지난\s*해", 2025), (r"올해|금년", 2026))
# 뜻이 넓어 지표로 단정할 수 없는 말
_VAGUE = re.compile(r"빚|이익|수익성|마진율?")
_CUMULATIVE = re.compile(r"누적|분기\s*까지")
_TWO_YEARS = re.compile(r"비교|돌아선|돌아섰|(?:흑자|적자)\s*(?:로\s*)?전환")
_MARKETS = (("KOSPI", r"코스피"), ("KOSDAQ", r"코스닥"))
_COUNT = re.compile(r"(?:상위|top|톱|탑)\s*(\d{1,2})|(\d{1,2})\s*(?:개(?![년월])|곳|군데|종목)", re.I)
_NUMBER = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(조|억|%|퍼센트|프로)")


def strip_companies(question: str, companies: tuple[Company, ...]) -> str:
    """회사명 속 숫자나 낱말이 조건으로 읽히지 않게 제거."""
    for company in sorted(companies, key=lambda c: -len(c.corp_name)):
        question = question.replace(company.corp_name, " ").replace(company.stock_code, " ")
    for pattern, number in _SPOKEN:
        question = re.sub(pattern, number, question)
    return question


def asked_years(text: str) -> set[int]:
    years = {int(y) for y in re.findall(r"(?<!\d)(20\d\d)(?!\d)", text)}
    return years | {year for pattern, year in _RELATIVE if re.search(pattern, text)}


def asked_metrics(text: str) -> set[str]:
    """지표 사전이 분명히 알아보는 지표."""
    return {_metric_of(m) for m in _ONE.finditer(_OTHER.sub(" ", text)) if not _VAGUE.fullmatch(m.group().strip())}


# 도구마다 쓰는 조건
_FIELDS = {"financials": ("metrics", "years", "quarter", "basis", "order", "limit"), "overview": ("basis",),
           "screen": ("conditions", "sort", "by_growth", "order", "limit", "market", "years", "basis", "topic"),
           "events": ("events", "years", "sort", "limit", "market"), "table": ("items",), "filing": (),
           "theme": ("topic", "limit"), "analysis": ("analysis", "basis", "years")}


def _years(tool: str, text: str) -> list[int]:
    """질문에 적힌 연도. 견주는 말이면 두 해, 3년 추이면 세 해."""
    asked = asked_years(text)
    if tool == "financials":
        period = detect_period(text)
        if period and len(period.years) == 3:
            return list(period.years)
        if (_COMPARE.search(text) or _TWO_YEARS.search(text)) and len(asked) < 2:
            year = min(asked, default=LAST_YEAR)
            return sorted({year, year - 1 if year > FIRST_YEAR else year + 1})
    elif tool == "events" and asked and re.search(r"부터|이후", text):
        return [min(asked), LAST_YEAR + 1]
    return sorted(asked)


def normalize(plan: Any, question: str, named: tuple[Company, ...], *, previous: dict[str, Any] | None = None) -> Any:
    """코드가 질문에서 바로 읽을 수 있는 조건은 코드 값으로 채우고 도구와 무관한 값은 제거."""
    if shape(plan):
        return plan
    text = strip_companies(question, named)
    follow_up = previous is not None
    quartered = any(t.get("quarter", "none") != "none" for t in (previous or {}).get("tasks") or [])
    tasks = []
    for original in plan["tasks"]:
        fields = _FIELDS[original["tool"]]
        task = {k: v for k, v in original.items() if k == "tool" or k in fields}
        if "basis" in fields:
            if words := [b for b, w in (("CFS", "연결"), ("OFS", "별도")) if w in text]:
                task["basis"] = words[-1]
            elif not follow_up:
                task.pop("basis", None)
        if "market" in fields:
            if markets := [m for m, w in _MARKETS if re.search(w, text)]:
                task["market"] = markets[0]
            elif not follow_up:
                task.pop("market", None)
        if "limit" in fields and (found := _COUNT.search(text)):
            task["limit"] = int(found[1] or found[2])
        if "quarter" in fields and mentions_quarter(text):
            quarter = detect_quarter(text)
            task["quarter"] = "q3_ytd" if quarter.cumulative else "q3"
            task["years"] = [2025, 2026] if quarter.compare else [2025] if quarter.prior else []
        elif "years" in fields:
            if "quarter" in fields and _CUMULATIVE.search(text) and (quartered or task.get("quarter") == "q3"):
                task["quarter"], task["years"] = "q3_ytd", []
            elif "quarter" in fields and not follow_up:
                task.pop("quarter", None)
            if task.get("quarter", "none") == "none":
                if years := _years(original["tool"], text):
                    task["years"] = years
                elif not follow_up:
                    task.pop("years", None)
        tasks.append(task)
    return {**plan, "tasks": tasks}


def _number(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value).replace(",", ""))
    except InvalidOperation:
        return None


def shape(plan: Any) -> list[str]:
    """정해진 도구와 값인지 확인."""
    if not isinstance(plan, dict) or plan.get("target") not in TARGETS or not isinstance(plan.get("tasks"), list):
        return ["형식이 다릅니다."]
    if not 1 <= len(plan["tasks"]) <= 2:
        return ["tasks는 1개나 2개여야 합니다."]
    return ["정해진 tool이 아닙니다." for task in plan["tasks"]
            if not isinstance(task, dict) or task.get("tool") not in TOOLS]


def _needs(task: dict[str, Any]) -> str:
    field = {"financials": "metrics", "events": "events", "table": "items", "theme": "topic"}.get(task["tool"])
    return f"{task['tool']}에는 {field}가 필요합니다." if field and not task.get(field) else ""


def check(plan: Any, question: str, named: tuple[Company, ...], *, has_company: bool, has_list: bool,
          earlier: str = "") -> list[str]:
    """고른 요청이 질문과 맞지 않는 이유. 비어 있으면 통과. earlier는 앞 질문."""
    if problems := shape(plan):
        return problems
    tasks, target = plan["tasks"], plan["target"]
    tools = {task["tool"] for task in tasks}
    text = strip_companies(question, named)
    problems = [p for task in tasks if (p := _needs(task))]

    if named and target not in ("named", "all"):
        problems.append("질문에 회사가 있으므로 target은 named입니다.")
    if target == "named" and not named:
        problems.append("질문에서 확인한 회사가 없습니다.")
    if target == "previous" and not has_company:
        problems.append("앞에서 물은 회사가 없습니다.")
    if target == "previous_list" and not has_list:
        problems.append("앞에서 찾은 회사 목록이 없습니다.")
    if target == "all" and tools & COMPANY_TOOLS:
        problems.append("회사를 확인하지 못했거나 도구가 맞지 않습니다.")
    if named and tools & GLOBAL_TOOLS:
        problems.append("회사를 물은 질문에는 screen이나 theme을 쓰지 않습니다.")

    quarters = [task.get("quarter", "none") for task in tasks if task["tool"] == "financials"]
    if mentions_quarter(text) and "financials" in tools and all(q == "none" for q in quarters):
        problems.append("질문의 분기가 빠졌습니다.")
    if not mentions_quarter(text + earlier) and any(q != "none" for q in quarters):
        problems.append("질문에 없는 분기입니다.")
    if _CUMULATIVE.search(text) and any(q == "q3" for q in quarters):
        problems.append("누적 금액은 q3_ytd입니다.")

    years = {y for task in tasks for y in task.get("years") or []}
    wanted = asked_years(text)
    dated = tools & {"financials", "screen", "events"}
    if dated and all(q == "none" for q in quarters):
        effective = years or {LAST_YEAR}
        if missing := wanted - effective:
            problems.append(f"질문의 연도 {sorted(missing)}가 빠졌습니다.")
        compared = _COMPARE.search(text) or _TWO_YEARS.search(text)
        if "financials" in tools and len(named) <= 1 and compared and len(effective) < 2:
            problems.append("두 해를 견주는 질문이므로 years에 두 해를 넣어야 합니다.")

    for basis, word in (("CFS", "연결"), ("OFS", "별도")):
        chosen = any(task.get("basis") == basis for task in tasks)
        if word in text and not chosen:
            problems.append(f"질문의 {word} 기준이 빠졌습니다.")
        if chosen and word not in text + earlier:
            problems.append(f"질문에 {word} 기준이 없습니다.")
    for market, word in _MARKETS:
        if re.search(word, text) and dated and not any(task.get("market") == market for task in tasks):
            problems.append(f"질문의 {word} 조건이 빠졌습니다.")
    if (found := _COUNT.search(text)) and tools & {"screen", "events", "theme"}:
        count = int(found[1] or found[2])
        if not any(task.get("limit") == count for task in tasks):
            problems.append(f"질문의 개수 {count}이 limit에 없습니다.")

    amounts = [c.get("amount") or {} for task in tasks for c in task.get("conditions") or []]
    chosen_numbers = {_number(a.get("number")) for a in amounts} - {None}
    if "screen" in tools:
        for number, unit in _NUMBER.findall(text):
            if _number(number) not in chosen_numbers:
                problems.append(f"질문의 조건 {number}{unit}이 빠졌습니다.")
    written = {_number(n) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text + earlier)} | {Decimal(0)}
    if invented := chosen_numbers - written:
        problems.append(f"질문에 없는 숫자입니다: {', '.join(map(str, invented))}")

    if "events" in tools and not read_kinds(text + " " + earlier)[0]:
        problems.append("질문에 증자·사채·자사주가 없으므로 events를 쓰지 않습니다.")
    if read_kinds(text)[0] and "events" not in tools:
        problems.append("증자·사채·자사주를 물었으므로 events가 필요합니다.")
    topic = table_topic(text)
    if topic and not tools & {"table", "filing", "screen"}:
        problems.append(f"{topic.name}을(를) 물었으므로 table이 필요합니다.")

    if not tools & {"filing", "analysis", "overview"} and not (topic and topic.name == "매출구성"):
        covered = set()
        for task in tasks:
            covered |= set(task.get("metrics") or []) | {task.get("sort")}
            covered |= {c.get("metric") for c in task.get("conditions") or []}
        if missing := asked_metrics(text) - covered:
            problems.append(f"질문의 지표 {sorted(missing)}가 빠졌습니다.")

    squashed = re.sub(r"\s", "", question + earlier)
    for task in tasks:
        if task["tool"] == "theme" and task.get("topic") and re.sub(r"\s", "", task["topic"]) not in squashed:
            problems.append("topic은 질문에 적힌 낱말이어야 합니다.")
    return problems
