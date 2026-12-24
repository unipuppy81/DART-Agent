"""앞 대화의 회사·지표·찾은 목록을 기억하고 이어지는 질문을 완성."""
from __future__ import annotations

import json
import re
import threading
import time
import secrets
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from dart_agent.agent.company_discovery import Found, is_list_followup
from dart_agent.agent.financial_query import (
    METRIC_NAMES, Company, QueryError, _select_companies, has_metric_alias,
)
from dart_agent.agent.free_cash_flow import mentions_fcf

MAX_TURNS = 10
MAX_ATTACHED = 5
_PLURAL = re.compile(r"얘네(?:들)?|걔네(?:들)?|쟤네(?:들)?|(?:이|그|저|위)\s*(?:회사|기업|업체|종목)들|이것들|그것들|이들|둘\s*다|모두|전부")
_SINGULAR = re.compile(r"(?:이|그|저|해당|방금)\s*(?:회사|기업|업체|곳)(?!들)|거기|여기|얘(?!네)|걔(?!네)")
_FILLER = re.compile(r"^(?:그럼|그러면|그리고|또|그런데|근데|이번에는|아까)\s+")
_ORDINALS = {"첫": 1, "두": 2, "세": 3, "네": 4, "다섯": 5}
_ORDINAL = re.compile(
    r"(?:(?P<num>\d{1,2})\s*(?:위|번|번째)\s*(?:회사|기업|업체|곳)|(?P<num2>\d{1,2})\s*번째|"
    r"(?P<word>첫|두|세|네|다섯)\s*번째)\s*(?:회사|기업|업체|곳)?|(?P<last>(?:마지막|꼴찌)\s*(?:회사|기업|업체|곳))")
_BASIS = re.compile(r"연결|별도")
_SHORT_REASON = re.compile(r"^(?:왜|이유|원인|무슨\s*이유)\S*\s*\S*\??$")


@dataclass
class Turn:
    """답변이 끝난 질문 하나."""

    question: str
    route: str
    companies: tuple[Company, ...]
    metrics: tuple[str, ...] = ()
    basis: str = ""


@dataclass
class Conversation:
    """한 대화의 기억."""

    turns: list[Turn] = field(default_factory=list)
    theme: str = ""
    found: list[Found] = field(default_factory=list)
    shown: list[Company] = field(default_factory=list)
    on_list: bool = False

    @property
    def last(self) -> Turn | None:
        return self.turns[-1] if self.turns else None

    def add(self, turn: Turn) -> None:
        self.turns = [*self.turns, turn][-MAX_TURNS:]


@dataclass(frozen=True)
class Resolved:
    """앞 대화를 반영해 완성한 질문."""

    question: str
    on_list: bool = False


class ConversationStore:
    """메모리에만 두는 대화 저장소. 서버를 다시 켜면 초기화."""

    def __init__(self, *, ttl: float = 2 * 60 * 60, limit: int = 128) -> None:
        self._ttl, self._limit = ttl, limit
        self._items: dict[str, tuple[float, Conversation]] = {}
        self._lock = threading.Lock()

    def get(self, session_id: str | None) -> tuple[str, Conversation]:
        """기억이 없으면 새 대화를 시작."""
        with self._lock:
            now = time.monotonic()
            for key in [k for k, (stamp, _) in self._items.items() if now - stamp > self._ttl]:
                self._items.pop(key)
            if session_id in self._items:
                self._items[session_id] = (now, self._items[session_id][1])
                return session_id, self._items[session_id][1]
            session_id = secrets.token_urlsafe(24)
            self._items[session_id] = (now, Conversation())
            if len(self._items) > self._limit:
                self._items.pop(min(self._items, key=lambda k: self._items[k][0]))
            return session_id, self._items[session_id][1]


@lru_cache(maxsize=4)
def load_aliases(path: Path) -> dict[str, str]:
    """흔히 줄여 부르는 회사명."""
    try:
        return dict(json.loads(Path(path).read_text(encoding="utf-8")))
    except OSError:
        return {}


def replace_aliases(question: str, roster: list[Company], aliases: dict[str, str]) -> str:
    """'현대차' 같은 별칭을 공시 회사명으로 변경."""
    official = {c.corp_name for c in roster}
    for alias in sorted(aliases, key=len, reverse=True):
        name = aliases[alias]
        if name not in official or alias not in question or name in question:
            continue
        # 별칭으로 시작하는 다른 회사명(현대차증권 등)은 그대로 둠
        if any(alias in other and other in question for other in official):
            continue
        question = re.sub(r"(?<![가-힣A-Za-z0-9])" + re.escape(alias) + r"(?![A-Za-z0-9])", name, question)
    return question


def _named(question: str, roster: list[Company]) -> tuple[Company, ...]:
    try:
        return _select_companies(question, roster)
    except QueryError as exc:
        if "찾지 못했습니다" in str(exc):
            return ()
        raise


