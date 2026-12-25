"""증자·감자·사채·자기주식 사건 질문. 규칙으로만 해석하고 모르는 조건은 거부."""
from __future__ import annotations

import calendar
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Protocol

from dart_agent.agent.company_discovery import (
    SYNONYM_PATH, Found, _same_names, format_won, parse_theme, split_industry,
)
from dart_agent.agent.conversation_memory import _ORDINAL, _ORDINALS, Conversation
from dart_agent.agent.financial_query import Company, QueryError, _receipt_link, _select_companies
from dart_agent.agent.question_router import names_company
from dart_agent.agent.screening import (
    _AMOUNT, _COUNT, _MARKET, _NEGATED, _NOUN, _ONE, _OP, _POINTING, _RANGE, _UNKNOWN, MAX_LIMIT, Screen, _amount, _leftover,
    parse_screen,
)
from dart_agent.events.kinds import BY_CODE
from dart_agent.events.records import Event
from dart_agent.storage.postgres_events import Coverage

DEFAULT_LIMIT = 10
RECENT_DAYS = 90
BONDS = ("convertible_bond", "warrant_bond", "exchangeable_bond")
TREASURY = ("buyback", "treasury_disposal", "trust_contract", "trust_termination", "trust_extension")
TRUSTS = frozenset({"trust_contract", "trust_termination"})
TRUST_NOTE = "신탁계약은 끝내고 다시 맺은 금액도 더해져 실제 산 금액보다 클 수 있습니다."
MARKETS = {"KOSPI": ("Y", "코스피"), "KOSDAQ": ("K", "코스닥")}
SUPPORTED = ("유상·무상증자, 감자, 전환사채, 신주인수권부사채, 교환사채, 자사주 취득·처분·신탁계약을 찾을 수 있습니다.\n"
             "예: 최근 유상증자한 회사 / 올해 전환사채 많이 발행한 코스닥 회사 / 삼성전자 자사주 샀어?")

_KIND_WORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("warrant_bond",), r"신주\s*인수권\s*부?\s*사채|(?<![A-Za-z])BW(?![A-Za-z])"),
    (("exchangeable_bond",), r"교환\s*사채|(?<![A-Za-z])EB(?![A-Za-z])"),
    (("convertible_bond",), r"전환\s*사채|(?<![A-Za-z])CB(?![A-Za-z])"),
    (BONDS, r"메자닌|주식\s*연계\s*(?:채권|사채)|(?<![가-힣])사채(?!\s*(?:이자|업))"),
    (("mixed_increase",), r"유무상\s*증자"),
    (("paid_increase", "mixed_increase"), r"유상\s*증자|(?<![가-힣])유증"),
    (("free_increase", "mixed_increase"), r"무상\s*증자|(?<![가-힣])무증"),
    (("paid_increase", "free_increase", "mixed_increase"), r"(?<![가-힣])증자"),
    (("capital_reduction",), r"(?:유상|무상)\s*감자|(?<![가-힣])감자(?!\s*(?:칩|튀김|전분|스낵|가격|농|재배|관련|과자|탕))"),
)
_TREASURY = re.compile(r"자사\s*주(?:식)?|자기\s*주식")
_TRUST = re.compile(r"신탁\s*(?:계약)?(?:\s*연장\S*)?")
_ENDED = re.compile(r"해지")
_BOUGHT = re.compile(r"취득|매입|매수|사들\S*|(?<![가-힣])(?:산|샀\S*|사는|살|사겠\S*|사기로)(?=[\s?]|$)")
_SOLD = re.compile(r"처분|매각|매도|(?<![가-힣])(?:판|팔\S*|파는)(?=[\s?]|$)")
_BURNED = re.compile(r"소각")
# 사건이 아니라 남은 금액이나 조건을 묻는 말
_STATE = re.compile(
    r"잔액|잔고|미상환|보유|회계|평가\s*(?:손|이익)|이자|리픽싱|주석|비중|만기|(?<!채무)(?<!채무 )상환|전환\s*청구|갖고|가지고|가진|남았|남은")
_LEFT = re.compile(r"잔액|잔고|미상환|남았|남은|갚")
_HOW_MANY = re.compile(r"몇\s*주")
_MEANING = re.compile(r"(?:이란|란|이?\s*(?:뭐야|뭔가요|뭐예요|무엇|뭐지|무슨\s*뜻))|뜻|의미|개념|차이")
_NOT_DONE = re.compile(r"없는|없던|없었던|않은|않는|(?<![가-힣])(?:안|못)\s*(?:한|하)")
_UNIT_PRICE = re.compile(r"(?:전환|행사|교환|발행)\s*가(?:격|액)?")
_FUNDS = re.compile(r"시설\s*자금|운영\s*자금|채무\s*상환(?:\s*자금)?|타법인\s*증권|영업\s*양수(?:\s*자금)?")
_FISCAL = re.compile(r"(?:2025\s*년|작년)(?:에)?(?=\s*(?:영업|당기|순)?\s*(?:적자|흑자|손실|순손실|매출|영업\s*이익|순\s*이익|부채))")
_TOGETHER = re.compile(r"하고|둘\s*다|모두|같이|함께|동시에|(?<=[가-힣])도\s")
_TIMES = re.compile(r"(\d{1,2}|두|세|네|다섯)\s*(?:번|차례|회)(?:\s*(?:이상|넘게))?")
_NUMBERS = {"두": 2, "세": 3, "네": 4, "다섯": 5}
_METHOD = re.compile(r"제?\s*(?:3|삼)\s*자\s*배정|주주\s*배정|일반\s*공모|주주\s*우선\s*공모|사모|공모")
_BY_METHOD = re.compile(rf"(?:{_METHOD.pattern})\s*(?:방식\S*|증자|으로|로)?")
_VERBS = re.compile(
    r"결정|발행|공시|발표|실시|진행|추진|단행|체결|계약|맺\S*|어치|관련\s*공시|방식\S*|찍은|찍었\S*|들어|같이|함께|동시에|모두|둘\s*다|낸|냈\S*|벌인|올린|나온|올라온|들어간|이력|내역|현황|사례|소식|뉴스|규모|금액|건수|"
    r"(?<![가-힣])(?:한|했\S*|하는|할|하고|된|됐\S*|있\S*|없\S*|언제\S*|얼마\S*|왜|이유\S*|목적\S*|여부|적|또|번|최근에?|요즘|새로|새|다시|큰손)(?=[\s?]|$)|"
    r"(?<=\s)(?:을|를|은|는|이|가|도|의|에|로|나|이나|와|과|랑|이랑|하고)(?=\s|$)")
