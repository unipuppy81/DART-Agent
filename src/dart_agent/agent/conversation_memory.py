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
from typing import Any, Callable

from dart_agent.agent.company_discovery import Found, is_list_followup, parse_theme
from dart_agent.agent.financial_query import (
    _ALIAS_PATTERN, METRIC_NAMES, Company, QueryError, _select_companies, has_metric_alias,
)
from dart_agent.agent.free_cash_flow import mentions_fcf
from dart_agent.agent.quarterly import mentions_quarter, quarter_phrase
from dart_agent.agent.yearly_comparison import detect_period

MAX_TURNS = 10
MAX_ATTACHED = 5
# 답하지 못한 질문
REFUSED = "refused"
_PLURAL = re.compile(r"얘네(?:들)?|걔네(?:들)?|쟤네(?:들)?|(?:이|그|저|위)\s*(?:회사|기업|업체|종목)들|이것들|그것들|이들|둘\s*다|모두|전부")
_SINGULAR = re.compile(r"(?:이|그|저|해당|방금)\s*(?:회사|기업|업체|곳)(?!들)|거기|여기|얘(?!네)|걔(?!네)")
_FILLER = re.compile(r"^(?:그럼|그러면|그리고|또|그런데|근데|이번에는|아까)\s+")
_ORDINALS = {"첫": 1, "두": 2, "세": 3, "네": 4, "다섯": 5}
_ORDINAL = re.compile(
    r"(?:(?P<num>\d{1,2})\s*(?:위|번|번째)\s*(?:회사|기업|업체|곳)|(?P<num2>\d{1,2})\s*번째|"
    r"(?P<word>첫|두|세|네|다섯)\s*번째)\s*(?:회사|기업|업체|곳)?|(?P<last>(?:마지막|꼴찌)\s*(?:회사|기업|업체|곳))")
_BASIS = re.compile(r"연결|별도")
_ANNUAL = re.compile(r"연간|사업\s*보고서|20\d\d")
# 조건에 맞는 회사를 새로 찾아 달라는 말
_SEARCH = re.compile(
    r"(?:회사|기업|업체|종목|곳)(?:들)?(?:을|를)?\s*(?:좀\s*)?(?:찾아|골라|뽑아|추천)|"
    r"(?:늘|줄|많|큰|높|낮|적|좋|성장|증가|감소)\S*\s*(?:회사|기업|업체|종목|곳)(?:들)?(?:은|는|이)?\s*"
    r"(?:어디|알려|보여|있)")
# 앞에서 물은 회사의 공시 내용에 해당하는 상대
_PARTNER = re.compile(r"경쟁|계열|자회사|거래처|고객|매입처|매출처|납품|공급")
SEARCH_GUIDE = ("회사를 찾으려면 주제나 조건을 적어 주세요.\n"
                "예: 메모리 관련 회사 매출은? / 영업이익 상위 20개 회사 / 부채비율 100% 이하이고 매출 늘어난 회사")
_SHORT_REASON = re.compile(r"^(?:왜|이유|원인|무슨\s*이유)\S*\s*\S*\??$")


@dataclass
class Turn:
    """답변이 끝난 질문 하나."""

    question: str
    route: str
    companies: tuple[Company, ...]
    metrics: tuple[str, ...] = ()
    basis: str = ""
    quarter: str = ""


@dataclass
class Conversation:
    """한 대화의 기억."""

    turns: list[Turn] = field(default_factory=list)
    theme: str = ""
    found: list[Found] = field(default_factory=list)
    shown: list[Company] = field(default_factory=list)
    on_list: bool = False
    # 조건에 맞은 회사 전체와, 주제 없이 찾은 목록인지 여부
    pool: tuple[str, ...] = ()
    screened: bool = False
    # 앞 순위 답변의 조건과 검색 범위
    screen: Any = None
    within: tuple[str, ...] | None = None
    # 앞에서 찾은 증자·사채·자사주 공시의 조건
    event: Any = None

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
        # '기아자동차'처럼 별칭에 회사명이 들어 있으면 별칭을 뺀 나머지에서 확인
        rest = question.replace(alias, " ") if name in alias else question
        if name not in official or alias not in question or name in rest:
            continue
        # 별칭으로 시작하는 다른 회사명(현대차증권 등)은 그대로 둠
        if any(alias in other and other in question for other in official):
            continue
        # '신한'처럼 짧은 별칭은 뒤에 조사만 올 때 사용
        end = r"(?=$|[\s,?]|(?:은|는|이|가|을|를|의|도|와|과|랑|이랑|하고)(?:[\s,?]|$))" if len(alias) <= 2 else r"(?![A-Za-z0-9])"
        question = re.sub(r"(?<![가-힣A-Za-z0-9])" + re.escape(alias) + end, name, question)
    return question