def _strip(question: str) -> str:
    return re.sub(r"\s+", " ", _PLURAL.sub(" ", _SINGULAR.sub(" ", question))).strip(" ,")


def _join(companies: tuple[Company, ...] | list[Company], rest: str) -> str:
    """회사명을 앞에 붙인 질문. 조사만 남은 앞머리는 제거."""
    rest = re.sub(r"^(?:의|은|는|이|가|을|를|도|들)\s+", "", rest.strip())
    return f"{', '.join(c.corp_name for c in companies)} {rest}"


def _only_company(question: str, companies: tuple[Company, ...]) -> bool:
    rest = _FILLER.sub("", question.strip())
    for company in companies:
        rest = rest.replace(company.corp_name, " ").replace(company.stock_code, " ")
    return not re.sub(r"은|는|도|이|가|요|랑|와|과|어때|어떄|[\s?,.!]", "", rest)


def resolve(question: str, memory: Conversation, roster: list[Company]) -> Resolved:
    """생략된 회사·지표·재무기준을 앞 대화에서 보충. 적힌 조건은 바꾸지 않음."""
    question = _FILLER.sub("", question.strip())
    last = memory.last
    named = _named(question, roster)
    if named:
        if last and _only_company(question, named):
            if memory.on_list:
                return Resolved(_join(named, "매출액, 영업이익률은?"))
            # '오뚜기는?'이면 직전 질문의 회사만 교체
            previous = last.question
            for company in last.companies:
                previous = previous.replace(company.corp_name, " ").replace(company.stock_code, " ")
            previous = re.sub(r"^[\s,]*(?:의|은|는|이|가|와|과)?\s+", "", re.sub(r"[ ,]+", " ", previous))
            return Resolved(_join(named, previous))
        return Resolved(question)
    if last is None:
        return Resolved(question)

    ordinal = _ORDINAL.search(question)
    if ordinal and memory.shown:
        number = (len(memory.shown) if ordinal["last"] else
                  int(ordinal["num"] or ordinal["num2"] or _ORDINALS[ordinal["word"]]))
        if not 1 <= number <= len(memory.shown):
            raise QueryError(f"앞에서 보여드린 회사는 {len(memory.shown)}곳입니다.")
        rest = question[:ordinal.start()] + " " + question[ordinal.end():]
        return Resolved(_join([memory.shown[number - 1]], rest))

    # 회사 하나를 묻고 나서 '저 회사들'이라고 하면 앞의 목록으로 돌아감
    back = len(last.companies) <= 1 and _PLURAL.search(question)
    if memory.found and (memory.on_list or back):
        if is_list_followup(question) or mentions_fcf(question):
            return Resolved(question, on_list=True)
        names = ", ".join(c.corp_name for c in memory.shown[:3])
        raise QueryError("앞에서 찾은 회사들은 재무지표로만 비교할 수 있습니다. "
                         f"사업 내용이나 이유는 회사를 하나 정해 물어보세요. 예: {names} 중 하나, 또는 '1위 회사'")

    companies = last.companies[:MAX_ATTACHED]
    if not companies:
        return Resolved(question)
    rest = _strip(question)
    if last.metrics and not has_metric_alias(rest) and not mentions_fcf(rest):
        labels = ", ".join(METRIC_NAMES[m] for m in last.metrics if m in METRIC_NAMES)
        # '별도로는?', '왜?'처럼 지표를 생략한 짧은 질문
        if labels and _BASIS.search(rest) and len(rest) <= 12:
            basis = "별도" if "별도" in rest else "연결"
            return Resolved(_join(companies, f"{basis} {labels}은?"))
        if labels and _SHORT_REASON.match(rest):
            return Resolved(_join(companies, f"{labels} 변동 {rest}"))
    if last.basis == "OFS" and has_metric_alias(rest) and not _BASIS.search(rest):
        rest = f"별도 {rest}"
    return Resolved(_join(companies, rest))


def remember(memory: Conversation, question: str, route: str, result: dict[str, Any],
             roster: list[Company]) -> None:
    """답변에 쓰인 조건만 저장."""
    by_code = {c.corp_code: c for c in roster}
    if route == "discovery":
        memory.theme, memory.found = result["theme"], list(result["found"])
        memory.shown = [by_code[c["corp_code"]] for c in result["companies"] if c["corp_code"] in by_code]
        memory.on_list = True
        memory.add(Turn(question, route, ()))
        return
    metrics = tuple(dict.fromkeys(f["metric_code"] for f in result.get("facts") or []
                                  if isinstance(f, dict) and f.get("metric_code"))) if route == "financial" else ()
    basis = result.get("financial_basis") if route == "financial" else ""
    memory.on_list = False
    memory.add(Turn(question, route, _named(question, roster), metrics, basis or ""))