_BIG = re.compile(
    r"(?:가장|제일)?\s*(?:많이|크게|큰|많은|컸던|많았던)|(?:규모|금액|총액|액)\S?\s*(?:순|큰|상위|합계)|상위|순위|1\s*[등위](?:은|는)?|(?:가장|제일)\s*(?=\s|$)|합계\S?")
_OFTEN = re.compile(r"공시\S?\s*(?:가장|제일)?\s*많\S*|(?:가장|제일)?\s*(?:여러\s*(?:번|차례)|자주|반복\S*|횟수\S*)|(?:가장|제일)?\s*(?:많은|많이)\s*횟수")
_DILUTING = re.compile(r"(?:희석|전환|주식\s*수\s*대비)?\s*비율\S*\s*(?:가장|제일)?\s*(?:큰|높은)|희석\S*")
_SMALL = re.compile(r"(?:금액|규모)?\S?\s*(?:작은|적은|적게)|하위")
_LIMIT = re.compile(rf"(?P<num>{_AMOUNT})\s*(?:어치|규모)?\s*(?:을|를|이|가)?\s*(?:{_OP})\s*(?:인|의|으로|로)?")


class EventRepository(Protocol):
    """사건 기록 조회."""

    def event_coverage(self) -> Coverage | None: ...

    def events(self, kinds: Iterable[str], start: date, end: date,
               corp_codes: Iterable[str] | None = None) -> list[Event]: ...


@dataclass(frozen=True)
class EventPlan:
    """질문에서 읽은 사건 조건과 검색 범위."""

    kinds: tuple[str, ...]
    label: str
    start: date
    end: date
    period: str
    stated: bool = False
    companies: tuple[Company, ...] = ()
    sort: str = "recent"  # recent, amount, percent, count
    descending: bool = True
    limit: int = DEFAULT_LIMIT
    low: Decimal | None = None
    high: Decimal | None = None
    method: str = ""
    market: str = ""
    screen: Screen | None = None
    theme: str = ""
    within: tuple[str, ...] | None = None
    notes: tuple[str, ...] = ()
    strict: bool = False  # '넘는', '미만'이면 같은 금액은 제외
    fund: str = ""
    scope: str = ""  # 앞의 목록이 아닌 주제로 좁힌 범위의 설명
    times: int = 1
    # 모두 있어야 하는 종류 묶음
    every: tuple[tuple[str, ...], ...] = ()


def read_kinds(question: str) -> tuple[tuple[str, ...], str, str]:
    """사건 종류와 화면에 쓸 이름, 종류를 지운 나머지 글."""
    groups, label, text = _read_groups(question)
    return tuple(dict.fromkeys(code for group in groups for code in group)), label, text


def _read_groups(question: str) -> tuple[list[tuple[str, ...]], str, str]:
    """따로 적은 종류마다 묶음 하나."""
    kinds: list[tuple[str, ...]] = []
    labels: list[str] = []
    text = question
    for codes, pattern in _KIND_WORDS:
        found = re.search(pattern, text, re.I)
        if found:
            kinds.append(codes)
            labels.append({"CB": "전환사채", "BW": "신주인수권부사채", "EB": "교환사채", "유증": "유상증자",
                           "무증": "무상증자", "사채": "전환·교환·신주인수권부사채"}.get(found.group().upper(), re.sub(r"\s", "", found.group())))
            text = re.sub(pattern, " ", text, flags=re.I)
    if _TREASURY.search(text):
        text = _TREASURY.sub(" ", text)
        if _BURNED.search(text):
            raise QueryError("자사주 소각 공시는 아직 모으지 않아 답할 수 없습니다. 자사주 취득·처분·신탁계약은 물어보실 수 있습니다.")
        trust, ended, bought, sold = (p.search(text) for p in (_TRUST, _ENDED, _BOUGHT, _SOLD))
        if trust:
            kinds.append(("trust_termination",) if ended else ("trust_contract", "trust_extension"))
        elif bought or sold:
            kinds += [("buyback", "trust_contract")] if bought else []
            kinds += [("treasury_disposal",)] if sold else []
        else:
            kinds.append(TREASURY)
        labels.append("자사주 신탁계약 해지" if trust and ended else "자사주 신탁계약" if trust else
                      "자사주 취득·처분" if bought and sold else "자사주 취득" if bought else "자사주 처분" if sold else "자사주")
        for pattern in (_TRUST, _ENDED, _BOUGHT, _SOLD):
            text = pattern.sub(" ", text)
    return kinds, "·".join(labels), text


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _back(day: date, months: int) -> date:
    """몇 달 전 같은 날."""
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


_YEAR_WORD = r"(?:20\d\d\s*년?|올해|금년|작년|지난\s*해|재작년)"


def _year_of(word: str, today: date) -> int:
    number = re.search(r"20\d\d", word)
    return int(number.group()) if number else today.year - (2 if "재작년" in word else 1 if re.search("작년|지난", word) else 0)


