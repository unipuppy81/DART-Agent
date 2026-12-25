"""전체 상장사에서 순위와 조건으로 회사 찾기. 규칙으로만 해석하고 모르는 말은 거부."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from dart_agent.agent.company_discovery import MARGIN_NOTE, Found, format_won, parse_theme, sector_pattern, split_industry
from dart_agent.agent.conversation_memory import Conversation
from dart_agent.agent.financial_query import METRIC_NAMES, Company, QueryError, _receipt_link, _subject_particle
from dart_agent.agent.free_cash_flow import FORMULA, METRIC as FCF, NAME as FCF_NAME, mentions_fcf
from dart_agent.agent.quarterly import mentions_quarter
from dart_agent.agent.question_router import names_company
from dart_agent.agent.screening_index import RATIOS, Entry, load_index, select_entries

PERIOD_PATH = Path("configs/fiscal_periods.json")
# 주제 순위에서 관련 여부를 확인하는 최대 회사 수
MAX_CHECKS = 60
DEFAULT_LIMIT = 10
MAX_LIMIT = 50
# 매출이 아주 작으면 비율과 증가율이 튀어 순위에서 제외
MIN_REVENUE = Decimal(10**10)
# 매출액이 없는 금융회사는 자산으로 규모를 판단
MIN_ASSETS = Decimal(10**11)
NAMES = {**METRIC_NAMES, FCF: FCF_NAME, "debt_ratio": "부채비율", "current_ratio": "유동비율",
         "roe": "자기자본이익률(ROE)", "roa": "총자산이익률(ROA)", "eps": "주당순이익(EPS)"}
# 매출액이 없으면 구할 수 없는 항목
_REVENUE_BASED = frozenset({"revenue", "operating_margin", "net_margin", FCF})
FORMULAS = {
    "operating_margin": "영업이익률 = 영업이익 / 매출액", "net_margin": "순이익률 = 당기순이익 / 매출액",
    "debt_ratio": "부채비율 = 부채총계 / 자본총계", "current_ratio": "유동비율 = 유동자산 / 유동부채",
    "roe": "ROE = 당기순이익 / 기말 자본총계 (비지배지분 포함)", "roa": "ROA = 당기순이익 / 기말 자산총계",
    "eps": "EPS는 보고서의 기본주당순이익", FCF: FORMULA,
}
# 긴 표현부터 검사
_WORDS = (
    ("operating_margin", r"매출\s*대비\s*영업\s*이익|(?:매출\s*액?\s*)?영업\s*이익\s*률|영업\s*마진(?:율)?|(?<!순)(?<!자본)(?<!자산)이익\s*률|수익성|마진율?"),
    ("net_margin", r"매출\s*대비\s*(?:당기\s*)?순\s*이익|(?:매출\s*액?\s*)?순\s*이익\s*률"),
    ("roe", r"ROE|자기\s*자본\s*(?:순)?이익\s*률"),
    ("roa", r"ROA|총\s*자산\s*(?:순)?이익\s*률"),
    ("eps", r"EPS|주당\s*(?:순)?\s*이익"),
    ("debt_ratio", r"부채\s*비율|빚"),
    ("current_ratio", r"유동\s*비율"),
    (FCF, r"잉여\s*현금(?:\s*흐름)?|FCF"),
    ("operating_cash_flow", r"영업\s*(?:활동)?(?:으로\s*인한)?\s*현금\s*흐름"),
    ("investing_cash_flow", r"투자\s*(?:활동)?(?:으로\s*인한)?\s*현금\s*흐름"),
    ("financing_cash_flow", r"재무\s*(?:활동)?(?:으로\s*인한)?\s*현금\s*흐름"),
    ("operating_profit", r"영업\s*(?:이익|손익)|(?<![가-힣]\s)(?<![가-힣])이익"),
    ("net_income", r"(?:당기\s*)?순\s*이익"),
    ("total_liabilities", r"(?:총\s*부채|부채\s*총계|부채)(?:\s*규모)?"),
    ("total_equity", r"(?:총\s*자본|자본\s*총계|자기\s*자본|자본)(?:\s*규모)?"),
    ("total_assets", r"(?:총\s*자산|자산\s*총계|자산)(?:\s*규모)?"),
    ("revenue", r"매출\s*(?:액|규모)?"),
)
_METRIC = "|".join(f"(?P<m{i}>{pattern})" for i, (_, pattern) in enumerate(_WORDS))
_ONE = re.compile(rf"(?:{_METRIC})", re.I)
# 이름이 비슷한 다른 항목
_OTHER = re.compile(
    r"매출\s*(?:원가|총\s*이익|채권)|자본금|잉여금|유동\s*(?:자산|부채)|시가\s*총액|시총|배당|직원|연봉|급여|"
    r"(?<![A-Za-z])(?:PER|PBR|PSR|BPS|EBITDA|EV)(?![A-Za-z])|거래량|자본\s*잠식|무차입|빚\s*(?:이)?\s*없는|(?<!주)주가|시세|외국인|기관|연구\s*개발비|수주", re.I)

_JOSA = r"(?:이|가(?!장)|은|는|도|을|를|의|으로|로)?"
_MINUS = r"[-−△]?"
_DIGITS = r"\d[\d,]*(?:\.\d+)?\s*"
_AMOUNT = rf"(?:(?:{_DIGITS}(?:천\s*억|백\s*억|조|억|천\s*만|백\s*만|만)\s*)+(?:{_DIGITS})?|{_DIGITS})원?"
_NUMBER = rf"{_MINUS}\s*(?:\d[\d,]*(?:\.\d+)?\s*(?:%|퍼센트|프로|배)|{_AMOUNT})"
_ATLEAST, _OVER = r"이상", r"초과|넘(?:는|게|은|긴|기는|으면|고)|보다\s*(?:크|큰|높|많)\S*|웃도는"
_ATMOST, _UNDER = r"이하|안\s*넘(?:는|게)|(?:를|을)?\s*(?:넘|초과하)지\s*않는", r"미만|안\s*되는|못\s*(?:되|미치)는|보다\s*(?:작|낮|적)\S*|밑도는|아래|밑(?:인|의)?"
_OP = rf"(?P<atleast>{_ATLEAST})|(?P<atmost>{_ATMOST})|(?P<over>{_OVER})|(?P<under>{_UNDER})"
_UP = r"늘(?:어난|은|었|어|고)|증가|성장|오른|올라간|개선|좋아진|커진"
_DOWN = r"줄(?:어든|은|었|어|고)|감소|떨어진|내린|하락|나빠진|역성장|작아진"
_VERB_END = r"(?:하고|하면서|했고|했으면서|했|한|하는|된|되고|된\s*데|고|으면서|면서|으며|며|던|다)?"
_THAN = r"(?:(?:작년|전년|지난\s*해|직전\s*(?:연도|년도|해)|20\d\d\s*년?)\s*(?:보다|대비|에\s*비해)?\s*)"

_RANGE = re.compile(rf"(?P<low>{_NUMBER})\s*(?:에서|부터|~|-|이상|초과)\s*(?P<high>{_NUMBER})\s*(?P<end>사이|까지|이하|미만)?(?:인|의)?")
_LIMIT = re.compile(rf"(?P<num>{_NUMBER})\s*{_JOSA}\s*(?:{_OP})\s*(?:이면서|이고|이며|인|의|으로|로|고)?")
_GROW = re.compile(rf"(?P<up>{_UP}){_VERB_END}|(?P<down>{_DOWN}){_VERB_END}")
_GROW_BY = re.compile(
    rf"(?P<num>{_NUMBER})\s*{_JOSA}\s*(?:(?:{_OP})\s*(?:으로|로|씩)?)?\s*(?:(?P<up>{_UP}){_VERB_END}|(?P<down>{_DOWN}){_VERB_END})")
_RATE = r"(?:증가|성장|증감|감소)\s*[률율]"
_STREAK = re.compile(
    rf"(?:최근\s*)?(?P<n>[2-9]|\d\d|두|세|네|다섯)\s*(?:개\s*년|개년|년|해)\s*(?:간|동안)?\s*(?:연속|내리|계속|연달아)(?:으로|해서)?\s*"
    rf"(?:{_METRIC})?\s*{_JOSA}\s*(?:(?P<up>{_UP}){_VERB_END}|(?P<down>{_DOWN}){_VERB_END}|(?P<black>흑자)|(?P<red>적자))(?:인|를|를\s*낸|낸|이고|이면서|였던)?")
_TURN = re.compile(r"(?:적자\s*(?:였|이었|에서|이)?\s*(?:다가)?\s*)?(?P<black>흑자)(?:로)?\s*(?:전환|돌아선|바뀐)(?:에|을|를)?\s*(?:성공)?(?:한|된|하고)?|"
                   r"(?:흑자\s*(?:였|이었|에서|이)?\s*(?:다가)?\s*)?(?P<red>적자)(?:로)?\s*(?:전환|돌아선|바뀐)(?:한|된|하고)?")
_SIGN = re.compile(r"(?P<black>흑자|플러스)|(?P<red>적자|마이너스)")
_NOT = re.compile(r"\s*(?:가|이|는)?\s*(?:아닌|아니고|아니면서|아니며|없는)")
_SIGN_END = re.compile(r"\s*(?:를|을)?\s*(?:인|이고|이면서|이며|내는|낸|난|나는|보는|본|기록한|상태인?)?")
_MOST = r"(?:가장|제일|많이|크게|빨리|빠르게|빠른|급격히|잘)"
_SORT = re.compile(
    rf"{_JOSA}\s*(?:{_MOST}\s*)*(?:(?P<high>(?:많이|잘)\s*(?:낸|내는|번|버는|올린|거둔|남긴)|높은|높아|높게|많은|많이|큰|크게|좋은|상위|빠른|잘\s*나오는|내림차순)|(?P<low>낮은|낮아|적은|작은|하위|안\s*좋은|나쁜|오름차순))"
    r"\s*(?:순위|순서대로|순서|순으로|순)?|\s*(?:기준\s*)?(?:순위|랭킹|순으로|순서대로|순서|순|top|톱|탑|1\s*위|(?=\d{1,2}\s*위))", re.I)
_RANKED = re.compile(r"(?P<high>상위|top|톱|탑|가장\s*(?:큰|높은|많은)|1\s*위)|(?P<low>하위|꼴찌|오름차순)", re.I)
_COUNT = re.compile(
    r"(?:top|톱|탑|상위|하위)\s*(\d{1,3})(?![\d,.]|\s*(?:%|퍼센트|프로|[~-]))\s*(?:개사?|곳|위|군데|종목|사)?|(?<![\d.~-])(\d{1,3})\s*(?:개(?!\s*년|월)사?|곳|군데|종목|위)(?:만|까지)?", re.I)
_YEAR = re.compile(r"(?<!\d)(20\d\d)\s*(?:년도|년)?(?!\d)")
_MARKET = re.compile(r"(?P<KOSPI>코스피|유가\s*증권|KOSPI)|(?P<KOSDAQ>코스닥|KOSDAQ)", re.I)
_NOUN = re.compile(r"회사|기업|업체|종목|상장사|곳(?![가-힣]{2})|데(?=\s|\?|$|는|가|를|만)|전체|코스피|코스닥|KOSPI|KOSDAQ|상장", re.I)
_POINTING = re.compile(
    r"(?<![가-힣\d])(?<!\d )(?:이|그|저|위|얘|걔|쟤)\s*(?:중|가운데|회사|기업|업체|종목|곳|들|네)|여기(?:서|에서)|거기(?:서|에서)?|방금|이것|그것|앞에서|둘\s*중|셋\s*중")
_EARN = re.compile(r"돈\S{0,2}\s*(?:을\s*)?(?:가장|제일)?\s*(?:잘|많이)\s*(?:버는|번|벌고\s*있는)")
_FILLER = re.compile(
    r"상장(?:사|된|한|회사|기업)?|회사|기업|업체|종목|곳|전체|모든|모두|전부|국내|한국|우리나라|시장|중에(?:서)?|가운데|"
    r"알려\S*|보여\S*|찾아\S*|골라\S*|뽑아\S*|정렬\S*|나열\S*|추려\S*|말해\S*|궁금\S*|부탁\S*|"
    r"뭐\S*|무엇\S*|어디\S*|어느|어떤|누구\S*|누가|몇|있어\S*|있나\S*|있는\S*|있을까\S*|해\s*줘\S*|해줘\S*|줘\S*|주세요|"
    r"순위|랭킹|목록|리스트|명단|그리고|이면서|동시에|조건|만족\S*|해당\S*|기준(?:으로)?|연간|"
    r"올해|작년|지난\s*해|최근|연결|별도|재무제표|개별|좀|또|및|이랑|그럼|그러면|이번엔|이번에는|혹시|"
    r"여기서|거기서|거기|방금|앞에서|찾은|이들|그들|얘네|걔네|높은|많은|순으로|순서로|순|까지|이상적|1\s*위|"
    r"만|들|중|데|개|인|은|는|이|가|을|를|의|도|와|과|로|고|야|요|에서|에|한|된|그|저|위|다|년도|년")

# 조건을 읽고 남은 순서 표현
_ORDER_WORD = re.compile(r"(?P<low>하위|꼴찌|낮은|적은|작은)|상위|(?<![A-Za-z])top|톱|탑|1\s*위|많이\s*(?:난|낸)|많은|큰|높은|순위|랭킹|(?<![가-힣])순(?:으로|서\S*)?(?![가-힣])", re.I)
# 부채는 줄어야 좋은 항목
_DEBT = r"(?:부채\s*비율|부채\s*총계|총\s*부채|부채|빚)"
_JUDGED = re.compile(r"개선|좋아진|나빠진|좋은|나쁜")
# 상위 몇 곳을 먼저 고른 뒤 다시 거르는 질문
_NESTED = re.compile(r"(?:(?:상위|하위|top|톱|탑)\s*\d+\s*(?:개사?|곳|위|종목)?|\d+\s*위\s*(?:안|이내|까지)\S*(?:\s*드는)?)\s*(?:상장)?(?:회사|기업|업체|종목|곳)?\s*(?:들)?\s*(?:중|가운데|에서|안에서)(?:에서|에)?\s*(?P<rest>.+)", re.I)
# 검색할 수 없는 속성과 상태
_UNKNOWN = re.compile(
    r"상장|거래\s*정지|우선주|외국계|지속|유지|예상|기대|전망|규모|폭|실패|탈출|벗어|확대|축소|안정|꾸준|우량|저평가|고평가|(?<![가-힣])안(?![가-힣])|"
    r"서울|여의도|강남|판교|부산|대구|인천|광주|대전|울산|세종|경기|강원|충청|충북|충남|전라|전북|전남|경상|경북|경남|제주|"
    r"(?<!관련)(?<!유명)(?:한|된|난|큰|던|았던|었던|되는)$")
_EITHER = re.compile(r"또는|혹은|이거나|거나|(?<=[가-힣])이나\s")
# 조건을 뒤집거나 제외하는 말
_NEGATED = re.compile(r"아닌|아니|않|말고|빼고|제외|없는|못|밖|외에|평균|보다")
# 숫자나 손실을 말로 적은 표현
_SPOKEN = ((r"(?<![\d가-힣])만\s*원", "10000원"), (r"(?<![\d가-힣.])천\s*억", "1000억"), (r"(?<![\d가-힣.])백\s*억", "100억"),
           (r"(?<![가-힣])두\s*배", "2배"), (r"(?<![가-힣])세\s*배", "3배"), (r"(?<![가-힣])네\s*배", "4배"),
           (r"(?<![가-힣])다섯\s*배", "5배"), (r"(?<![가-힣])열\s*(?=개|곳|군데)", "10"), (r"(?<![가-힣])다섯\s*(?=개|곳|군데)", "5"),
           (r"(?<![가-힣])세\s*(?=개(?!\s*년)|곳|군데)", "3"))
_UNITS = {"조": 10**12, "천억": 10**11, "백억": 10**10, "억": 10**8, "천만": 10**7, "백만": 10**6, "만": 10**4, "": 1}
_COUNTS = {"두": 2, "세": 3, "네": 4, "다섯": 5}


@dataclass(frozen=True)
class Condition:
    """회사 하나를 거르는 조건."""

    metric: str
    kind: str  # value, growth, turn, streak
    op: str = "gt"
    number: Decimal = Decimal(0)


@dataclass(frozen=True)
class Screen:
    """질문에서 읽은 순위와 조건."""

    conditions: tuple[Condition, ...]
    sort: str = ""
    by_growth: bool = False
    descending: bool = True
    limit: int = DEFAULT_LIMIT
    limited: bool = False
    market: str = ""
    year: int = 2025
    basis: str = ""
    notes: tuple[str, ...] = ()
    leftover: str = ""
    noun: bool = False
    pointing: bool = False
    # 증감률이 아닌 늘거나 줄어든 금액 순
    by_change: bool = False


def _metric_of(match: re.Match[str]) -> str:
    return next(code for i, (code, _) in enumerate(_WORDS) if match.group(f"m{i}"))


def is_percent(metric: str) -> bool:
    return metric in RATIOS


def _amount(text: str) -> tuple[Decimal, str]:
    """'1조 5000억'을 값으로 변환. 단위는 %, 배, 원, 없음."""
    plain = re.sub(r"[\s,]", "", text)
    sign = -1 if re.match(r"[-−△]", plain) else 1
    plain = plain.lstrip("-−△")
    if re.search(r"[조억]\d[\d.]*$", plain):
        raise QueryError(f"'{text.strip()}'의 뒷자리 단위를 알 수 없습니다. '1조 5000억'처럼 적어 주세요.")
    ratio = re.fullmatch(r"(\d+(?:\.\d+)?)(%|퍼센트|프로|배)", plain)
    if ratio:
        return sign * Decimal(ratio[1]), "배" if ratio[2] == "배" else "%"
    parts = re.findall(r"(\d+(?:\.\d+)?)(조|천억|백억|억|천만|백만|만)?", plain)
    total = sum((Decimal(n) * _UNITS[u] for n, u in parts), Decimal(0))
    return sign * total, "원" if plain.endswith("원") or any(u for _, u in parts) else ""


def _checked(metric: str, text: str, *, growth: bool = False) -> Decimal:
    """지표와 맞지 않는 단위는 거부."""
    value, unit = _amount(text)
    name = NAMES[metric]
    if growth:
        if unit == "배" and not is_percent(metric):
            return (value - 1) * 100
        if unit != "%":
            raise QueryError(f"{name} 증가 폭은 %나 배로 적어 주세요. 예: 매출이 10% 이상 늘어난 회사")
        return value
    if is_percent(metric):
        if unit in ("원", "배"):
            raise QueryError(f"{name} 조건은 %로 적어 주세요.")
        if not unit and metric in ("debt_ratio", "current_ratio") and value < 10:
            raise QueryError(f"{name} 조건은 %로 적어 주세요. 0.5배는 50%입니다.")
        return value
    if unit in ("%", "배"):
        raise QueryError(f"{name} 조건은 금액으로 적어 주세요. 예: {name} 1000억 이상")
    if not unit and metric != "eps":
        raise QueryError(f"{name} 조건에 억이나 조 같은 단위를 적어 주세요.")
    return value


def _op(match: re.Match[str]) -> str:
    return next(code for code, name in (("ge", "atleast"), ("le", "atmost"), ("gt", "over"), ("lt", "under"))
                if match.group(name))


class _Reader:
    """읽은 부분을 지워 가며 해석하고 남은 말을 확인."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.conditions: list[Condition] = []
        self.sort = ""
        self.by_growth = False
        self.descending = True
        self.notes: list[str] = []

    def cut(self, start: int, end: int) -> None:
        self.text = self.text[:start] + " " + self.text[end:]

    def streaks(self, year: int) -> None:
        while match := _STREAK.search(self.text):
            count = _COUNTS.get(match["n"]) or int(match["n"])
            if count > 3:
                raise QueryError(f"{year}년 사업보고서에는 3개 연도 금액만 있어 {count}년 연속은 확인할 수 없습니다. "
                                 "3년 연속까지 물어보실 수 있습니다.")
            signed = match["black"] or match["red"]
            named = [i for i in range(len(_WORDS)) if match.group(f"m{i}")]
            start = match.start()
            if named:
                metrics = [_WORDS[named[0]][0]]
            else:
                # '매출이 3년 연속 늘어난'처럼 지표가 앞에 온 경우
                metrics, start = self._before(start)
            if not metrics:
                metrics = ["net_income" if signed else "revenue"]
                if not signed:
                    self.notes.append("무엇이 늘었는지 적지 않아 매출액으로 찾았습니다.")
            for metric in metrics:
                if signed:
                    self.conditions.append(Condition(metric, "streak_sign", "gt" if match["black"] else "lt", Decimal(count)))
                else:
                    self.conditions.append(Condition(metric, "streak", "gt" if match["up"] else "lt", Decimal(count)))
            if not signed and count == 3:
                self.notes.append("3개 연도 금액만 있어 '3년 연속'은 두 번의 증감으로 확인했습니다.")
            self.cut(start, match.end())

    def _before(self, end: int) -> tuple[list[str], int]:
        """바로 앞에 이어 적은 지표들과 시작 위치."""
        metrics: list[str] = []
        start = end
        found = [m for m in _ONE.finditer(self.text[:end])]
        for match in reversed(found):
            gap = self.text[match.end():start]
            if not re.fullmatch(rf"\s*(?:{_JOSA}|과|와|하고|이랑|랑|및|,|·|모두|둘\s*다|함께|같이|\s)*", gap):
                break
            metrics.insert(0, _metric_of(match))
            start = match.start()
        return metrics, start

    def signs(self) -> None:
        for pattern, kind in ((_TURN, "turn"), (_SIGN, "value")):
            while match := pattern.search(self.text):
                metrics, start = self._before(match.start())
                if not metrics:
                    metrics = ["net_income"]
                    self.notes.append(f"{'흑자·적자는' if kind == 'value' else '흑자·적자 전환은'} 당기순이익으로 판단했습니다.")
                op = "gt" if match["black"] else "lt"
                end = match.end()
                denied = _NOT.match(self.text[end:]) if kind == "value" else None
                if denied:
                    op, end = {"gt": "le", "lt": "ge"}[op], end + denied.end()
                self.conditions += [Condition(m, kind, op) for m in metrics]
                if kind == "value" and not denied:
                    end += _SIGN_END.match(self.text[end:]).end()
                self.cut(start, end)

    def metrics(self) -> None:
        """지표마다 뒤에 붙은 조건이나 순서를 읽음."""
        position = 0
        while match := _ONE.search(self.text, position):
            group, end = [match], match.end()
            # '매출과 영업이익이 모두' 묶음
            while joined := re.match(r"\s*(?:과|와|하고|이랑|랑|및|,|·)\s*", self.text[end:]):
                following = _ONE.match(self.text, end + joined.end())
                if not following:
                    break
                group.append(following)
                end = following.end()
            codes = list(dict.fromkeys(_metric_of(m) for m in group))
            tail = self.text[end:]
            rate = re.match(rf"\s*{_RATE}", tail)
            if rate:
                tail = tail[rate.end():]
                end += rate.end()
            falling = bool(rate and "감소" in rate.group())
            if len(codes) > 1 and {"debt_ratio", "total_liabilities"} & set(codes) and _JUDGED.search(tail[:20]):
                raise QueryError("부채는 줄어야 좋은 항목이라 함께 묶으면 뜻이 분명하지 않습니다. '늘어난', '줄어든', '낮은'처럼 "
                                 "항목마다 나누어 적어 주세요.")
            lead = re.match(rf"\s*{_JOSA}\s*(?:모두|둘\s*다|함께|같이|다)?\s*(?:{_THAN})?\s*", tail)
            body, offset = tail[lead.end():], end + lead.end()
            used = self._condition(codes, body, bool(rate), falling)
            if used:
                # '1000억 이상이고 전년보다 늘어난'처럼 지표를 다시 적지 않은 증감
                more = re.match(rf"\s*(?:이고|이면서|이며|고|면서)?\s*(?:{_THAN})?\s*", body[used:])
                start = used + more.end()
                if _GROW.match(body, start) or _GROW_BY.match(body, start):
                    used = start + self._condition(codes, body[start:], False, False)
                self.cut(match.start(), offset + used)
                position = 0
                continue
            most = re.match(rf"(?:{_MOST}\s*)+", body)
            grown = _GROW.match(body, most.end()) if most else None
            order = _SORT.match(tail)
            if grown:
                if len(codes) == 1 or re.search(r"가장|제일", most.group()):
                    self._sorted(codes, True, bool(grown["up"]))
                self.conditions += [Condition(m, "growth", "gt" if grown["up"] else "lt") for m in codes]
                self.cut(match.start(), offset + grown.end())
                position = 0
            elif order and order.group().strip():
                low = bool(order["low"])
                self._sorted(codes, bool(rate), low if falling else not low)
                if falling and low:
                    self.conditions.append(Condition(codes[0], "growth", "lt"))
                self.cut(match.start(), end + order.end())
                position = 0
            elif rate:
                self._sorted(codes, True, not falling)
                self.cut(match.start(), end)
                position = 0
            else:
                position = end

    def _condition(self, codes: list[str], body: str, rate: bool, falling: bool) -> int:
        """지표 바로 뒤의 조건. 읽은 길이를 반환."""
        ranged, limited = _RANGE.match(body), _LIMIT.match(body)
        # '100% 이상 3종목'은 범위가 아님
        if ranged and re.search(r"이상|초과", ranged.group()[len(ranged["low"]):ranged.start("high")]) and ranged["end"] not in ("이하", "미만"):
            ranged = None
        by, grown = _GROW_BY.match(body), _GROW.match(body)
        sign = -1 if falling else 1
        if ranged and not (by and by.end() > ranged.end()):
            low_text = ranged["low"]
            # '100~200억'처럼 앞 숫자의 단위를 생략한 표현
            if not _amount(low_text)[1]:
                low_text += re.sub(r"^[\s\d,.△−-]+", "", ranged["high"])
            for metric in codes:
                low, high = _checked(metric, low_text, growth=rate), _checked(metric, ranged["high"], growth=rate)
                if low > high:
                    raise QueryError(f"{NAMES[metric]} 범위의 앞 숫자가 뒤 숫자보다 큽니다. 두 숫자에 단위를 모두 적어 주세요.")
                kind, under = "growth" if rate else "value", ranged["end"] == "미만"
                self.conditions += (
                    [Condition(metric, kind, "gt" if under else "ge", -high), Condition(metric, kind, "le", -low)]
                    if falling else
                    [Condition(metric, kind, "ge", low), Condition(metric, kind, "lt" if under else "le", high)])
            return ranged.end()
        if by:
            if re.search(r"(?:이상|이하|미만|초과|아래|밑)\s*(?:으로|로)", by.group()):
                raise QueryError("넘어선 수준인지 변한 폭인지 분명하지 않습니다. '부채비율 100% 이하이고 부채비율 줄어든 회사'나 "
                                 "'매출이 10% 이상 늘어난 회사'처럼 적어 주세요.")
            op = _op(by) if any(by[k] for k in ("atleast", "atmost", "over", "under")) else "ge"
            for metric in codes:
                if by["down"] and _amount(by["num"])[1] == "배":
                    raise QueryError("줄어든 폭은 %로 적어 주세요. 예: 매출이 50% 이상 줄어든 회사")
                value = _checked(metric, by["num"], growth=True)
                if value < 0 and by["up"]:
                    raise QueryError(f"{NAMES[metric]}이(가) 늘어난 폭인지 줄어든 폭인지 분명하지 않습니다.")
                value = abs(value)
                if by["down"]:
                    # 'N% 이상 줄어든'은 증가율 -N% 이하
                    flipped = {"ge": "le", "gt": "lt", "le": "ge", "lt": "gt"}[op]
                    self.conditions.append(Condition(metric, "growth", flipped, -value))
                    if op in ("le", "lt"):
                        self.conditions.append(Condition(metric, "growth", "lt"))
                else:
                    self.conditions.append(Condition(metric, "growth", op, value))
                    if op in ("le", "lt"):
                        self.conditions.append(Condition(metric, "growth", "gt"))
            return by.end()
        if limited:
            for metric in codes:
                value = _checked(metric, limited["num"], growth=rate) * sign
                op = _op(limited)
                if falling:
                    op = {"ge": "le", "gt": "lt", "le": "ge", "lt": "gt"}[op]
                self.conditions.append(Condition(metric, "growth" if rate else "value", op, value))
                if falling and op in ("ge", "gt"):
                    # '감소율 10% 이하'는 줄어든 회사 중에서 찾음
                    self.conditions.append(Condition(metric, "growth", "lt"))
            return limited.end()
        if grown and not rate:
            self.conditions += [Condition(m, "growth", "gt" if grown["up"] else "lt") for m in codes]
            return grown.end()
        return 0

    def _sorted(self, metrics: list[str], growth: bool, descending: bool) -> None:
        order = (metrics[0], growth, descending)
        if len(metrics) > 1 or (self.sort and (self.sort, self.by_growth, self.descending) != order):
            raise QueryError("순서는 하나만 정할 수 있습니다. 한 항목으로 정렬하고, 다른 항목은 '부채비율 100% 이하'처럼 "
                             "조건으로 적어 주세요.")
        self.sort, self.by_growth, self.descending = order

    def order_by_condition(self, rest: str) -> str:
        """'적자 많은 회사', '매출 늘어난 순'처럼 조건에 쓴 지표로 정렬."""
        signal = _ORDER_WORD.search(rest)
        if self.sort or not signal:
            return rest
        basis = {(c.metric, c.kind in ("growth", "streak")) for c in self.conditions}
        if len(basis) != 1:
            raise QueryError("무엇의 순서인지 분명하지 않습니다. '영업이익 큰 순'처럼 정렬할 항목을 적어 주세요.")
        condition, (metric, growth) = self.conditions[0], next(iter(basis))
        smaller = condition.op in ("lt", "le") and (growth or not condition.number)
        self._sorted([metric], growth, smaller == bool(signal["low"]))
        return re.sub(rf"{_JOSA}\s*(?:{_MOST}\s*)*(?:{_ORDER_WORD.pattern})", " ", re.sub(r"많이\s*(?:난|낸)", " ", rest), flags=re.I)