UNLISTED_PATH = Path("configs/unlisted_companies.json")
_COMPANY_WORD = re.compile(r"^[가-힣A-Za-z&]{2,}(?:생명|화재|증권|은행|카드|캐피탈|손해보험|손보|금융지주|자산운용|홀딩스)$")
_NOT_COMPANY = re.compile(r"^(?:신용|체크|법인|선불|인터넷전문|인터넷|상호저축|저축|지방|시중|유가|투자|종합|대형|중소형)?(?:생명|화재|증권|은행|카드|캐피탈|손해보험|손보|금융지주|자산운용)$")


def reject_unknown_company(question: str, roster: list[Company], aliases: dict[str, str]) -> None:
    """자료에 없는 회사를 앞에서 물은 회사로 바꿔 답하지 않음."""
    known = {c.corp_name for c in roster}
    unlisted = load_aliases(UNLISTED_PATH)
    if any(name in question for name in known if len(name) > 2):
        return
    for word in re.findall(r"[가-힣A-Za-z0-9&]+", question):
        name = re.sub(r"(?<=[가-힣A-Za-z]{2})(?:은|는|이|가|을|를|의|도|와|과|랑|이랑)$", "", word)
        for item in (word, name):
            if item in known or aliases.get(item) in known:
                break
            if item in unlisted or (_COMPANY_WORD.match(item) and not _NOT_COMPANY.match(item)):
                parent = unlisted.get(item, "")
                hint = (f" 이 회사가 속한 {parent}의 자료는 있습니다. 예: {parent} 순이익은?" if parent in known
                        else " 수집한 상장사 목록에 없습니다.")
                raise QueryError(f"'{item}'의 자료가 없어 답하지 않았습니다.{hint}")


_WORD_END = re.compile(r"(?<=[가-힣A-Za-z]{3})(?:은|는|이|가|을|를|의|도|와|과|랑|이랑|하고)$")
MIN_TYPO = 4


def _one_apart(left: str, right: str) -> bool:
    """한 글자만 바뀌거나 빠진 이름인지 확인."""
    if abs(len(left) - len(right)) > 1 or left == right:
        return False
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) == 1
    short, long = sorted((left, right), key=len)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def _part_missing(short: str, full: str) -> bool:
    """이름의 가운데나 끝 한 군데가 빠졌는지 확인. 'HD일렉트릭'과 'HD현대일렉트릭'."""
    lost = len(full) - len(short)
    if not 2 <= lost <= 4 or lost > len(short) // 2:
        return False
    return any(full[:i] + full[i + lost:] == short for i in range(1, len(short) + 1))


def _near_names(word: str, names: set[str]) -> list[str]:
    """한 글자가 다르거나 일부가 빠진 회사명."""
    for same in (_one_apart, _part_missing, lambda short, full: full.startswith(short) and full != short):
        if found := [n for n in names if same(word, n)]:
            return sorted(found, key=lambda n: (abs(len(n) - len(word)), n))[:3]
    return []


def _suggest(word: str, near: list[str]) -> QueryError:
    hint = f" 비슷한 이름: {', '.join(near)}" if near else ""
    return QueryError(f"'{word}'라는 회사를 찾지 못했습니다.{hint}\n회사명을 확인해 다시 물어보세요.")


_PARTICLES = re.compile(r"(?:은|는|이|가|을|를|의|도|만|와|과|랑|이랑|하고|에|에서|에게|한테|보다|부터|까지|처럼|이나|나|란|이란|및)+")
# 회사명에 붙여 써도 그 회사를 가리키는 말
_JOINED = re.compile(r"자동차|그룹|본사|회사|기업|주식|주가|관련|같은|(?:총|한번에)?\s*정리|현황|소개|설명|\S*(?:줘|줄래|주세요|알려|보여|어때|뭐해|[가-힣]+해)$")


def reject_partial_name(question: str, asked: str, roster: list[Company], aliases: dict[str, str]) -> None:
    """'SK바이오팜'처럼 앞부분만 맞는 이름을 그 앞부분의 회사(SK)로 답하지 않음. asked는 별칭을 바꾼 질문."""
    official = {c.corp_name for c in roster}
    chosen = {c.corp_name for c in _named(asked, roster)}
    heads = chosen | {alias for alias, name in aliases.items() if name in chosen}
    for word in re.findall(r"[가-힣A-Za-z0-9&]+", question):
        item = _WORD_END.sub("", word)
        head = max((h for h in heads if word.startswith(h)), key=len, default="")
        rest = word[len(head):]
        if not head or not rest or {word, item} & (official | set(aliases)) or _PARTICLES.fullmatch(rest):
            continue
        near = _near_names(item, {n for n in official if len(n) > len(head)})
        if chosen & set(near):
            continue
        if near and not has_metric_alias(item):
            raise _suggest(item, near)
        if not (_VALUE_WORD.match(rest) or _LEAD_WORD.fullmatch(rest) or _JOINED.match(rest) or _named(rest, roster)):
            raise _suggest(item, near)