def read_period(text: str, today: date) -> tuple[date | None, date | None, str, str]:
    """기간 표현과 그 표현을 지운 나머지 글."""
    def cut(match: re.Match[str]) -> str:
        return text[:match.start()] + " " + text[match.end():]

    span = r"(?<![\d가-힣])(\d{1,3}|한|두|세|석|여섯)\s*(일|주일?|개월|달|년)"
    if m := (re.search(rf"(?:최근|지난)\s*{span}\s*(?:간|동안|사이|이내|안|내)?(?:에)?(?=[\s?]|$)", text)
             or re.search(rf"{span}\s*(?:간|동안|사이|이내|안|내)(?:에)?(?=[\s?]|$)", text)):
        count = {"한": 1, "두": 2, "세": 3, "석": 3, "여섯": 6}.get(m[1]) or int(m[1])
        unit = m[2][0]
        start = (today - timedelta(days=count * (7 if unit == "주" else 1) - 1) if unit in "일주"
                 else _back(today, count * (12 if unit == "년" else 1)) + timedelta(days=1))
        if count:
            return start, today, f"최근 {count}{'개월' if unit in '개달' else '주' if unit == '주' else unit}", cut(m)
    if m := re.search(r"이번\s*달|지난\s*달|저번\s*달", text):
        base = today if m.group().startswith("이번") else _back(today.replace(day=1), 1)
        return base.replace(day=1), min(today, _month_end(base.year, base.month)), f"{base.year}년 {base.month}월", cut(m)
    if m := re.search(r"오늘|어제|이번\s*주(?!식)|(?:지난|저번)\s*주(?!식)", text):
        word, monday = re.sub(r"\s", "", m.group()), today - timedelta(days=today.weekday())
        first, last, label = {
            "오늘": (today, today, "오늘"), "어제": (today - timedelta(days=1), today - timedelta(days=1), "어제"),
            "이번주": (monday, today, "이번 주")}.get(word, (monday - timedelta(days=7), monday - timedelta(days=1), "지난주"))
        return first, last, label, cut(m)
    if m := re.search(r"(이번|지난|저번)\s*분기", text):
        month = (today.month - 1) // 3 * 3 + 1
        first = date(today.year, month, 1) if m[1] == "이번" else _back(date(today.year, month, 1), 3)
        return first, min(today, _month_end(first.year, first.month + 2)), f"{first.year}년 {(first.month + 2) // 3}분기", cut(m)
    if m := re.search(rf"(?P<a>{_YEAR_WORD})\s*(?:이랑|랑|과|와|하고|부터|~|-)\s*(?P<b>{_YEAR_WORD})(?:까지)?", text):
        first, last = sorted((_year_of(m["a"], today), _year_of(m["b"], today)))
        return date(first, 1, 1), date(last, 12, 31), f"{first}~{last}년", cut(m)
    year_match = re.search(r"(?<!\d)(20\d\d)\s*년?(?!\d)|(?<!\d)(2\d)년|올해|금년|작년|지난\s*해|재작년", text)
    year = today.year
    if year_match:
        word = year_match.group()
        year = (int(year_match[1]) if year_match[1] else 2000 + int(year_match[2]) if year_match[2] else
                today.year - (2 if "재작년" in word else 1 if re.search("작년|지난", word) else 0))
        text = cut(year_match)
    if m := re.search(r"(?<!\d)(\d{1,2})\s*월?\s*(?:부터|에서|~|-)\s*(\d{1,2})\s*월(?:까지|사이)?(?:에)?", text):
        first, last = int(m[1]), int(m[2])
        if not 1 <= first <= last <= 12:
            raise QueryError("월은 1~12월에서 앞 달부터 적어 주세요.")
        return date(year, first, 1), _month_end(year, last), f"{year}년 {first}~{last}월", cut(m)
    if m := re.search(r"(?<!\d)(\d{1,2})\s*월\s*(?:이전|까지|전)(?:에)?", text):
        last = max(1, min(12, int(m[1]) - (0 if "까지" in m.group() else 1)))
        return date(year, 1, 1), _month_end(year, last), f"{year}년 {last}월까지", cut(m)
    if m := re.search(r"(?<!\d)(\d{1,2})\s*월(?:\s*(이후|부터))?(?:에|까지)?|([1-4])\s*분기(?:에)?|(상|하)반기(?:에)?", text):
        if m[1] and not 1 <= int(m[1]) <= 12:
            raise QueryError("월은 1~12월로 적어 주세요.")
        first, last = ((int(m[1]), 12 if m[2] else int(m[1])) if m[1] else
                       (int(m[3]) * 3 - 2, int(m[3]) * 3) if m[3] else (1, 6) if m[4] == "상" else (7, 12))
        label = f"{year}년 {re.sub(r'에$', '', m.group())}"
        return date(year, first, 1), today if m[2] else _month_end(year, last), label, cut(m)
    if year_match:
        after = re.match(r"\s*(?:이후|부터)", text[year_match.start():])
        if after:
            return date(year, 1, 1), today, f"{year}년 이후", text[:year_match.start()] + text[year_match.start() + after.end():]
        return date(year, 1, 1), date(year, 12, 31), f"{year}년", re.sub(r"^\s*에(?=\s)", " ", text)
    return None, None, "", text