_LISTED_WHEN = re.compile(r"(?:최근|올해|작년|지난\s*해|신규|새로|20\d\d\s*년?\s*에?)\s*(?:에\s*)?(?:신규\s*)?상장|비상장")


def _normalized(text: str) -> str:
    """줄임말, 제외 표현, 부채의 좋고 나쁨을 읽을 수 있는 말로 변환."""
    for pattern, plain in _REWRITE:
        text = pattern.sub(plain, text)
    return text


_REWRITE = tuple((re.compile(pattern, re.I), plain) for pattern, plain in (
    (r"((?:작년|전년|지난\s*해)\s*(?:보다|에\s*비해))\s*(?:높은|많은|큰|높아진|많아진)", r"\1 늘어난"),
    (r"((?:작년|전년|지난\s*해)\s*(?:보다|에\s*비해))\s*(?:낮은|적은|작은|낮아진|적어진)", r"\1 줄어든"),
    (r"영업익", "영업이익"), (r"영업\s*(적자|흑자)", r"영업이익 \1"), (r"(?<![가-힣])순익", "순이익"), (r"이익\s*율", "이익률"), (r"(?<![가-힣])젤(?![가-힣])", "제일"),
    (r"백\s*(?:프로|퍼센트)", "100%"), (r"(?:탑|톱)\s*텐", "상위 10개"),
    (r"(?:적자|손실)\s*(?:인\s*|난\s*|기업|회사|나는\s*곳|\s)*(?:은|는|을|를)?\s*(?:빼고|제외하고|제외한|제외|말고)", "적자가 아닌 "),
    (r"코스피\s*(?:회사|기업|종목)?\s*(?:은|는|를)?\s*(?:빼고|제외하고|제외한|제외|말고)(?:\s*코스닥)?", "코스닥 "),
    (r"코스닥\s*(?:회사|기업|종목)?\s*(?:은|는|을)?\s*(?:빼고|제외하고|제외한|제외|말고)(?:\s*코스피)?", "코스피 "),
    (r"(적자|흑자)\s*(?:규모|폭|액|금액)(?:이|가|의)?(?=\s*(?:가장|제일)?\s*(?:큰|많은|작은|적은|상위|하위|순))", r"\1 "),
    (rf"({_DEBT}\s*{_JOSA}\s*(?:{_MOST}\s*)*(?:{_THAN})?(?:{_NUMBER}\s*(?:이상|넘게)?\s*)?)(?:개선(?:된|한|되고)?|좋아진)", r"\1줄어든"),
    (rf"({_DEBT}\s*{_JOSA}\s*(?:{_MOST}\s*)*(?:{_THAN})?(?:{_NUMBER}\s*(?:이상|넘게)?\s*)?)(?:나빠진|악화된)", r"\1늘어난"),
    (rf"({_DEBT}\s*{_JOSA}\s*(?:{_MOST}\s*)*)(?:안\s*좋은|나쁜)", r"\1높은"),
    (rf"({_DEBT}\s*{_JOSA}\s*(?:{_MOST}\s*)*)좋은", r"\1낮은"),
))