# 수치나 표를 답하게 되는 낱말
_VALUE_WORD = re.compile(
    rf"{_ALIAS_PATTERN.pattern}|영업익|순익|이익|비율|률|빚|자산|부채|자본|실적|재무|배당|직원|연봉|급여|근속|주주|지분|가동|수주|"
    r"증자|감자|사채|자사주|자기주식|현금|흑자|적자|주당|한눈|요약|분석|(?<![A-Za-z])(?:CB|BW|EB|FCF|ROE|ROA|EPS)(?![A-Za-z])", re.I)
# 회사명 자리에 올 수 있는 그 밖의 말
_LEAD_WORD = re.compile(
    r"(?:그럼|그러면|그리고|또|그런데|근데|아니|그래서|반면|혹시|그냥|좀|다시|한번|이번|지난|직전|최근|올해|작년|재작년|전년|당기|"
    r"연간|분기|상반기|하반기|누적|연결|별도|개별|기준|총|전체|모든|모두|전부|둘|셋|다|중|그중|이중|해당|방금|거긴|거기|여긴|여기|"
    r"얘|걔|이|그|저|위|비교|대비|보다|동기|동분기|같은|기간|추이|변화|증감|연속|상위|하위|톱|순위|가장|제일|더|많은|적은|"
    r"큰|작은|높은|낮은|얼마|왜|어떻게|뭐|몇|20\d\d|\d+|년|개년|년간|년치|월|원|조|억|에|의|은|는|을|를|가|도|과|와|랑|이랑|"
    r"으로|로|까지|부터|해서|하면|서)+", re.I)
# 회사를 새로 찾는 질문
_MANY = re.compile(r"회사|기업|업체|종목|곳|데(?![가-힣])|코스피|코스닥|상장|관련")


def reject_unnamed_company(question: str, memory: Conversation, roster: list[Company]) -> None:
    """수치 앞에 모르는 이름이 있으면 앞에서 물은 회사의 값으로 답하지 않음."""
    if memory.last is None or _named(question, roster) or _MANY.search(question) or parse_theme(question, roster):
        return
    # 앞 대화를 가리키는 말은 제외
    words = re.findall(r"[가-힣A-Za-z0-9&]+", _strip(_ORDINAL.sub(" ", question)))
    first = next((i for i, word in enumerate(words) if _VALUE_WORD.search(word)), None)
    for word in words[:first or 0]:
        if not _LEAD_WORD.fullmatch(word):
            reject_misspelled_company(question, roster)
            raise QueryError(f"'{word}'을(를) 회사명으로 확인하지 못해 앞에서 물은 회사로 바꿔 답하지 않았습니다.\n"
                             "정식 회사명이나 '그 회사'를 넣어 다시 물어보세요.")


def reject_misspelled_company(question: str, roster: list[Company]) -> None:
    """회사명 오타를 앞에서 물은 회사로 바꿔 답하지 않고 비슷한 이름을 안내."""
    names = {c.corp_name for c in roster if len(c.corp_name) >= MIN_TYPO}
    if _named(question, roster):
        return
    for word in re.findall(r"[가-힣A-Za-z0-9&]+", question):
        for item in dict.fromkeys((word, _WORD_END.sub("", word))):
            if len(item) < MIN_TYPO or has_metric_alias(item):
                continue
            if near := _near_names(item, names):
                raise _suggest(item, near)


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