def plan_events(question: str, roster: list[Company], coverage: Coverage | None,
                memory: Conversation | None = None) -> EventPlan | None:
    """사건 질문이면 종류·기간·범위를 결정. 아니면 None."""
    groups, label, rest = _read_groups(question)
    kinds = tuple(dict.fromkeys(code for group in groups for code in group))
    if not kinds:
        return _continued(question, roster, coverage, memory)
    named = names_company(question, roster)
    if _MEANING.search(rest) and not named and not _NOUN.search(rest):
        raise QueryError(f"용어 설명은 하지 않고 공시 내용만 찾아 드립니다. {SUPPORTED}")
    if _STATE.search(rest) or (kinds == TREASURY and _HOW_MANY.search(rest)):
        if set(kinds) & set(BONDS) and _LEFT.search(rest):
            # 재무 조회로 넘기면 부채총계를 답하게 됨
            raise QueryError(f"사채의 남은 금액은 자료가 없어 답할 수 없습니다. 발행을 결정한 공시는 물어보실 수 있습니다.\n{SUPPORTED}")
        if named or not _NOUN.search(rest):
            return None  # 잔액·보유 현황은 공시 본문과 표가 답함
        raise QueryError(f"'{(_STATE.search(rest) or _HOW_MANY.search(rest)).group()}'(으)로는 회사를 찾을 수 없습니다. {SUPPORTED}")
    if coverage is None:
        raise QueryError("증자·사채·자사주 공시 자료가 아직 없습니다. scripts/ingestion/collect_corporate_events.py로 받아 적재하세요.")
    fiscal = None if named else _FISCAL.search(rest)
    if fiscal:
        # '2025년 순손실 난 회사'의 연도는 실적 연도
        rest = rest[:fiscal.start()] + " " + rest[fiscal.end():]
    start, end, period, rest = read_period(rest, coverage.end_on)
    if start and (start > coverage.end_on or (end or start) < coverage.start_on):
        raise QueryError(f"증자·사채·자사주 공시는 {coverage.start_on}부터 {coverage.end_on}까지만 있습니다.")
    every = tuple(groups) if len(groups) > 1 and _TOGETHER.search(question) and not named else ()
    base = EventPlan(kinds, label, max(start or coverage.start_on, coverage.start_on), min(end or coverage.end_on, coverage.end_on),
                     period, stated=bool(period), every=every)
    if fund := _FUNDS.search(rest):
        base = replace(base, fund=re.sub(r"\s", "", fund.group()).removesuffix("자금"))
        rest = re.sub(rf"(?:{_FUNDS.pattern})\s*(?:으로|용도\S*|목적\S*)?", " ", rest)
    if method := _METHOD.search(rest):
        word = re.sub(r"\s", "", method.group())
        base = replace(base, method="제3자배정" if "자배정" in word else word)
        rest = _BY_METHOD.sub(" ", rest)
    if form := re.search(r"(유상|무상)\s*감자", question):
        base = replace(base, method=f"{form[1]}감자")
    ordinal = _ORDINAL.search(question)
    if named or (ordinal and memory and memory.shown):
        if named:
            companies = _select_companies(question, roster)
        else:
            number = len(memory.shown) if ordinal["last"] else int(ordinal["num"] or ordinal["num2"] or _ORDINALS[ordinal["word"]])
            if not 1 <= number <= len(memory.shown):
                raise QueryError(f"앞에서 보여드린 회사는 {len(memory.shown)}곳입니다.")
            companies, rest = (memory.shown[number - 1],), _ORDINAL.sub(" ", rest)
        if _ONE.search(rest):
            return None  # 재무 지표를 함께 물은 질문은 재무 조회가 답함
        for company in companies:
            rest = rest.replace(company.corp_name, " ").replace(company.stock_code, " ")
        unread = _leftover(re.sub(r"어디\S*|쓰\S*|썼\S*|자금\S*|사용\S*|몇\s*주\S*", " ", _UNIT_PRICE.sub(" ", _VERBS.sub(" ", rest))))
        notes = (f"질문의 '{unread}'은(는) 반영하지 못했습니다.",) if unread else ()
        return replace(base, companies=companies, notes=notes)

    pointing = bool(_POINTING.search(rest))
    searching = bool(_NOUN.search(rest) or _MARKET.search(rest) or _BIG.search(rest) or _COUNT.search(rest))
    if memory and memory.last and not pointing and not searching:
        if len(memory.last.companies) == 1:
            # '전환사채는?'처럼 앞에서 물은 회사를 이어 묻는 질문
            return replace(base, companies=memory.last.companies)
        if memory.on_list and isinstance(memory.event, EventPlan) and not memory.event.companies:
            # '올해 유상증자한 회사' 다음의 '전환사채는?'은 같은 기간의 새 검색
            past = memory.event
            if not base.stated:
                base = replace(base, start=past.start, end=past.end, period=past.period, stated=True)
            return replace(_market_plan(base, rest, roster, coverage), market=past.market)
        if memory.on_list and memory.pool:
            pointing = True
    if pointing:
        if not (memory and memory.pool):
            raise QueryError("앞에서 찾은 회사가 없습니다. 회사명이나 조건을 적어 주세요.")
        base = replace(base, within=memory.pool)
    return _market_plan(base, rest, roster, coverage)


_AGAIN = re.compile(r"금액|규모|비율|희석|건수|횟수|최신|(?:큰|작은|많은|적은|높은)\s*(?:순|거|것|곳)|배정|공모|\d\s*(?:억|조)|20\d\d|올해|작년|지난|이번|최근|\d+\s*(?:월|분기|개|곳)|반기|코스닥|코스피")