def parse_screen(question: str, year: int = 2025) -> Screen | None:
    """순위나 조건이 있는 질문의 해석. 없으면 None."""
    text = _OTHER.sub(lambda m: f" 〈{re.sub(r'\s', '', m.group())}〉 ", question.strip())
    text = re.sub(rf"({_RATE})\s*(?:이|가)?\s*마이너스(?:인)?", r"\1 0% 미만", text)
    text = re.sub(rf"({_RATE})\s*(?:이|가)?\s*플러스(?:인)?", r"\1 0% 초과", text)
    text = re.sub(r"영업\s*손실", "영업이익 적자", text)
    text = re.sub(r"(?:당기\s*)?순\s*손실", "당기순이익 적자", text)
    for pattern, number in _SPOKEN:
        text = re.sub(pattern, number, text)
    text = _normalized(text)
    nested = _NESTED.search(text)
    if nested and _leftover(_COUNT.sub(" ", nested["rest"])) + "".join(m.group() for m in _MARKET.finditer(nested["rest"])):
        raise QueryError("상위 몇 곳을 먼저 고른 뒤 그 안에서 다시 찾는 질문은 한 번에 답하지 못합니다. "
                         "먼저 순위를 묻고, 이어서 '그중 적자인 곳'처럼 물어보세요.")
    if _LISTED_WHEN.search(text):
        raise QueryError("상장한 시기로는 회사를 찾을 수 없습니다. " + SUPPORTED)
    noun, pointing = bool(_NOUN.search(text)), bool(_POINTING.search(text))
    reader = _Reader(text)
    if earn := _EARN.search(reader.text):
        reader._sorted(["operating_profit"], False, True)
        reader.notes.append("'돈을 많이 버는'은 영업이익으로 찾았습니다.")
        reader.cut(earn.start(), earn.end())
    reader.streaks(year)
    # 비교 상대가 아닌 연도는 조회할 사업연도
    years = [m for m in _YEAR.finditer(reader.text)
             if not re.match(r"\s*(?:보다|대비|에\s*비해)", reader.text[m.end():])]
    asked = {int(m[1]) for m in years}
    compared = {int(m[1]) for m in _YEAR.finditer(reader.text)} - asked
    if compared - {(min(asked) if asked else year) - 1}:
        raise QueryError("증감은 바로 전년과만 비교합니다. 여러 해는 '매출이 3년 연속 늘어난 회사'처럼 물어보세요.")
    # '작년보다 매출이 늘어난'처럼 비교 시점이 앞에 온 표현
    reader.text = re.sub(r"(?:작년|전년|지난\s*해|직전\s*(?:연도|년도|해)|20\d\d\s*년?)\s*(?:보다|대비|에\s*비해)", " ", reader.text)
    if len(asked) > 1:
        raise QueryError("순위와 조건 검색은 한 번에 한 사업연도만 지원합니다.")
    for match in reversed(years):
        reader.cut(match.start(), match.end())
    count = _COUNT.search(reader.text)
    limit = int(count[1] or count[2]) if count else DEFAULT_LIMIT
    ranked = _RANKED.search(reader.text)
    if count:
        # '상위 20개'의 상위와 '3위'는 순서로 남겨 둠
        within = ranked and count.start() <= ranked.start() < count.end()
        kept = f" {ranked.group()} " if within else " 상위 " if "위" in count.group() else " "
        reader.text = reader.text[:count.start()] + kept + reader.text[count.end():]
    reader.signs()
    reader.metrics()
    rest = reader.text
    if ranked and not reader.sort:
        leftover_metric = _ONE.search(rest)
        if leftover_metric:
            reader._sorted([_metric_of(leftover_metric)], False, not ranked["low"])
            rest = rest[:leftover_metric.start()] + " " + rest[leftover_metric.end():]
    if not reader.sort and not reader.conditions:
        return None
    rest = reader.order_by_condition(rest)
    if _EITHER.search(rest):
        raise QueryError("'또는'으로 묶은 조건은 지원하지 않습니다. 모두 만족하는 회사만 찾을 수 있으니 나누어 물어보세요.")
    if limit > MAX_LIMIT:
        reader.notes.append(f"한 번에 최대 {MAX_LIMIT}곳까지 보여드립니다.")
    markets = {m.lastgroup for m in _MARKET.finditer(rest)}
    rest = _MARKET.sub(" ", _RANKED.sub(" ", rest))
    # 이미 읽은 지표를 다시 적은 것은 무시
    known = {c.metric for c in reader.conditions} | {reader.sort}
    rest = _ONE.sub(lambda m: " " if _metric_of(m) in known else m.group(), rest)
    basis = "OFS" if re.search(r"별도|개별", question) else "CFS" if "연결" in question else ""
    if "올해" in question and year not in asked:
        reader.notes.append(f"올해 연간 실적은 아직 없어 가장 최근인 {year}년으로 찾았습니다.")
    if re.search(r"국내\s*매출", question):
        reader.notes.append("국내에서 번 매출이 아니라 국내 상장사의 전체 매출입니다.")
    if re.search(r"(?<![가-힣]\s)(?<![가-힣])이익(?!\s*률)", text):
        reader.notes.append("'이익'은 영업이익으로 찾았습니다.")
    return Screen(tuple(dict.fromkeys(reader.conditions)), reader.sort, reader.by_growth, reader.descending,
                  max(1, min(MAX_LIMIT, limit)), bool(count), markets.pop() if len(markets) == 1 else "",
                  next(iter(asked), year), basis, tuple(dict.fromkeys(reader.notes)), _leftover(rest), noun, pointing)