def resolve(question: str, memory: Conversation, roster: list[Company],
            without_revenue: Callable[[tuple[Company, ...]], set[str]] | None = None) -> Resolved:
    """생략된 회사·지표·재무기준을 앞 대화에서 보충. 적힌 조건은 바꾸지 않음."""
    question = _FILLER.sub("", question.strip())
    last = memory.last
    named = _named(question, roster)
    if named:
        if last and last.route != REFUSED and _only_company(question, named):
            if memory.on_list:
                if without_revenue and without_revenue(named):
                    return Resolved(_join(named, "영업이익, 당기순이익, 자산총계는?"))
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

    # 새 회사를 찾는 질문에는 앞의 회사를 붙이지 않음
    if (_SEARCH.search(question) and not _PARTNER.search(question)
            and not _PLURAL.search(question) and not _SINGULAR.search(question)):
        raise QueryError(SEARCH_GUIDE)

    companies = last.companies[:MAX_ATTACHED]
    together = re.search(r"(둘|셋)(?:이|을|다|\s|은|의)", question)
    if together and len(companies) == 1:
        # 하나씩 물은 회사들을 함께 비교
        recent = dict.fromkeys(c for turn in reversed(memory.turns) for c in turn.companies)
        companies = tuple(recent)[:2 if together[1] == "둘" else 3][::-1]
    if not companies:
        return Resolved(question)
    rest = _strip(question)
    # 분기 대화는 연간이나 연도를 말하기 전까지 유지
    quarter = "" if mentions_quarter(rest) or _ANNUAL.search(rest) else last.quarter
    if last.metrics and not has_metric_alias(rest) and not mentions_fcf(rest):
        labels = ", ".join(METRIC_NAMES[m] for m in last.metrics if m in METRIC_NAMES)
        # '별도로는?', '왜?'처럼 지표를 생략한 짧은 질문
        if labels and _BASIS.search(rest) and len(rest) <= 12:
            basis = "별도" if "별도" in rest else "연결"
            return Resolved(_join(companies, f"{quarter} {basis} {labels}은?".strip()))
        if labels and _SHORT_REASON.match(rest):
            return Resolved(_join(companies, f"{labels} 변동 {rest}"))
    # '3분기는?', '연간은?'처럼 기간만 바꾼 질문
    switched = len(rest) <= 14 and (mentions_quarter(rest) or "연간" in rest)
    if (not has_metric_alias(rest) and not mentions_fcf(rest)
            and (switched or detect_period(rest, 2025))):
        # 직전에 물은 대상을 붙여 '작년보다는?'을 완성
        previous = ", ".join(METRIC_NAMES[m] for m in last.metrics if m in METRIC_NAMES)
        if "free_cash_flow" in last.metrics:
            previous = "잉여현금흐름"
        elif last.route == "analysis":
            previous = "재무 분석"
        elif last.route == "overview":
            previous = "매출액, 영업이익, 당기순이익"
        if "연간" in rest:
            rest = rest.replace("연간", " ").strip(" 은는?") + "?"
            rest = "" if rest == "?" else rest
        rest = f"{previous} {rest}".strip()
    if last.basis == "OFS" and has_metric_alias(rest) and not _BASIS.search(rest):
        rest = f"별도 {rest}"
    if quarter and (has_metric_alias(rest) or mentions_fcf(rest)):
        rest = f"{quarter} {rest}"
    return Resolved(_join(companies, rest))


def remember_refused(memory: Conversation, question: str, roster: list[Company]) -> None:
    """답하지 못한 질문에서도 회사는 기억. '매출액'처럼 이어서 답할 수 있게 함."""
    try:
        companies = _named(question, roster)
    except QueryError:
        return
    if companies:
        memory.on_list = False
        memory.add(Turn(question, REFUSED, companies))


def remember(memory: Conversation, question: str, route: str, result: dict[str, Any],
             roster: list[Company]) -> None:
    """답변에 쓰인 조건만 저장."""
    by_code = {c.corp_code: c for c in roster}
    if route == "event" or (route in ("discovery", "screen") and not (memory.event and result.get("within") is not None)):
        memory.event = result.get("event_plan")
    asked_route = route
    if route in ("discovery", "screen") or (route == "event" and "found" in result):
        listed = {item.corp_code for item in result["found"]}
        route = "screen" if route == "event" else route
        if route == "discovery" and memory.screened and memory.pool and listed <= set(memory.pool):
            pass  # 순위 목록에 이어 물은 답변은 검색 범위를 유지
        else:
            # 주제로 찾은 회사 안에서 거른 결과는 계속 그 주제의 목록
            inner = route == "screen" and result.get("within") is not None and memory.pool and not memory.screened
            memory.screened = route == "screen" and not result.get("searched_theme") and not inner
            memory.screen, memory.within = result.get("screen"), result.get("within")
            memory.pool = tuple(result.get("pool") or (i.corp_code for i in result["found"]))
            memory.theme = memory.theme if inner else result["theme"]
        memory.found = list(result["found"])
        memory.shown = [by_code[c["corp_code"]] for c in result["companies"] if c["corp_code"] in by_code]
        memory.on_list = True
        memory.add(Turn(question, asked_route, ()))
        return
    metrics = tuple(dict.fromkeys(f["metric_code"] for f in result.get("facts") or []
                                  if isinstance(f, dict) and f.get("metric_code"))) if route == "financial" else ()
    # 자동으로 별도를 보여준 것은 사용자가 고른 기준이 아님
    explicit = (route == "financial" and not result.get("basis_fallback")
                or route == "overview" and result.get("basis_asked"))
    basis = result.get("financial_basis") if explicit else ""
    memory.on_list = False
    memory.add(Turn(question, route, _named(question, roster), metrics, basis or "",
                    quarter_phrase(question) if route == "financial" else ""))