def _continued(question: str, roster: list[Company], coverage: Coverage | None, memory: Conversation | None) -> EventPlan | None:
    """'금액 큰 순으로', '코스닥만', '작년은?'을 앞의 사건 검색에 이어서 해석."""
    past = memory.event if memory else None
    if isinstance(past, EventPlan) and past.companies and memory.last and memory.last.route == "event" and coverage:
        return _same_company(question, roster, coverage, past)
    if not (memory and memory.on_list):
        return None
    if not isinstance(past, EventPlan) or coverage is None or _ONE.search(question) or not _AGAIN.search(question) \
            or names_company(question, roster):
        return None
    start, end, period, rest = read_period(question, coverage.end_on)
    if start and (start > coverage.end_on or (end or start) < coverage.start_on):
        raise QueryError(f"증자·사채·자사주 공시는 {coverage.start_on}부터 {coverage.end_on}까지만 있습니다.")
    # 재무 조건으로 한 번 거른 뒤에는 남은 회사 안에서 찾음
    within = memory.pool if memory.last and memory.last.route == "screen" else past.within
    base = replace(past, screen=None, notes=(), stated=True, within=within)
    if method := _METHOD.search(rest):
        word = re.sub(r"\s", "", method.group())
        base, rest = replace(base, method="제3자배정" if "자배정" in word else word), _BY_METHOD.sub(" ", rest)
    if start:
        base = replace(base, start=max(start, coverage.start_on), end=min(end or coverage.end_on, coverage.end_on), period=period)
    rest = re.sub(r"(?<=\S)만(?=[\s?]|$)", " ", re.sub(r"다시|기준|정렬\S*|그럼|그러면|은\?|는\?", " ", rest))
    plan = _market_plan(replace(base, market="", theme=""), rest, roster, coverage)
    if plan.screen or plan.theme:
        return None
    plan = replace(plan, notes=())
    return replace(plan, market=plan.market or past.market, theme=past.theme, low=plan.low or past.low, high=plan.high or past.high,
                   sort=plan.sort if plan.sort != "recent" or "최신" in question else past.sort,
                   descending=plan.descending if plan.sort != "recent" else past.descending)


def _same_company(question: str, roster: list[Company], coverage: Coverage, past: EventPlan) -> EventPlan | None:
    """회사의 사건을 물은 뒤 '처분은?', '작년에는?', 'SK하이닉스는?'을 이어서 해석."""
    if names_company(question, roster):
        companies = _select_companies(question, roster)
        rest = question
        for company in companies:
            rest = rest.replace(company.corp_name, " ").replace(company.stock_code, " ")
        return replace(past, companies=companies, notes=()) if not _leftover(re.sub(r"그럼|그러면", " ", rest)) else None
    if set(past.kinds) & {*TREASURY} and re.match(r"\s*(?:그럼|그러면)?\s*(?:취득|매입|처분|매각|신탁|산|판)", question):
        kinds, label, _ = read_kinds(f"자사주 {question}")
        return replace(past, kinds=kinds, label=label, notes=())
    start, end, period, rest = read_period(question, coverage.end_on)
    if start is None or _leftover(re.sub(r"그럼|그러면|에는|엔", " ", rest)):
        return None
    if start > coverage.end_on or (end or start) < coverage.start_on:
        raise QueryError(f"증자·사채·자사주 공시는 {coverage.start_on}부터 {coverage.end_on}까지만 있습니다.")
    return replace(past, start=max(start, coverage.start_on), end=min(end or coverage.end_on, coverage.end_on), period=period, notes=())


def _market_plan(base: EventPlan, rest: str, roster: list[Company], coverage: Coverage) -> EventPlan:
    """회사명이 없는 질문의 정렬·조건·범위."""
    text, notes = _POINTING.sub(" ", split_industry(rest)), []
    market = _MARKET.search(text)
    text = _MARKET.sub(" ", text)
    if denied := _NOT_DONE.search(text):
        raise QueryError(f"'{denied.group()}'처럼 공시가 없는 회사를 찾는 질문은 지원하지 않습니다. {SUPPORTED}")
    if _UNIT_PRICE.search(text):
        raise QueryError(f"전환가나 발행가로는 회사를 찾을 수 없습니다. {SUPPORTED}")
    low = high = None
    strict = False
    if times := _TIMES.search(text):
        base = replace(base, times=_NUMBERS.get(times[1]) or int(times[1]))
        text = text[:times.start()] + " " + text[times.end():]
    if (ranged := _RANGE.search(text)) and _amount(ranged["high"])[1] == "원":
        first, unit = _amount(ranged["low"])
        low, high = first if unit else _amount(ranged["low"] + re.sub(r"^[\s\d,.]+", "", ranged["high"]))[0], _amount(ranged["high"])[0]
        text = text[:ranged.start()] + " " + text[ranged.end():]
    elif limit := _LIMIT.search(text):
        value, unit = _amount(limit["num"])
        if unit != "원":
            raise QueryError("금액 조건은 '100억 이상'처럼 단위를 적어 주세요.")
        # 재무 항목에 붙은 금액은 재무 조건
        if not re.search(r"(?:매출|이익|자산|부채|자본|흐름)\S*\s*$", text[:limit.start()]):
            low, high = (value, None) if limit["atleast"] or limit["over"] else (None, value)
            strict = bool(limit["over"] or limit["under"])
            text = text[:limit.start()] + " " + text[limit.end():]
    count = _COUNT.search(text)
    size = max(1, min(MAX_LIMIT, int(count[1] or count[2]))) if count else DEFAULT_LIMIT
    if count:
        text = text[:count.start()] + (" 상위 " if re.search("상위|위|top", count.group(), re.I) else " ") + text[count.end():]
    # 재무 조건이나 순위가 섞였으면 사건이 있는 회사 안에서 재무 검색
    screen = parse_screen(_VERBS.sub(" ", text))
    sort, descending = "recent", True
    theme = ""
    if screen:
        screen = replace(screen, limit=size, limited=bool(count))
        leftover = screen.leftover
        screen = replace(screen, leftover="")
    else:
        for pattern, name in ((_OFTEN, "count"), (_DILUTING, "percent"), (_SMALL, "amount"), (_BIG, "amount")):
            if pattern.search(text):
                sort, descending = name, pattern is not _SMALL
                break
        for pattern in (_OFTEN, _DILUTING, _SMALL, _BIG):
            text = pattern.sub(" ", text)
        leftover = _leftover(re.sub(r"\s(?:순|순서|순서대로|최신|최신순|날짜|차례)(?:으로|대로)?(?=\s|$)", " ", _VERBS.sub(" ", text)))
    if leftover:
        theme = parse_theme(f"{leftover} 회사", roster) or ""
        named = leftover.replace(" ", "") in _same_names(SYNONYM_PATH) or re.search(
            rf"{re.escape(leftover)}\s*(?:관련|업종|업계|분야|테마|회사|기업|업체|종목|주(?![가-힣]))", split_industry(rest))
        if not theme or not named or re.search(r"\d(?!차)|호재|악재|(?:은|는|른|을|를)$", leftover) or _UNKNOWN.search(leftover) or _NEGATED.search(leftover):
            raise QueryError(f"'{leftover}'은(는) 이해하지 못해 답하지 않았습니다.\n{SUPPORTED}")
    if not base.stated:
        # 기간을 말하지 않은 최근순은 3개월, 금액·조건 검색은 1년
        recent = sort == "recent" and not screen and low is None and high is None and not theme and base.within is None and base.times == 1 and not base.every
        start = coverage.end_on - timedelta(days=RECENT_DAYS - 1) if recent else _back(coverage.end_on, 12) + timedelta(days=1)
        base = replace(base, start=max(start, coverage.start_on), period="최근 3개월" if recent else "최근 1년")
        notes.append(f"기간을 적지 않아 {base.period}으로 찾았습니다.")
    if "buyback" in base.kinds and "trust_contract" in base.kinds and "trust_termination" not in base.kinds:
        notes.append("자사주 취득에는 증권사에 맡겨 사는 신탁계약 체결도 넣었습니다.")
    return replace(base, strict=strict, sort=sort, descending=descending, limit=size, low=low, high=high, screen=screen, theme=theme,
                   market=market.lastgroup if market else "", notes=tuple(notes))