def _leftover(text: str) -> str:
    """이해하지 못하고 남은 말."""
    words = []
    # 조사로만 보이지만 뜻이 있는 말
    text = re.sub(r"(?<![가-힣])(인도|개인|도로|중고)(?=\s|$)", r"〈\1〉", text)
    for word in re.findall(r"〈[^〉]+〉|[가-힣A-Za-z0-9%]+", text):
        if word.startswith("〈"):
            words.append(word[1:-1])
        elif len(re.sub(r"[^가-힣A-Za-z0-9%]", "", _FILLER.sub("", word))) >= 1 and not _FILLER.fullmatch(word):
            words.append(word)
    return " ".join(words)


SUPPORTED = ("매출·이익·자산·부채·현금흐름, 영업이익률, 순이익률, 부채비율, 유동비율, ROE, ROA, EPS로 찾을 수 있습니다.\n"
             "예: 영업이익 상위 20개 회사 / 부채비율 100% 이하이고 매출 늘어난 코스닥 회사")


def reject_leftover(screen: Screen) -> None:
    """읽지 못한 조건을 빼고 답하지 않음."""
    if screen.leftover:
        raise QueryError(
            f"'{screen.leftover}'은(는) 순위나 조건으로 찾을 수 없어 답하지 않았습니다.\n"
            f"{SUPPORTED}")