def _shares(value: Decimal) -> str:
    return f"{value:,.0f}주"


def describe(event: Event) -> list[str]:
    """사건 하나의 핵심 내용."""
    if "withdrawn" in event.issues:
        return ["금액과 주식 수가 비어 있어 철회·취소된 공시로 보입니다. 원문을 확인하세요."]
    if "list_only" in event.issues:
        return ["계약을 연장한 공시입니다. 계약금액과 기간은 원문에서 확인하세요."]
    kind, parts = event.kind, []
    if event.amount:
        prefix = {"capital_reduction": "자본금 감소 ", "trust_contract": "계약금액 ", "trust_termination": "해지 전 계약금액 "}.get(kind, "")
        parts.append(f"{prefix}{format_won(event.amount)}")
    if kind in ("paid_increase", "mixed_increase", "free_increase"):
        if event.shares:
            ratio = f"(기존 주식의 {event.percent:,.2f}%)" if event.percent is not None else ""
            parts.append(f"새 주식 {_shares(event.shares)}{ratio}")
        if event.amount and event.shares and not event.issues:
            parts.append(f"1주당 약 {event.amount / event.shares:,.0f}원(금액÷주식 수)")
        if kind != "paid_increase" and (rate := event.details.get("nstk_ascnt_ps_ostk") or event.details.get("fric_nstk_ascnt_ps_ostk")):
            parts.append(f"무상 1주당 {rate}주 배정")
    elif kind == "capital_reduction":
        other = event.details.get("cr_rt_estk", "")
        if event.percent is not None:
            parts.insert(0, "보통주 감자 비율 0.01% 미만" if event.percent == 0 else f"보통주 감자 비율 {event.percent.normalize():f}%")
        if other:
            parts.insert(1, f"기타주식 {other}%")
        if event.shares:
            parts.append(f"줄어드는 주식 {_shares(event.shares)}")
    elif kind in BONDS:
        name = {"convertible_bond": "전환가", "warrant_bond": "행사가", "exchangeable_bond": "교환가"}[kind]
        if event.price:
            parts.append(f"{name} {event.price:,.0f}원")
        if event.shares:
            ratio = f"(주식 총수의 {event.percent.normalize():f}%)" if event.percent is not None else ""
            parts.append(f"{name[:-1]} 주식 {_shares(event.shares)}{ratio}")
    elif event.shares:
        parts.append(_shares(event.shares))
    if event.method:
        parts.append(event.method[:60])
    lines = [" · ".join(parts)]
    if event.start_on:
        label = {"capital_reduction": "감자 기준일", "convertible_bond": "전환 청구", "warrant_bond": "행사 기간",
                 "exchangeable_bond": "교환 청구", "trust_contract": "계약 기간", "trust_termination": "해지 전 계약 기간"}.get(kind, "예정 기간")
        lines.append(f"{label}: {event.start_on}" + (f" ~ {event.end_on}" if event.end_on else ""))
    if event.purpose:
        lines.append(f"{'사유' if kind == 'capital_reduction' else '목적'}: {_purpose(event)}")
    if "no_amount" in event.issues:
        lines.append("※ 금액이 적혀 있지 않습니다. 출자전환이나 무상 취득일 수 있으니 원문을 확인하세요.")
    elif event.issues:
        lines.append("※ 공시에 적힌 숫자끼리 맞지 않아 합계와 순위에서는 뺐습니다. 원문을 확인하세요.")
    return lines


def _purpose(event: Event) -> str:
    """자금 용도의 금액은 억·조 단위로 줄임."""
    text = re.sub(r"(?<=자금 )[\d,]+", lambda m: format_won(Decimal(m.group().replace(",", ""))), event.purpose)
    return text[:150]


def _when(event: Event) -> str:
    return (f"{event.decided_on} 결정" if event.decided_on else
            f"{event.first_filed_on} 공시" if event.first_filed_on else f"{event.filed_on} 최종 공시")


def _basis(coverage: Coverage) -> list[str]:
    return [f"- 자료: OpenDART 주요사항보고서 {coverage.start_on}~{coverage.end_on} 처음 공시분. 정정된 공시는 마지막 내용 하나로 셉니다.",
            "- 회사가 결정해 공시한 계획입니다. 실제로 끝났는지, 자금을 목적대로 썼는지는 확인하지 않습니다."]


def _fact(event: Event) -> dict[str, Any]:
    number = lambda value: None if value is None else str(value)  # noqa: E731
    return {"event": event.kind, "corp_code": event.corp_code, "rcept_no": event.rcept_no, "date": str(event.happened_on),
            "amount": number(event.amount), "shares": number(event.shares), "price": number(event.price),
            "percent": number(event.percent), "sources": [_receipt_link(event.rcept_no)]}


def _matches(event: Event, plan: EventPlan) -> bool:
    if plan.method in ("유상감자", "무상감자") and event.kind == "capital_reduction":
        written = f"{event.method} {event.purpose}"
        paid = "유상" in written
        burned = bool(re.search(r"(?:자기\s*주식|자사주).{0,20}소각|이익\s*소각", written))
        return paid if plan.method == "유상감자" else not paid and not burned
    written = re.sub(r"\s", "", event.method)
    if plan.method and plan.method not in written:
        return False
    if plan.method in ("일반공모", "공모") and "실권주" in written:
        return False  # 주주배정 뒤 남은 주식만 공모한 증자
    return not plan.fund or plan.fund in re.sub(r"\s", "", event.purpose)


def answer_company_events(repository: EventRepository, question: str, plan: EventPlan, coverage: Coverage) -> dict[str, Any]:
    """회사명이 정해진 질문. 최근 결정부터 나열."""
    lines: list[str] = []
    facts: list[dict[str, Any]] = []
    links: list[str] = []
    span = f"{plan.start}~{plan.end}"
    found = repository.events(plan.kinds, plan.start, plan.end, [c.corp_code for c in plan.companies])
    for company in plan.companies:
        events = [e for e in found if e.corp_code == company.corp_code and _matches(e, plan)]
        title = f"{company.corp_name}({company.stock_code}) {_title(plan)}"
        withdrawn = [e for e in events if "withdrawn" in e.issues]
        events = [e for e in events if e not in withdrawn]
        if withdrawn:
            lines.append(f"철회·취소된 것으로 보이는 공시 {len(withdrawn)}건은 뺐습니다: "
                         + ", ".join(f"{_when(e)} {BY_CODE[e.kind].name} {_receipt_link(e.rcept_no)}" for e in withdrawn[:3]))
        if not events:
            lines.append(f"{title}: {span}에 결정 공시가 없습니다.\n")
            continue
        lines.append(f"{title} 공시 {len(events)}건 ({span})")
        totals: dict[str, list[Event]] = defaultdict(list)
        for event in events:
            totals[event.kind].append(event)
        if len(events) > 1:
            for code, group in totals.items():
                usable = [e.amount for e in group if e.amount and not e.issues]
                amount = f", 합계 {format_won(sum(usable))}" if usable and code not in ("capital_reduction", "trust_termination") else ""
                if code == "trust_contract" and len(usable) > 1:
                    amount += f"(가장 큰 계약 {format_won(max(usable))}). {TRUST_NOTE}"
                lines.append(f"- {BY_CODE[code].name} {len(group)}건{amount}")
        for number, event in enumerate(events[:DEFAULT_LIMIT], 1):
            link = _receipt_link(event.rcept_no)
            lines += [f"\n{number}. {_when(event)} · {BY_CODE[event.kind].name}", *(f"   {line}" for line in describe(event)), f"   공시: {link}"]
            facts.append(_fact(event))
            links.append(link)
        if len(events) > DEFAULT_LIMIT:
            lines.append(f"\n오래된 {len(events) - DEFAULT_LIMIT}건은 줄였습니다. '2025년'처럼 기간을 적으면 볼 수 있습니다.")
        lines.append("")
    lines += ["기준:", *(f"- {note}" for note in plan.notes), *_basis(coverage), "- 좋고 나쁨은 판단하지 않습니다."]
    return {"question": question, "companies": [vars(c) for c in plan.companies], "facts": facts, "answer": "\n".join(lines),
            "interpreter": "events", "sources": links}


def company_events(repository: EventRepository, plan: EventPlan) -> dict[str, list[Event]]:
    """조건에 맞는 사건을 회사별로 묶음."""
    events = [e for e in repository.events(plan.kinds, plan.start, plan.end, plan.within)
              if _matches(e, plan) and "withdrawn" not in e.issues]
    if plan.market:
        events = [e for e in events if e.details.get("corp_cls") == MARKETS[plan.market][0]]
    grouped: dict[str, list[Event]] = defaultdict(list)
    for event in events:
        grouped[event.corp_code].append(event)
    if plan.low is not None or plan.high is not None:
        def inside(group: list[Event]) -> bool:
            total = _sum(group)
            if plan.strict and total in (plan.low, plan.high):
                return False
            return bool(total) and (plan.low is None or total >= plan.low) and (plan.high is None or total <= plan.high)
        grouped = {code: group for code, group in grouped.items() if inside(group)}
    return {code: group for code, group in grouped.items() if len(group) >= plan.times
            and all({e.kind for e in group} & set(kinds) for kinds in plan.every)}


def _sum(group: list[Event]) -> Decimal:
    """회사별 합계."""
    return sum((e.amount for e in group if e.amount and not e.issues), Decimal(0))


def _title(plan: EventPlan) -> str:
    label = plan.method if plan.method.endswith("감자") else f"{plan.method} {plan.label}".strip()
    return f"{plan.fund}자금 용도의 {label}" if plan.fund else label