@lru_cache(maxsize=2)
def _periods(path: Path) -> dict[str, dict[str, Any]]:
    """12월이 아닌 결산월과 12개월이 안 되는 사업연도."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError:
        return {}


def _short(entry: Entry, first: int, last: int) -> bool:
    """비교할 연도 중 12개월이 안 되는 해가 있는지 확인."""
    years = _periods(PERIOD_PATH).get("short_years", {}).get(entry.corp_code, {}).get("years", {})
    return any(str(y) in years for y in range(first, last + 1))


def _growth(entry: Entry, metric: str, year: int) -> Decimal | None:
    """전년 대비 증가율. 비율 지표는 %p 차이."""
    before, after = entry.get(metric, year - 1), entry.get(metric, year)
    if before is None or after is None or _short(entry, year - 1, year):
        return None
    if is_percent(metric):
        return after - before
    if before <= 0 or after < 0:
        return None
    return (after - before) / before * 100


_COMPARE: dict[str, Callable[[Decimal, Decimal], bool]] = {
    "ge": lambda a, b: a >= b, "gt": lambda a, b: a > b, "le": lambda a, b: a <= b, "lt": lambda a, b: a < b}


def _passes(entry: Entry, condition: Condition, year: int) -> bool | None:
    """조건 충족 여부. 자료가 없으면 None."""
    metric, compare = condition.metric, _COMPARE[condition.op]
    if condition.kind == "value":
        value = entry.get(metric, year)
        return None if value is None else compare(value, condition.number)
    if condition.kind == "growth" and condition.number:
        rate = _growth(entry, metric, year)
        before, after = entry.get(metric, year - 1), entry.get(metric, year)
        if rate is None and before and after and before > 0 > after and not _short(entry, year - 1, year):
            # 적자로 돌아선 회사는 100% 넘게 감소
            rate = (after - before) / before * 100
        return None if rate is None else compare(rate, condition.number)
    span = 2 if condition.kind in ("growth", "turn") else int(condition.number)
    values = [entry.get(metric, y) for y in range(year - span + 1, year + 1)]
    if None in values or _short(entry, year - span + 1, year):
        return None
    if condition.kind == "turn":
        return values[0] < 0 < values[1] if condition.op == "gt" else values[1] < 0 < values[0]
    if condition.kind == "streak_sign":
        return all(compare(v, Decimal(0)) for v in values)
    return all(compare(after, before) for before, after in zip(values, values[1:]))


def value_text(metric: str, value: Decimal) -> str:
    if is_percent(metric):
        return f"{value:,.2f}%"
    return f"{value:,.0f}원" if metric == "eps" else format_won(value)


def describe(condition: Condition, year: int) -> str:
    """조건을 사람이 읽는 말로."""
    name, op = NAMES[condition.metric], {"ge": "이상", "gt": "초과", "le": "이하", "lt": "미만"}[condition.op]
    up = condition.op in ("gt", "ge")
    if condition.kind == "turn":
        return f"{name} {'흑자' if up else '적자'}전환({year - 1}→{year}년)"
    if condition.kind == "streak":
        return f"{name} {condition.number}년 연속 {'증가' if up else '감소'}"
    if condition.kind == "streak_sign":
        return f"{name} {condition.number}년 연속 {'흑자' if up else '적자'}"
    if condition.kind == "growth":
        if not condition.number:
            return f"{name}{_subject_particle(re.sub(r'\(.*', '', name))} {year - 1}년보다 {'늘어남' if up else '줄어듦'}"
        unit = "%p" if is_percent(condition.metric) else "%"
        return f"{name} 전년 대비 증가율 {condition.number.normalize():f}{unit} {op}"
    if not condition.number:
        if condition.metric in ("net_income", "operating_profit"):
            return f"{name} {'흑자' if up else '적자'}{' 또는 0' if condition.op in ('ge', 'le') else ''}"
        return f"{name} 0 {op}"
    limit = (f"{condition.number.normalize():f}%" if is_percent(condition.metric)
             else value_text(condition.metric, condition.number))
    return f"{name} {limit} {op}"


def _line(entry: Entry, metric: str, year: int, growth: bool, span: int = 2) -> str:
    """지표 값. 증감을 물었으면 이전 연도 값과 함께."""
    value = entry.get(metric, year)
    if value is None:
        return f"{NAMES[metric]} 자료 없음"
    before = entry.get(metric, year - 1) if growth else None
    if before is None:
        return f"{NAMES[metric]} {value_text(metric, value)}"
    rate = _growth(entry, metric, year)
    if rate is None:
        change = ("흑자전환" if before < 0 < value else "적자전환" if value < 0 < before
                  else "적자 지속" if before < 0 and value < 0 else "증가율 계산 불가")
    else:
        change = f"{rate:+,.2f}{'%p' if is_percent(metric) else '%'}"
    series = [entry.get(metric, y) for y in range(year - span + 1, year + 1)]
    return f"{NAMES[metric]} {' → '.join(value_text(metric, v) for v in series if v is not None)} ({change})"


def _large(entry: Entry, year: int) -> bool:
    """비율 순위에 넣을 만한 규모인지 확인."""
    if entry.financial:
        return (entry.get("total_assets", year) or 0) >= MIN_ASSETS
    return (entry.get("revenue", year) or 0) >= MIN_REVENUE


def _cautions(entry: Entry, sort: str, screen: Screen) -> list[str]:
    """순위를 오해하기 쉬운 회사의 주의 문구."""
    year, notes = screen.year, []
    net, operating, revenue = (entry.get(m, year) for m in ("net_income", "operating_profit", "revenue"))
    if (sort in ("net_margin", "roe", "roa", "eps") or (sort == "net_income" and screen.by_growth)) \
            and net and net > 0 and operating is not None and net > 2 * max(operating, Decimal(0)):
        notes.append("순이익이 영업이익보다 훨씬 큽니다. 자산 매각이나 중단영업 같은 일회성 이익일 수 있습니다.")
    if screen.by_growth and not is_percent(sort) and sort != "revenue":
        before, base = entry.get(sort, year - 1), entry.get("revenue", year - 1)
        if before and base and 0 < before < base / 100 and sort != "eps":
            notes.append(f"{year - 1}년 금액이 매출의 1%도 안 되어 증가율이 크게 나왔습니다.")
    return notes


def _fact(entry: Entry, metric: str, year: int) -> dict[str, Any]:
    value = entry.get(metric, year)
    base = {"corp_code": entry.corp_code, "stock_code": entry.stock_code, "metric_code": metric}
    if value is None:
        return {**base, "available": False, "reason": "해당 지표 없음"}
    return {**base, "available": True, "value": str(value), "unit": "%" if is_percent(metric) else "KRW",
            "financial_basis": entry.basis, "sources": [_receipt_link(entry.rcept_no)], "rcept_no": entry.rcept_no,
            "source_sha256": entry.source_sha256}


def answer_screen(repository: Any, question: str, screen: Screen, roster: list[Company], *,
                  as_of: str = "20261221", year: int = 2025, data_dir: Path = Path("data"),
                  within: tuple[str, ...] | None = None, theme: str = "",
                  evidence: dict[str, Found] | None = None, label: str = "",
                  pick: Callable[[str], Found | None] | None = None) -> dict[str, Any]:
    """조건에 맞는 회사를 골라 정렬. within을 주면 앞에서 찾은 회사 안에서만 검색.

    pick을 주면 within은 후보이고, 정렬한 순서대로 관련 여부를 확인해 필요한 수만큼 채움.
    """
    if mentions_quarter(question):
        raise QueryError("순위와 조건 검색은 연간 자료만 지원합니다. 분기 금액은 회사명을 적어 물어보세요.")
    reject_leftover(screen)
    if not year - 2 <= screen.year <= year:
        raise QueryError(f"순위와 조건 검색은 {year - 2}~{year}년만 지원합니다.")
    grown = screen.by_growth or screen.by_change or any(c.kind != "value" for c in screen.conditions)
    needs = max([2 if grown else 1, *(int(c.number) for c in screen.conditions if c.kind.startswith("streak"))])
    if screen.year - needs + 1 < year - 2:
        raise QueryError(f"{year - 2}년보다 이전 자료가 없어 {screen.year}년 증감을 계산할 수 없습니다.")

    base = datetime.strptime(as_of, "%Y%m%d").date()
    listed = {c.corp_code for c in roster}
    passed = repository.passed_sources(base, year)
    entries = [e for e in select_entries(load_index(data_dir), passed, screen.basis) if e.corp_code in listed]
    total = len(listed)
    if within is not None:
        entries, total = [e for e in entries if e.corp_code in within], len(within)
        missing = total - len(entries)
    elif screen.market:
        # 시장 정보는 검증을 통과한 회사에만 있어 제외 수를 따로 세지 않음
        entries = [e for e in entries if e.market == screen.market]
        total = len(entries)
    if within is not None and screen.market:
        entries = [e for e in entries if e.market == screen.market]
    pool = len(entries)

    matched, unknown, without = [], 0, 0
    for entry in entries:
        results = [_passes(entry, c, screen.year) for c in screen.conditions]
        if False in results:
            continue
        if None in results:
            if entry.financial and any(r is None and c.metric in _REVENUE_BASED for r, c in zip(results, screen.conditions)):
                without += 1
            else:
                unknown += 1
        else:
            matched.append(entry)
    sort = screen.sort or (screen.conditions[0].metric if len(screen.conditions) == 1
                           and screen.conditions[0].kind == "value" and screen.conditions[0].number else "revenue")
    if sort == "revenue" and not screen.sort and matched and sum(e.financial for e in matched) * 2 > len(matched):
        sort = "total_assets"  # 은행·보험처럼 대부분 매출액이 없는 목록
    descending = screen.descending if screen.sort else not (sort not in ("revenue", "total_assets") and screen.conditions[0].op in ("le", "lt"))

    def key(entry: Entry) -> Decimal | None:
        if screen.by_change:
            before, after = entry.get(sort, screen.year - 1), entry.get(sort, screen.year)
            return None if before is None or after is None or _short(entry, screen.year - 1, screen.year) else after - before
        return _growth(entry, sort, screen.year) if screen.by_growth else entry.get(sort, screen.year)

    ratio = screen.sort and (screen.by_growth or is_percent(sort))
    small = 0
    if ratio and (within is None or pick) and not any(c.metric == "revenue" and c.kind == "value" for c in screen.conditions):
        span = (screen.year - 1, screen.year) if screen.by_growth else (screen.year,)
        large = [e for e in matched if all(_large(e, y) for y in span)]
        small, matched = len(matched) - len(large), large
    ranked = [e for e in matched if key(e) is not None]
    unranked = [e for e in matched if key(e) is None]
    ranked.sort(key=lambda e: (-key(e) if descending else key(e), e.corp_code))
    # 순서를 말하지 않았으면 매출액이 없는 금융회사도 조건에 맞는 회사로 뒤에 표시
    tail = [e for e in unranked if e.financial and not screen.sort]
    tail.sort(key=lambda e: (-(e.get("total_assets", screen.year) or 0), e.corp_code))
    ranked += tail
    no_revenue = sum(e.financial for e in unranked) if sort in _REVENUE_BASED else 0
    no_value = len(unranked) - (no_revenue or len(tail))
    conditions = ", ".join(describe(c, screen.year) for c in screen.conditions)
    if not ranked:
        raise QueryError(f"{f'조건({conditions})에 맞는' if conditions else '순위를 매길 수 있는'} 회사가 없습니다.")
    shown = ranked[:screen.limit]
    evidence, checked = dict(evidence or {}), 0
    if pick:
        shown = []
        for entry in ranked[:MAX_CHECKS]:
            checked += 1
            if known := pick(entry.corp_code):
                evidence[entry.corp_code] = known
                shown.append(entry)
                if len(shown) == screen.limit:
                    break
        if not shown:
            raise QueryError(f"'{theme}' 사업을 하면서 조건에 맞는 회사를 찾지 못했습니다. 다른 말로 물어보세요.")

    # 순서와 조건에 쓴 지표를 먼저, 매출은 규모 참고용으로 표시
    display = dict.fromkeys([sort, *(c.metric for c in screen.conditions), "revenue"])
    changing = {c.metric for c in screen.conditions if c.kind != "value"} | (
        {sort} if screen.by_growth or screen.by_change else set())
    size = ("높은", "낮은") if screen.by_growth or is_percent(sort) else ("큰", "작은")
    order = f"{NAMES[sort]}{' 증가율' if screen.by_growth else ''} {size[0] if descending else size[1]} 순"
    if screen.by_change:
        order = f"{NAMES[sort]} {'늘어난' if descending else '줄어든'} 금액 큰 순"
    markets = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}
    scope = (f"'{theme}' 관련 {markets.get(screen.market, '')}{' ' if screen.market else ''}회사" if pick else f"{label} {total}곳" if label else f"'{theme}' 관련 회사 {total}곳" if theme else f"앞에서 찾은 {total}곳") if within is not None else (
        f"{markets.get(screen.market, '전체')} 상장사")
    lines = [f"{scope} 중 {order} {len(shown)}곳 ({screen.year}년)"]
    if conditions:
        lines.append(f"조건: {conditions}" + ("" if pick else f" → 맞는 회사 {len(ranked):,}곳"))
    spans = {c.metric: int(c.number) for c in screen.conditions if c.kind.startswith("streak")}
    facts: list[dict[str, Any]] = []
    found = []
    for number, entry in enumerate(shown, 1):
        link = _receipt_link(entry.rcept_no)
        shows = [m for m in display if not (entry.financial and m in _REVENUE_BASED)]
        if entry.financial and "total_assets" not in shows:
            shows.append("total_assets")
        parts = [_line(entry, m, screen.year, m in changing, spans.get(m, 2)) for m in shows]
        tag = "연결" if entry.basis == "CFS" else "별도"
        ended = _periods(PERIOD_PATH).get("year_end", {}).get(entry.corp_code)
        if ended:
            tag += f", {screen.year}년은 {int(ended['year_end'][5:])}월 결산"
        known = evidence.get(entry.corp_code)
        related = " · 장비·소재 등 관련" if pick and known.relation == "supplier" else ""
        lines += [f"\n{number}. {entry.corp_name}({entry.stock_code}) · {markets.get(entry.market, entry.market)}{related}",
                  f"   {' · '.join(parts)} ({tag})"]
        lines += [f"   ※ {note}" for note in _cautions(entry, sort, screen)]
        margin = entry.get("operating_margin", screen.year) if "operating_margin" in display else None
        if margin is not None and margin > 100:
            lines.append(f"   ※ {MARGIN_NOTE}")
        if known and known.evidence:
            lines.append(f"   {'공시 내용' if label else '근거'}: {known.evidence[:200]}")
        lines.append(f"   공시: {link}")
        facts += [_fact(entry, m, screen.year) for m in shows]
        found.append(known or Found(entry.corp_code, entry.corp_name, entry.stock_code, "core", "", link))

    lines.append("\n기준:")
    lines += [f"- {note}" for note in screen.notes]
    lines += [f"- {FORMULAS[m]}" for m in display if m in FORMULAS]
    if ratio and small:
        lines.append(f"- 매출 100억 원 미만(금융회사는 자산 1,000억 원 미만) {small:,}곳은 비율이 크게 튀어 순위에서 뺐습니다. "
                     "'매출 10억 이상'처럼 매출 조건을 적으면 그 기준을 씁니다.")
    if unknown + no_value:
        why = "이전 값이 0 이하이거나 사업연도가 12개월이 안 되어 " if grown else ""
        lines.append(f"- 필요한 값이 없거나 {why}계산할 수 없는 {unknown + no_value:,}곳은 뺐습니다.")
    if {"debt_ratio", "roe"} & set(display):
        eroded = [e.corp_name for e in entries if (e.get("total_equity", screen.year) or 1) <= 0]
        if eroded:
            lines.append(f"- 자본총계가 0 이하(완전 자본잠식)라 비율을 계산할 수 없는 {len(eroded)}곳은 뺐습니다: {', '.join(eroded[:10])}")
    if sort == "debt_ratio" and descending:
        lines.append("- 은행과 증권사는 업종 특성상 부채비율이 높습니다.")
    if tail:
        lines.append(f"- 매출액 항목이 없는 금융회사 {len(tail):,}곳은 매출순을 매길 수 없어 뒤에 자산순으로 두었습니다.")
    if without:
        lines.append(f"- 은행·보험·증권사 등 {without:,}곳은 매출액 항목이 없어 조건을 확인할 수 없습니다.")
    if no_revenue and not tail:
        lines.append(f"- 은행·보험·증권사 등 {no_revenue:,}곳은 {'매출액 항목이 없어' if sort != FCF else '예금과 대출이 섞여'} 이 순위에서 뺐습니다.")
    if "operating_cash_flow" in display and any(e.financial for e in shown):
        lines.append("- 금융회사의 영업활동현금흐름에는 예금과 대출의 증감이 들어 있습니다.")
    if within is None:
        reason = {"CFS": "연결 자료가 없거나 검증을", "OFS": "별도 자료가 검증을"}.get(screen.basis, "검증을")
        excluded = f" {reason} 통과하지 못한 {total - pool:,}곳은 빠져 있습니다." if total > pool else ""
        lines.append(f"- 검증을 통과한 {markets.get(screen.market, '')}{' ' if screen.market else ''}{pool:,}곳에서 찾았습니다.{excluded}")
    elif pick:
        lines.append(f"- 사업 설명에서 주제를 다루는 회사를 이 순서대로 {checked:,}곳 확인해 관련 있는 {len(shown):,}곳을 골랐습니다. "
                     "사업 설명에서 이 주제를 조금만 다룬 회사는 뺐습니다.")
        if len(shown) < screen.limit and len(ranked) > checked:
            lines.append(f"- 확인하지 않은 회사가 {len(ranked) - checked:,}곳 더 있습니다.")
    elif missing:
        lines.append(f"- 검증된 자료가 없는 {missing:,}곳은 뺐습니다.")
    if within is not None and screen.market and not pick:
        lines.append(f"- {markets[screen.market]} 회사 {pool:,}곳만 찾았습니다.")
    lines.append("- 연결 재무제표를 쓰고, 연결이 없는 회사만 별도를 씁니다." if not screen.basis else
                 f"- {'연결' if screen.basis == 'CFS' else '별도'} 재무제표만 썼습니다.")
    if grown or screen.year < year:
        lines.append(f"- {year}년 이전 금액은 {year}년 사업보고서에 함께 실린 값입니다.")
    if theme:
        lines.append("- 회사 이름에 업종이 드러나는 곳만 골랐습니다." if sector_pattern(theme) else
                     "- 관련 회사를 모두 찾은 목록이 아닙니다. 관련 여부는 로컬 LLM이 공시 문장을 읽고 판단했습니다.")
    elif within is not None and not label:
        lines.append("- 전체 상장사에서 찾으려면 질문에 '전체 상장사'를 적어 주세요.")
    lines.append("- 투자 추천이 아니라 공시 수치로 찾은 결과입니다.")
    return {
        "question": question, "as_of": as_of, "year": screen.year, "theme": theme or conditions or order,
        "companies": [vars(item) for item in found], "found": found,
        # 순위만 물었으면 보여준 회사가 다음 질문의 대상
        "pool": tuple(e.corp_code for e in shown) if pick else tuple(e.corp_code for e in ranked) if conditions else (
            within if within is not None and not screen.limited else tuple(e.corp_code for e in shown)), "matched": len(shown if pick else ranked),
        "facts": facts, "answer": "\n".join(lines), "interpreter": "screening", "screen": screen, "within": None if pick else within,
    }


_COMPANY_RATIO = {"debt_ratio", "current_ratio", "roe", "roa", "eps"}
_NOT_LOOKUP = re.compile(r"이유|왜|원인|배경|때문|까닭|어떻게(?!\s*(?:됐|되었|변했|달라졌|바뀌었))|방법|분석|평가해|진단|점검|종합|예측|전망|내년|라고\s*(?:답|말)|업종|업계|평균")


def company_ratios(question: str) -> tuple[str, ...]:
    """재무지표 조회가 지원하지 않는 비율이 든 질문의 항목. 해당 없으면 빈 값."""
    if _NOT_LOOKUP.search(question):
        return ()
    codes = dict.fromkeys(_metric_of(m) for m in _ONE.finditer(_OTHER.sub(" ", question)) if m.group() != "빚")
    return tuple(codes) if _COMPANY_RATIO & set(codes) else ()


def mixed_metrics(question: str) -> tuple[str, ...]:
    """잉여현금흐름과 다른 항목을 함께 물은 연간 질문의 항목. 해당 없으면 빈 값."""
    if not mentions_fcf(question) or mentions_quarter(question) or _NOT_LOOKUP.search(question):
        return ()
    codes = tuple(dict.fromkeys(_metric_of(m) for m in _ONE.finditer(_OTHER.sub(" ", question)) if m.group() != "빚"))
    return codes if len(codes) > 1 else ()


def _blank(entry: Entry, metric: str, year: int) -> str:
    """비율을 보여줄 수 없는 이유."""
    if entry.financial and metric in _REVENUE_BASED:
        return "해당 없음(매출액 항목을 쓰지 않는 금융회사)"
    if metric in ("debt_ratio", "roe") and (entry.get("total_equity", year) or 1) <= 0:
        return "계산 불가(자본총계가 0 이하)"
    if metric == "eps" and (part := entry.get("eps_continuing", year)) is not None:
        return f"합계 없음(계속영업 {part:,.0f}원)"
    return "자료 없음"


def answer_company_ratios(repository: Any, question: str, companies: tuple[Company, ...], metrics: tuple[str, ...], *,
                          as_of: str = "20261221", year: int = 2025, data_dir: Path = Path("data")) -> dict[str, Any]:
    """회사명이 정해진 비율 질문. 3개 연도 값을 함께 표시."""
    title = "재무비율" if all(is_percent(m) or m == "eps" for m in metrics) else "재무 수치"
    if mentions_quarter(question):
        raise QueryError("부채비율, 유동비율, ROE, ROA, EPS는 연간만 지원합니다.")
    if scope := re.search(r"자회사|계열사|종속\s*회사|해외|부문", question):
        raise QueryError(f"{scope.group()}의 재무비율은 자료가 없어 답할 수 없습니다. 회사 전체 기준만 지원합니다.")
    asked = {int(y) for y in _YEAR.findall(question)}
    if asked - set(range(year - 2, year + 1)):
        raise QueryError(f"{', '.join(NAMES[m] for m in metrics)} 조회는 {year - 2}~{year}년만 지원합니다.")
    basis = "OFS" if "별도" in question else "CFS" if "연결" in question else ""
    passed = repository.passed_sources(datetime.strptime(as_of, "%Y%m%d").date(), year)
    chosen = {e.corp_code: e for e in select_entries(load_index(data_dir), passed, basis)}
    years = sorted(asked) if asked else list(range(year - 2, year + 1))
    lines = [f"{years[0]}~{years[-1]}년 {title}" if len(years) > 1 else f"{years[0]}년 {title}"]
    facts: list[dict[str, Any]] = []
    links = []
    for company in companies:
        lines.append(f"\n{company.corp_name}({company.stock_code})")
        entry = chosen.get(company.corp_code)
        if entry is None:
            lines.append("- 조회 불가 (검증을 통과한 자료 없음)")
            facts += [{"corp_code": company.corp_code, "stock_code": company.stock_code, "metric_code": m,
                       "available": False, "reason": "검증을 통과한 자료 없음"} for m in metrics]
            continue
        for metric in metrics:
            values = {y: entry.get(metric, y) for y in years}
            text = " → ".join(f"{y}년 {_blank(entry, metric, y) if v is None else value_text(metric, v)}" for y, v in values.items())
            lines.append(f"- {NAMES[metric]}: {text}"
                         f"{' (연결)' if entry.basis == 'CFS' else ' (별도)'}")
            facts.append(_fact(entry, metric, years[-1]))
        links.append(_receipt_link(entry.rcept_no))
    same = len({chosen[c.corp_code].basis for c in companies if c.corp_code in chosen}) == 1
    if len(companies) > 1 and not same:
        lines.append("\n연결과 별도가 섞여 회사끼리 순서를 매기지 않았습니다.")
    if len(companies) > 1 and same and re.search(r"높|낮|크|큰|작|많|적|비교|어디|어느|누가|순위", question):
        lower = bool(re.search(r"낮|작은|적은|적어|작아", question))
        for number, metric in enumerate(metrics):
            known = [(c.corp_name, chosen[c.corp_code].get(metric, years[-1])) for c in companies if c.corp_code in chosen]
            if len(known) < len(companies) or any(v is None for _, v in known):
                continue
            known.sort(key=lambda item: item[1], reverse=not lower)
            size = ("낮은" if lower else "높은") if is_percent(metric) or metric == "eps" else ("작은" if lower else "큰")
            lines.append(("" if number else "\n") + f"{years[-1]}년 {NAMES[metric]} {size} 순: "
                         + ", ".join(f"{name} {value_text(metric, v)}" for name, v in known))
    if skipped := list(dict.fromkeys(m.group() for m in _OTHER.finditer(question))):
        lines.append(f"\n{', '.join(skipped)}은(는) 비율과 함께 답하지 못해 뺐습니다. 따로 물어보세요.")
    if links:
        lines += ["\n출처 (OpenDART 사업보고서):", *(f"- {link}" for link in dict.fromkeys(links))]
    lines.append("\n기준: " + ". ".join(FORMULAS[m] for m in metrics if m in FORMULAS) + ".")
    if years[0] < year:
        lines.append(f"{year}년 이전 값은 {year}년 사업보고서에 함께 실린 금액으로 계산했습니다.")
    return {"question": question, "as_of": as_of, "year": years[-1], "financial_basis": basis or "CFS",
            "companies": [vars(c) for c in companies], "facts": facts, "answer": "\n".join(lines),
            "interpreter": "company_ratios"}


@dataclass(frozen=True)
class Plan:
    """순위·조건 검색을 할 범위."""

    screen: Screen
    theme: str = ""
    within: tuple[str, ...] | None = None


_GLOBAL = re.compile(r"전체|상장|코스피|코스닥|KOSPI|KOSDAQ|찾아|골라|뽑아", re.I)
_LISTING = re.compile(r"(?:상위|하위|순위|랭킹|높은|낮은|많은|많이|적은|큰|작은|좋은|찾아|골라|뽑아|저평가|top)", re.I)


def _theme_of(question: str, screen: Screen, roster: list[Company]) -> str:
    """조건 말고 남은 말이 회사 앞에 적힌 주제인지 확인."""
    leftover = re.sub(r"(?<=[가-힣\w]{2})(?<!지)주$", "", screen.leftover)
    if sector_pattern(leftover):
        return leftover
    words = r"\s*".join(map(re.escape, leftover.split()))
    if (_OTHER.search(leftover) or _UNKNOWN.search(screen.leftover) or _NEGATED.search(leftover)
            or re.search(rf"(?<!\d)\d+(?!\d|차)|{_UP}|{_DOWN}|{_THAN}", leftover)) or not re.search(
            rf"{words}\s*(?:관련|업종|업계|분야|산업|테마|섹터)?\s*(?:상장)?(?:주(?![가-힣])|회사|기업|업체|종목|곳)", question):
        return ""
    return parse_theme(f"{leftover} 회사", roster) or ""


# 시장만 바꿔 다시 보여 달라는 말
_SWITCH = re.compile(r"기준|으로|로|에서|다시|만|쪽|버전|바꿔\S*|바꾸\S*|보여\S*|알려\S*|부탁\S*|골라\S*|뽑아\S*|찾아\S*|해\s*줘\S*|해\s*봐\S*|하면|해|줘|봐|좀|"
                     r"그럼|그러면|이번엔|이번에는|어때|어떻게|돼|되|는|은|도|요")


def _again(memory: Conversation) -> str:
    """앞 목록이 주제로 찾은 것이면 그 주제. 다시 찾을 때 사용."""
    return memory.theme if memory.theme and not memory.screened and memory.within is None else ""


def _switched(question: str, memory: Conversation | None, year: int) -> Plan | None:
    """'코스피 기준으로 해줘'처럼 시장만 바꾼 말을 앞 목록에 이어서 해석."""
    if not (memory and memory.on_list) or memory.event is not None or _ONE.search(question):
        return None
    markets = {m.lastgroup for m in _MARKET.finditer(question)}
    if len(markets) != 1 or _leftover(_SWITCH.sub(" ", _MARKET.sub(" ", _POINTING.sub(" ", question)))):
        return None
    base = replace(memory.screen or Screen((), year=year), market=markets.pop())
    if theme := _again(memory):
        return Plan(base, theme)
    if _POINTING.search(question) or re.search(r"만(?=\s|\?|$)", question):
        return Plan(replace(base, limited=False, limit=DEFAULT_LIMIT), within=memory.pool)
    return Plan(base, within=memory.within)


def _narrowed(question: str, roster: list[Company], memory: Conversation | None, year: int) -> Plan | None:
    """'그중 코스닥만', '그중 은행만'처럼 앞 목록을 시장이나 금융 업종으로 줄임."""
    if not (memory and memory.pool and (memory.on_list or _POINTING.search(question))):
        return None
    only = re.search(r"(\S+?)만(?=\s|\?|$)", _POINTING.sub(" ", split_industry(question)).replace(" 회사만", "만"))
    if not only or _ONE.search(only[1]) or not _leftover(_COUNT.sub(" ", only[1])) and not _MARKET.search(only[1]):
        return None
    base = memory.screen or Screen((), year=year)
    if market := _MARKET.search(only[1]):
        return Plan(replace(base, market=market.lastgroup, limited=False, limit=DEFAULT_LIMIT), within=memory.pool)
    pattern = sector_pattern(only[1])
    if not pattern:
        raise QueryError(f"앞 목록을 '{only[1]}'(으)로는 거르지 못합니다. 코스피·코스닥, 은행·보험·증권 같은 금융 업종, "
                         "'부채비율 100% 이하' 같은 조건으로 거를 수 있습니다.")
    inside = tuple(c.corp_code for c in roster if c.corp_code in memory.pool and pattern.search(c.corp_name))
    if not inside:
        raise QueryError(f"앞에서 찾은 회사 중 {only[1]} 회사가 없습니다.")
    return Plan(replace(base, limited=False, limit=DEFAULT_LIMIT), within=inside)


def _continued(question: str, memory: Conversation | None, year: int) -> Plan | None:
    """항목을 적지 않은 '낮은 순으로', '상위 5개만', '2024년은?'을 앞 순위에 이어서 해석."""
    if not (memory and memory.on_list and memory.screen) or _ONE.search(question):
        return None
    if re.search(r"말고|빼고|제외|나머지|보다", question):
        raise QueryError("앞에서 찾은 회사를 빼거나 한 회사와 견주는 검색은 지원하지 않습니다. " + SUPPORTED)
    order = re.search(r"(?P<low>낮은|적은|작은|하위|오름차순)|높은|많은|큰|상위|내림차순", question)
    count, years = _COUNT.search(question), _YEAR.findall(question)
    rest = _YEAR.sub(" ", _COUNT.sub(" ", _POINTING.sub(" ", question)))
    if not (order or count or years) or len(years) > 1 or _MARKET.search(question) \
            or _leftover(re.sub(r"다시|거꾸로|낮은|적은|작은|하위|상위|오름차순|내림차순|큰|더", " ", rest)):
        return None
    past = memory.screen
    if re.search(r"더", question) and not order:
        limit = past.limit + int(count[1] or count[2]) if count else past.limit
    else:
        limit = int(count[1] or count[2]) if count else past.limit
    changed = replace(past, limit=max(1, min(MAX_LIMIT, limit)), year=int(years[0]) if years else past.year)
    if order and past.sort:
        changed = replace(changed, descending=not order["low"])
    return Plan(changed, _again(memory), memory.within)


def plan_screen(question: str, roster: list[Company], memory: Conversation | None = None, *,
                year: int = 2025) -> Plan | None:
    """순위·조건 검색으로 답할 질문이면 범위까지 결정."""
    if names_company(question, roster):
        return None
    question = split_industry(question)
    if switched := _switched(question, memory, year):
        return switched
    screen = parse_screen(question, year)
    if screen is None and (narrowed := _narrowed(question, roster, memory, year)):
        return narrowed
    if screen is None and (again := _continued(question, memory, year)):
        return again
    if screen is None:
        # 읽지 못한 재무 조건을 사업 주제로 넘기지 않음
        named = [_metric_of(m) for m in _ONE.finditer(_OTHER.sub(" ", question))]
        if named and _NOUN.search(question) and not _POINTING.search(question) and not names_company(question, roster) \
                and (_COMPANY_RATIO & set(named) or re.search(r"\d\s*(?:조|억|만|천|%|퍼센트|프로|배)|않|못", question)):
            raise QueryError(f"조건을 이해하지 못해 답하지 않았습니다. {SUPPORTED}")
        if gone := re.search(r"자본\s*잠식|무차입|빚\s*(?:이)?\s*없는|턴\s*어라운드", question):
            raise QueryError(f"'{gone.group()}'(으)로는 회사를 찾을 수 없습니다. {SUPPORTED}")
        other = _OTHER.search(question)
        rest = _LISTING.sub(" ", _COUNT.sub(" ", _OTHER.sub(" ", question))) if other else ""
        if other and _NOUN.search(question) and _LISTING.search(question) and not _POINTING.search(question) \
                and not _leftover(re.sub(r"주는|주고|받는|비싼|싼|거래\S*", " ", rest)):
            raise QueryError(f"'{other.group()}'(으)로는 아직 회사를 찾거나 순위를 매기지 못합니다. {SUPPORTED}")
        return None
    # 회사 하나를 거친 뒤의 '이 중'은 앞의 목록
    back = bool(memory and memory.last and len(memory.last.companies) <= 1 and screen.pointing)
    pool = memory.pool if memory and (memory.on_list or back) else ()
    if pool and (re.search(r"나머지|\d\s*위\s*(?:회사)?\s*보다", question) or screen.pointing and re.search(
            r"말고|빼고|제외|보다\s*\S*\s*(?:크|큰|높|많|작|적|낮)", question)):
        raise QueryError("앞에서 찾은 회사를 빼거나 한 회사와 견주는 검색은 지원하지 않습니다. " + SUPPORTED)
    # '매출도 늘어난 회사만'은 앞의 조건에 더하는 말
    added = bool(pool and memory.screened and screen.conditions and not _GLOBAL.search(question)
                 and any(re.match(r"\s*도\s", question[m.end():]) for m in _ONE.finditer(question)))
    if screen.leftover:
        theme = _theme_of(question, screen, roster)
        if theme:
            simple = not screen.sort or (screen.sort, screen.by_growth, screen.descending) == ("revenue", False, True)
            grown = [c for c in screen.conditions if c.kind == "growth" and not c.number]
            # 매출순과 증감 하나는 주제 검색이 답함
            if simple and len(grown) == len(screen.conditions) <= 1 and not (screen.market or screen.basis) \
                    and screen.year == year and parse_theme(question, roster):
                return None
            return Plan(replace(screen, leftover=""), theme)
        if screen.pointing or not screen.noun or (memory and memory.last and not _GLOBAL.search(question)
                                                  and not screen.conditions):
            return None
        reject_leftover(screen)
    first = re.match(r"\s*(?:\d{1,2}\s*(?:위|번)|첫|두|세|마지막|꼴찌)", question)
    if first and memory and memory.shown:
        return None
    if pool and (added or screen.pointing or not screen.noun or (not memory.screened and not _GLOBAL.search(question))):
        known = screen.sort in METRIC_NAMES or screen.sort in ("", FCF)
        if memory.screen is not None and not screen.pointing and not screen.conditions and (theme := _again(memory)):
            # 주제 순위에 이어 정렬만 바꾸면 보여준 회사가 아니라 그 주제에서 다시 찾음
            past = memory.screen
            return Plan(replace(screen, conditions=past.conditions, market=screen.market or past.market,
                                basis=screen.basis or past.basis), theme)
        if not memory.screened and not screen.conditions and known and not screen.market:
            # 주제로 찾은 목록의 정렬은 기존 목록 답변이 처리. 회사 하나를 거쳤으면 여기서 처리
            return Plan(screen, within=pool) if back and not memory.on_list else None
        return Plan(screen, within=pool)
    alone = screen.limited and not (memory and memory.last and len(memory.last.companies) > 1)
    if screen.pointing or not (screen.noun or alone or not (memory and memory.last)):
        return None
    return Plan(screen)