def heading(plan: EventPlan) -> str:
    """'최근 1년 전환사채 발행을 결정한 코스닥 회사' 형식의 범위 설명."""
    above, below = ("초과", "미만") if plan.strict else ("이상", "이하")
    limits = [f"{format_won(plan.low)} {above}" if plan.low is not None else "", f"{format_won(plan.high)} {below}" if plan.high is not None else ""]
    limit = f"회사별 합계 {' '.join(filter(None, limits))}" if any(limits) else ""
    words = [plan.period, _title(plan), limit, "모두" if plan.every else "", f"{plan.times}건 이상" if plan.times > 1 else "", "결정을 공시한", MARKETS[plan.market][1] if plan.market else "", "회사"]
    return " ".join(word for word in words if word)


def answer_event_search(repository: EventRepository, question: str, plan: EventPlan, roster: list[Company],
                        coverage: Coverage) -> dict[str, Any]:
    """전체 상장사나 앞의 목록에서 사건이 있는 회사를 찾음."""
    names = {c.corp_code: c for c in roster}
    groups = {code: group for code, group in company_events(repository, plan).items() if code in names}
    scope = f"{plan.scope or '앞에서 찾은'} {len(plan.within)}곳 중 " if plan.within is not None else ""
    if not groups:
        raise QueryError(f"{scope}{heading(plan)}가 없습니다. ({plan.start}~{plan.end})")
    # 주식 수만 있는 무상증자는 금액 순서를 매길 수 없음
    by_shares = plan.sort == "amount" and set(plan.kinds) <= {"free_increase"}
    keys = {
        "recent": lambda g: g[0].happened_on, "count": len,
        "amount": (lambda g: sum((e.shares or 0 for e in g if not e.issues), Decimal(0))) if by_shares else _sum,
        "percent": lambda g: max((e.percent for e in g if e.percent is not None and not e.issues), default=Decimal(0)),
    }
    key = keys[plan.sort]
    ordered = sorted(groups.items(), key=lambda item: item[0])
    ordered.sort(key=lambda item: key(item[1]), reverse=plan.descending)
    skipped = 0
    if plan.sort in ("amount", "percent"):
        usable = [item for item in ordered if key(item[1])]
        skipped, ordered = len(ordered) - len(usable), usable
        if not ordered:
            raise QueryError(f"{scope}{heading(plan)}의 {'비율' if plan.sort == 'percent' else '금액'} 자료가 없어 순서를 매길 수 없습니다.")
    shown = ordered[:plan.limit]
    order = {"recent": "최근 순", "count": "공시 건수 많은 순", "percent": "주식 수 대비 비율 높은 순",
             "amount": f"{'새 주식 수' if by_shares else '회사별 합계 금액'} {'큰' if plan.descending else '작은'} 순"}[plan.sort]
    total = sum(len(g) for g in groups.values())
    lines = [f"{scope}{heading(plan)} {len(groups):,}곳, 공시 {total:,}건 중 {order} {len(shown)}곳 ({plan.start}~{plan.end})"]
    facts: list[dict[str, Any]] = []
    found = []
    for number, (code, group) in enumerate(shown, 1):
        company, event = names[code], group[0]
        market = {"Y": "코스피", "K": "코스닥"}.get(event.details.get("corp_cls", ""), "")
        lines.append(f"\n{number}. {company.corp_name}({company.stock_code}){f' · {market}' if market else ''}")
        if len(group) > 1:
            amount = _sum(group)
            counts = Counter(BY_CODE[e.kind].name for e in group)
            lines.append(f"   {', '.join(f'{name} {n}건' for name, n in counts.items())}"
                         + (f" · 합계 {format_won(amount)}" if amount and len(counts) == 1 else ""))
        if (plan.sort in ("percent", "amount") or plan.low is not None) and len(group) > 1:
            best = (lambda e: e.percent or Decimal(0)) if plan.sort == "percent" else (lambda e: e.amount or Decimal(0))
            event = max((e for e in group if not e.issues), key=best, default=event)
        prefix = "가장 큰 건 " if event is not group[0] else "최근 " if len(group) > 1 else ""
        lines += [f"   {prefix}{_when(event)} · {BY_CODE[event.kind].name}", *(f"   {line}" for line in describe(event)[:3]),
                  f"   공시: {_receipt_link(event.rcept_no)}"]
        facts += [_fact(e) for e in group[:5]]
        found.append(Found(code, company.corp_name, company.stock_code, "core", f"{_when(event)} · {describe(event)[0]}"[:200],
                           _receipt_link(event.rcept_no)))
    lines += ["\n기준:", *(f"- {note}" for note in plan.notes)]
    if plan.sort == "amount" and len(set(plan.kinds)) > 1:
        lines.append("- 여러 종류의 금액을 더해 비교했습니다.")
    if plan.sort == "amount" and any(e.kind in TRUSTS for g in groups.values() for e in g):
        lines.append(f"- {TRUST_NOTE}")
    if skipped:
        lines.append(f"- 금액이나 비율이 비어 있거나 숫자가 맞지 않는 {skipped:,}곳은 순서에서 뺐습니다.")
    lines += [*_basis(coverage), "- 투자 추천이 아니라 공시 내용으로 찾은 결과입니다."]
    return {"question": question, "theme": heading(plan), "companies": [vars(item) for item in found], "found": found,
            "pool": tuple(groups), "matched": len(groups), "facts": facts, "answer": "\n".join(lines),
            "interpreter": "events"}


def event_evidence(groups: dict[str, list[Event]], roster: list[Company]) -> dict[str, Found]:
    """재무 순위 답변에 붙일 회사별 최근 사건."""
    names = {c.corp_code: c for c in roster}
    return {code: Found(code, names[code].corp_name, names[code].stock_code, "core",
                        f"{_when(group[0])} {BY_CODE[group[0].kind].name} · {describe(group[0])[0]}"[:200],
                        _receipt_link(group[0].rcept_no))
            for code, group in groups.items() if code in names}
