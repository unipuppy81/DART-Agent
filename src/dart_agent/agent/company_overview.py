"""종목 한눈에 보기: 한 회사의 재무·사업·배당·사건 자료를 모아 표시. 모델은 쓰지 않음."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from dart_agent.agent.company_discovery import format_won
from dart_agent.agent.event_search import TRUSTS, _fact as event_fact, _when, describe as describe_event
from dart_agent.agent.financial_query import (
    Company, QueryError, Request, _receipt_link, _select_companies, lacks_revenue,
)
from dart_agent.agent.quarterly import Quarter, answer_quarter
from dart_agent.agent.screening import (
    NAMES, PERIOD_PATH, _blank, _fact, _periods, value_text,
)
from dart_agent.agent.screening_index import Entry, load_index, read_markets, select_entries
from dart_agent.agent.yearly_comparison import change_rate
from dart_agent.disclosures.chunking import split_sentences
from dart_agent.disclosures.filing_rag import SOURCE_URL, FilingRagError, _load_chunks, load_manifests
from dart_agent.disclosures.table_search import load_tables, rank_tables, select_rows
from dart_agent.disclosures.tables import Table
from dart_agent.events.kinds import BY_CODE

MAX_EVENTS = 3
# 회사명을 뺀 질문 글자 수
MAX_WORDS = 40
MAX_QUOTES = 2
MIN_QUOTE_SCORE = 3.0
MARKETS = {"KOSPI": "코스피", "KOSDAQ": "코스닥", "KONEX": "코넥스"}
BASES = {"CFS": "연결", "OFS": "별도"}
_RESULTS = ("revenue", "operating_profit", "net_income")
_BALANCE = ("total_assets", "total_liabilities", "total_equity")
_RATIO = ("debt_ratio", "current_ratio", "roe", "roa", "eps")
_PROFIT = frozenset({"operating_profit", "net_income"})

_GLANCE = re.compile(r"한\s*눈에?")
# 여러 자료를 모아 달라는 말
_GATHER = re.compile(r"한\s*눈에?|한\s*(?:꺼)?번에|한\s*장|요약|정리|훑|간추|추려|브리핑|개요|프로필")
# 회사를 보여 달라는 말
_SHOW = re.compile(r"보여|보고|보자|보기|볼|알려|소개|살펴|정보|현황|카드|전체|전반")
# 회사 전체를 묻는 질문에 쓰는 낱말. 이 밖의 말이 남으면 다른 질문
_PLAIN = (
    r"한\s*눈에?|한\s*(?:꺼)?번에|한\s*장|총?\s*정리|총?\s*요약본?|훑어|훑을|간추려|간단히|간략히|대략적?|대충|추려서?|브리핑|개요|프로필|"
    r"소개|살펴|정보|현황|카드|전체적?|전반적?인?|종합|모두|전부|기본|그림|큰|딱|쫙|쭉|좀|한번|처음|들어보는데|들어봤는데|"
    r"안녕하세요|안녕|어떤|어때|어떤지|무슨|어디|뭐|하는|곳|인지|인데|인가요|인가|이야|야|예요|이에요|"
    r"보여|보고|보자|보기|보게|보면|볼|볼래|봐|있게|있는|있어|수|좋게|쉽게|편하게|알려|알고|설명|말해|부탁|드려|드립니다|"
    r"해|하고|주세요|줄래요?|줄|줘요?|주라|싶어요?|싶은데|싶습니다|합니다|요|ㄱㄱ|ㅂㅌ|"
    r"종목|회사|기업|주식|자료|대해서?|대한|관해서?|관한|이|그|기준|재무제표|"
    r"으로|에서|에|로|은|는|을|를|의|도|만|가|서|고")
_TOPICS = (r"실적|재무|상태|상황|핵심|주요|내용|지표|숫자|최근|(?<!\d)202[3-5]\s*년도?|"
           r"(?<!\d)(?:2026\s*년\s*)?3\s*분기|(?<!\d)3\s*(?:개\s*년|년\s*(?:치|간)?)")
_WHOLE = re.compile(rf"(?:{_PLAIN})*")
_WHOLE_GATHER = re.compile(rf"(?:{_PLAIN}|{_TOPICS})*")
_NAME_ONLY = re.compile(r"(?:은|는|이|가|의|도|요|으로|로)*")
_BASIS = re.compile(r"연결|별도")


@dataclass(frozen=True)
class Overview:
    """한눈에 볼 회사와 재무기준. 기준을 말하지 않으면 빈 값."""

    company: Company
    basis: str = ""


def plan_overview(question: str, roster: list[Company]) -> Overview | None:
    """회사 하나를 통째로 묻는 질문인지 확인. 다른 조건이 있으면 None."""
    try:
        companies = _select_companies(question, roster)
    except QueryError as exc:
        if _GLANCE.search(question) and "찾지 못했습니다" not in str(exc):
            raise
        return None
    rest = question
    for company in companies:
        rest = rest.replace(company.corp_name, " ").replace(company.stock_code, " ")
    rest = re.sub(r"[?,.!~()]", " ", _BASIS.sub(" ", rest))
    asked = bool(_GATHER.search(rest))
    if asked:
        words = _WHOLE_GATHER
    else:
        words = _WHOLE if _SHOW.search(rest) else _NAME_ONLY
    if len(companies) > 1:
        rest = re.sub(r"이?랑|하고|와|과|둘|셋|다", " ", rest)
    # 띄어쓰기가 다른 표현도 읽도록 붙여서 비교
    rest = re.sub(r"\s+", "", rest)
    if len(rest) > MAX_WORDS or not words.fullmatch(rest):
        return None
    if len(companies) > 1:
        if not asked:
            return None
        raise QueryError("한눈에 보기는 한 번에 한 회사만 보여드립니다. "
                         f"예: {companies[0].corp_name} 한눈에 보여줘")
    return Overview(companies[0], read_basis(question))


def read_basis(question: str) -> str:
    """질문에 적힌 재무기준. 없으면 빈 값."""
    bases = set(_BASIS.findall(question))
    if len(bases) > 1:
        raise QueryError("연결과 별도 중 하나를 골라 물어보세요. 말하지 않으면 연결을 먼저 보여드립니다.")
    return {"연결": "CFS", "별도": "OFS"}[bases.pop()] if bases else ""


# 사업 소개 문장
_KIND = re.compile(r"영위|주요\s*사업|주된\s*사업|주력|목적\s*사업|사업\s*목적으로|주요\s*제품|사업을\s*(?:운영|전개)하|전문\s*(?:기업|회사|업체|제조)|"
                   r"(?:기업|회사|업체|제조사|지주사|은행)(?:입니다|이다|으로서|로서|로써|으로)")
_MAIN = re.compile(r"영위|(?:기업|회사)입니다|(?:주요|주된|목적)\s*사업")
_MAKES = re.compile(r"제조|생산|판매|서비스|개발|공급|운영|제공")
_NOT_INTRO = re.compile(
    r"참고|참조|아래\s*표|하기\s|보고\s*부문|특허|상표권|규제|환경\s*(?:보호|오염)|경쟁\s*(?:사|업체|상황)|"
    r"전망|예상|계획|위험|리스크|소송|신용\s*등급|전년|증가|감소|매출(?:액)?(?:은|이)|%|시장\s*점유|기재|생략|업계의\s*현황|이란\s|"
    r"정관|주주총회|존속|명칭|해당\s*사항|계속\s*기업|삶|업종\s*또는|추가하|기대|주소|전화|홈페이지|상장(?:한|된|하)|"
    r"설립\s*당시|이었습니다|였습니다|중견\s*기업|중소기업\s*기본법|사업\s*목적에|다음의|신규\s*사업|"
    r"없습니다|않습|않고|변경|임대차|영향|핵심\s*가치|실적|브랜드는|판매\s*가격|고객사별|고객만족")
# 앞에 하는 일이 적혀 있지 않은 안내 문장
_POINTS_BELOW = re.compile(r"^(?!.*(?:이|하)며,).*(?:아래와|다음과)\s*같")
_SUBSIDIARY = re.compile(r"(?:종속\s*(?:회사|기업)|자회사)\S{0,8}?(?:은|는|의|인|를|로서)\s")
_CUT = re.compile(r"[a-z)\],.]|(?:니다|습니다|은|는|을|를|의|에|로|및|와|과)[\s.]")
_LINKING = re.compile(r"^(?:또한|한편|이에|따라서|그러나|이를|이러한|그리고|특히|이와|아울러|더불어|이후|앞으로도?)")
_NUMBERED = re.compile(r"^(?:[가-하]\.|\(?\d{1,2}\)|\d{1,2}\.|\[|<|【|■|○|●|□)")
_SECTIONS = ("사업의 개요", "주요 제품", "회사의 개요")


# 소개 뒤에 붙은 '자세한 내용은 ~을 참조' 안내
_SEE_ALSO = re.compile(r"(?<=며),?\s*(?:보다\s*)?(?:자세한|상세한|세부).*(?:참조|참고).*$")


def intro_sentences(chunks: list[dict[str, Any]], name: str) -> list[tuple[str, dict[str, Any]]]:
    """회사가 하는 일을 밝힌 공시 원문 문장. 확실하지 않으면 빈 목록."""
    own = re.compile(
        r"(?:당사|당행|(?<![가-힣])(?<!종속 )(?:회사|지배\s*회사|지배\s*기업|연결\s*(?:실체|회사|기업)|그룹)|" + re.escape(name) + r"(?:보험)?)"
        r"(?:\(주\)|㈜|주식회사)?(?:\([^)]*\))?\s*(?:(?:와|과|및)\s*(?:그\s*|연결\s*)?종속\s*(?:회사|기업)(?:\([^)]*\))?)?"
        r"(?:은|는|의|가|이)\s(?!주식을)")
    rated: list[tuple[float, int, str, dict[str, Any]]] = []
    order = 0
    for rank, section in enumerate(_SECTIONS):
        for chunk in chunks:
            path = chunk["section_path"]
            if section not in path or (rank < 2 and "사업의 내용" not in path):
                continue
            for sentence in split_sentences(chunk["text"]):
                order += 1
                text = re.sub(r"\s+", " ", sentence).strip(" -·ㆍ")
                found = own.search(text)
                if found and _NUMBERED.match(text):
                    # 문장 앞에 붙은 소제목 제외
                    text, found = text[found.start():], own.search(text[found.start():])
                text = _SEE_ALSO.sub("…", text)
                if (not found or not 20 <= len(text) <= 260 or _CUT.match(text) or _LINKING.match(text) or _NOT_INTRO.search(text)
                        or _POINTS_BELOW.search(text) or _SUBSIDIARY.search(text[:found.start()] + text[found.end():])
                        or not re.search(r"(?:[다음임]\.?|…)$", text)):
                    continue
                kind = bool(_KIND.search(text))
                score = (4 * kind + bool(_MAKES.search(text)) + 2 * (found.start() < 25) + bool(_MAIN.search(text))
                         - rank - 2 * (not kind and "설립" in text))
                if score >= MIN_QUOTE_SCORE and (kind or rank < 2 and order <= 30 and _MAKES.search(text)):
                    # 뒤쪽 문장은 종속회사나 일부 사업의 설명인 경우가 많음
                    rated.append((min(order, 90) / 30 - score, order, text, chunk))
    rated.sort(key=lambda item: item[:2])
    best = rated[:1]
    if best:
        # 두 번째 문장은 첫 문장만큼 분명할 때만 사용
        best += [i for i in rated[1:] if -i[0] >= 6 and i[2] != best[0][2]
                 and i[3]["section_path"] == best[0][3]["section_path"]
                 and len(i[2]) + len(best[0][2]) <= 320][:MAX_QUOTES - 1]
    return [(text, chunk) for _, _, text, chunk in sorted(best, key=lambda item: item[1])]


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _column(table: Table, pattern: str) -> int | None:
    return next((i for i, head in enumerate(table.header) if re.search(pattern, _squash(head))), None)


def _cell(row: tuple[str, ...], column: int | None) -> str:
    text = row[column].strip() if column is not None and column < len(row) else ""
    return "" if text in ("", "-") else text


def dividend_lines(tables: list[Table], year: int) -> list[str]:
    """주식 종류별 주당 현금배당금."""
    found = rank_tables(tables, "배당금")
    if not found:
        return ["- 배당: 표를 찾지 못함"]
    table = found[0]
    columns = [_column(table, pattern) for pattern in (r"^전전기", r"^전기", r"^당기")]
    kind = _column(table, r"주식의종류")
    rows = [r for r in select_rows(table, "배당금") if "주당현금배당금" in _squash(" ".join(r))]
    if None in columns or not rows:
        return ["- 배당: 표의 모양이 달라 읽지 못함. 원문을 확인하세요."]
    lines = []
    for row in rows:
        values = [_cell(row, column) for column in columns]
        if any(values):
            unit = "원" if "(원)" in _squash(" ".join(row)) else ""
            shown = " → ".join(f"{year - 2 + i}년 {v + unit if v else '표시 없음'}" for i, v in enumerate(values))
            label = _cell(row, kind)
            lines.append(f"- 주당 현금배당금{f'({label})' if label else ''}: {shown}")
    return lines or [f"- 주당 현금배당금: {year - 2}~{year}년 모두 표에 금액이 없음('-')"]


def employee_line(tables: list[Table]) -> str:
    """직원 수 합계."""
    found = rank_tables(tables, "직원 수")
    if found:
        table = found[0]
        column = _column(table, r"직원수합계$")
        total = next((r for r in reversed(table.rows) if _squash(r[0]) in ("합계", "계", "총계")), None)
        count = _cell(total, column) if total else ""
        if count:
            return f"- 직원 수: {count}명"
        return "- 직원 수: 표에서 합계를 읽지 못함. 원문을 확인하세요."
    return "- 직원 수: 표를 찾지 못함"


def holder_line(tables: list[Table]) -> str:
    """최대주주와 특수관계인의 기말 지분율."""
    found = rank_tables(tables, "최대주주 지분율")
    if not found:
        return "- 최대주주: 표를 찾지 못함"
    table = found[0]
    share, kind = _column(table, r"기말지분율$"), _column(table, r"주식의?종류")
    relation = _column(table, r"^관계")
    totals = [r for r in table.rows if _squash(r[0]) in ("계", "합계", "총계") and _cell(r, share)]
    usable = [r for r in totals if re.search(r"보통|의결권있는", _squash(_cell(r, kind)))] or totals
    owner = next((r for r in table.rows if re.search(r"본인|^최대주주$", _squash(_cell(r, relation)))
                  and _cell(r, share)), None)
    parts = []
    if owner:
        parts.append(f"{owner[0]} {_cell(owner, share)}%")
    if usable:
        label = _cell(usable[0], kind)
        parts.append(f"특수관계인 포함 {_cell(usable[0], share)}%{f'({label})' if label else ''}")
    return f"- 최대주주 지분율(기말): {', '.join(parts)}" if parts else "- 최대주주: 지분율을 읽지 못함. 원문을 확인하세요."


def _turn(metric: str, before: Decimal, after: Decimal) -> str:
    """증가율. 이익이 0 이하에서 출발하면 흑자·적자 변화."""
    if metric in _PROFIT:
        if before < 0 < after:
            return "흑자전환"
        if after < 0 < before:
            return "적자전환"
        if before < 0 and after < 0:
            return "변화 없음" if before == after else f"적자 {'축소' if after > before else '확대'}"
    rate = change_rate(metric, before, after)
    return "증가율 계산 불가" if rate is None else f"{rate:+,.2f}%"


def _short_years(corp_code: str) -> dict[str, str]:
    """12개월이 안 되는 사업연도."""
    return _periods(PERIOD_PATH).get("short_years", {}).get(corp_code, {}).get("years", {})


def _series(entry: Entry, metric: str, years: range) -> str:
    values = {y: entry.get(metric, y) for y in years}
    reasons = {_blank(entry, metric, y) for y in years}
    if all(v is None for v in values.values()) and len(reasons) == 1:
        return reasons.pop()
    return " → ".join(f"{y}년 {_blank(entry, metric, y) if v is None else value_text(metric, v)}" for y, v in values.items())


def _year_fact(entry: Entry, metric: str, years: range) -> dict[str, Any]:
    values = {str(y): str(v) for y in years if (v := entry.get(metric, y)) is not None}
    return {**_fact(entry, metric, years[-1]), "year": years[-1], "values": values}


def _annual(entry: Entry, year: int) -> tuple[list[tuple[str, list[str]]], list[dict[str, Any]]]:
    """3년 실적, 재무비율, 잉여현금흐름 항목."""
    years = range(year - 2, year + 1)
    basis, short = BASES[entry.basis], _short_years(entry.corp_code)
    link = f"  공시: {_receipt_link(entry.rcept_no)}"
    results = []
    for metric in _RESULTS:
        results.append(f"- {NAMES[metric]}: {_series(entry, metric, years)}")
        changes = []
        for y in years[1:]:
            before, after = entry.get(metric, y - 1), entry.get(metric, y)
            if before is None or after is None:
                continue
            changes.append(f"{y}년 " + ("계산 안 함" if {str(y - 1), str(y)} & set(short) else _turn(metric, before, after)))
        if changes:
            results.append(f"  · 전년 대비: {', '.join(changes)}")
    if short:
        spans = ", ".join(f"{y}년({span})" for y, span in short.items())
        results.append(f"  ※ 사업연도가 12개월이 안 되는 {spans}이 끼면 증가율을 계산하지 않습니다.")
    metrics = [*_RESULTS]
    if entry.financial:
        results += [f"- {NAMES[m]}: {_series(entry, m, years)}" for m in _BALANCE]
        metrics += _BALANCE
    sections = [(f"최근 3년 실적 ({basis})", [*results, link])]
    ratios = [f"- {NAMES[m]}: {_series(entry, m, years)}" for m in _RATIO
              if not (entry.financial and all(entry.get(m, y) is None for y in years))]
    if str(year) in short:
        ratios.append(f"  ※ {year}년 ROE·ROA·EPS는 12개월보다 짧은 기간의 이익으로 계산한 값입니다.")
    sections.append((f"재무비율 ({basis})", [*ratios, link]))
    metrics += _RATIO
    if not entry.financial:
        sections.append((f"잉여현금흐름 ({basis})", [f"- {_series(entry, 'free_cash_flow', years)}", link]))
        metrics.append("free_cash_flow")
    return sections, [_year_fact(entry, m, years) for m in metrics]


def _missing_reason(status: str | None) -> str:
    return {"fail": "품질검증을 통과하지 못해 보여드리지 않습니다", "warning": "품질검증 경고가 있어 보여드리지 않습니다",
            "no_data": "사업보고서의 재무자료가 없습니다"}.get(status or "", "검증을 통과한 자료가 없습니다")


def _quarter(repository: Any, company: Company, *, basis: str, annual: str, short: bool, as_of: str,
             data_dir: Path) -> tuple[list[str], list[dict[str, Any]]]:
    """2026년 3분기 3개월 실적과 전년 같은 분기 비교."""
    word = f"{BASES[basis]} " if basis else ""
    result = answer_quarter(repository, f"{company.stock_code} {word}3분기 매출액, 영업이익, 당기순이익 작년보다",
                            Quarter(cumulative=False, compare=True, prior=False), as_of=as_of, data_dir=data_dir)
    known = [f for f in result["facts"] if f.get("available")]
    used = result["financial_basis"]
    if not known:
        reason = next((f["reason"] for f in result["facts"]), "자료 없음")
        return [f"- 자료 없음: {f'{BASES[used]} ' if used in BASES else ''}{reason}"], []
    lines = [f"- 재무기준: {BASES[used]}"
             + (f" (연간은 {BASES[annual]}이라 서로 비교할 수 없습니다)" if annual and annual != used else "")]
    facts = []
    for fact in result["facts"]:
        name = NAMES[fact["metric_code"]]
        if not fact.get("available"):
            lines.append(f"- {name}: {'해당 없음' if lacks_revenue(fact) else '자료 없음'} ({fact['reason']})")
            continue
        now, before = (Decimal(fact["values"][y]) if y in fact["values"] else None for y in ("2026", "2025"))
        change = ("전년 값 없음" if before is None else
                  f"전년 같은 분기 {format_won(before)}"
                  + ("" if short else f", {_turn(fact['metric_code'], before, now)}"))
        lines.append(f"- {name}: {format_won(now)} ({change})")
        facts.append({**fact, "year": 2026, "period": "2026Q3"})
    if short:
        lines.append("  ※ 2025년 사업연도가 12개월이 안 돼 증가율을 계산하지 않았습니다.")
    links = dict.fromkeys(url for f in known for url in f.get("sources", []))
    return [*lines, *(f"  공시: {url}" for url in links)], facts


def _events(repository: Any, company: Company) -> tuple[list[str], list[dict[str, Any]]]:
    """증자·사채·자사주 결정 건수와 최근 내용."""
    coverage = repository.event_coverage()
    if coverage is None:
        return ["- 수집한 공시 자료가 없습니다."], []
    span = f"{coverage.start_on}~{coverage.end_on}"
    found = repository.events(list(BY_CODE), coverage.start_on, coverage.end_on, [company.corp_code])
    events = [e for e in found if "withdrawn" not in e.issues]
    lines = []
    if events:
        counts: dict[str, int] = {}
        for event in events:
            counts[BY_CODE[event.kind].name] = counts.get(BY_CODE[event.kind].name, 0) + 1
        lines.append(f"- {span} 공시 {len(events)}건: " + ", ".join(f"{name} {n}건" for name, n in counts.items()))
        for event in events[:MAX_EVENTS]:
            lines += [f"- {_when(event)} · {BY_CODE[event.kind].name}: {describe_event(event)[0]}",
                      f"  공시: {_receipt_link(event.rcept_no)}"]
        if len(events) > MAX_EVENTS:
            lines.append(f"  최근 {MAX_EVENTS}건만 보여드립니다. '{company.corp_name} "
                         f"{'자사주' if events[0].kind in TRUSTS or events[0].kind in ('buyback', 'treasury_disposal') else BY_CODE[events[0].kind].name.split()[0]}"
                         " 공시'처럼 물으면 더 볼 수 있습니다.")
        lines.append("  ※ 회사가 결정해 공시한 계획이며, 실제로 끝났는지는 확인하지 않았습니다.")
    else:
        lines.append(f"- {span}에 처음 공시한 결정이 없습니다.")
    if len(found) > len(events):
        lines.append(f"  철회·취소된 것으로 보이는 {len(found) - len(events)}건은 뺐습니다.")
    return lines, [event_fact(e) for e in events]


def _manifest(data_dir: Path, corp_code: str, year: int) -> dict[str, Any] | None:
    """마지막으로 접수된 사업보고서."""
    own = [m for m in load_manifests(data_dir) if m["corp_code"] == corp_code and m["year"] == year]
    return max(own, key=lambda m: m["rcept_no"], default=None)


def _guarded(build: Callable[[], list[str]]) -> list[str]:
    """한 항목을 읽지 못해도 나머지는 표시."""
    try:
        return build()
    except (QueryError, FilingRagError) as exc:
        return [f"- 확인하지 못함: {exc}"]


def _market(data_dir: Path, as_of: str, corp_code: str) -> str:
    try:
        code = read_markets(Path(data_dir) / "curated" / "listings" / as_of / "company_master.csv").get(corp_code, "")
    except OSError:
        return ""
    return MARKETS.get(code, code)


def _statuses(repository: Any, company: Company, base: date, year: int, basis: str) -> str | None:
    request = Request(base, year, basis, (company,), ("net_income",), ("net_income",), ())
    return repository.quality_statuses(request).get(company.corp_code)


def answer_overview(repository: Any, question: str, plan: Overview, *, as_of: str = "20261221", year: int = 2025,
                    data_dir: Path = Path("data")) -> dict[str, Any]:
    """한 회사의 자료를 항목별로 모은 답변."""
    data_dir, company = Path(data_dir), plan.company
    base = datetime.strptime(as_of, "%Y%m%d").date()
    passed = repository.passed_sources(base, year)
    entry = next((e for e in select_entries(load_index(data_dir), passed, plan.basis)
                  if e.corp_code == company.corp_code), None)
    cfs = _statuses(repository, company, base, year, "CFS")
    # 연결이 검증에 실패한 회사는 다른 기간도 별도로 바꾸지 않음
    failed = not plan.basis and cfs in ("fail", "warning")
    sections: list[tuple[str, list[str]]] = []
    facts: list[dict[str, Any]] = []
    manifest = _manifest(data_dir, company.corp_code, year)
    filing = f"  공시: {SOURCE_URL.format(manifest['rcept_no'])}" if manifest else ""

    def business() -> list[str]:
        found = intro_sentences(_load_chunks(data_dir, manifest), company.corp_name)
        if not found:
            return [f"- 소개 문장을 찾지 못했습니다. '{company.corp_name}의 주요 제품은 뭐야?'처럼 물어보세요.", filing]
        return [*(f"\"{text}\"" for text, _ in found), "  ※ 회사가 쓴 문장을 그대로 옮겼으며, 일부 사업만 적혀 있을 수 있습니다.", filing]

    def tables() -> list[str]:
        loaded = load_tables(data_dir, manifest)
        return [*dividend_lines(loaded, year), employee_line(loaded), holder_line(loaded), filing]

    missing = [f"- {year}년 사업보고서 원문이 없습니다."]
    sections.append((f"사업 내용 ({year}년 사업보고서 원문)", _guarded(business) if manifest else missing))
    if entry:
        annual, found = _annual(entry, year)
        sections.append(annual[0])
        facts += found
    else:
        annual = []
        status = _statuses(repository, company, base, year, "OFS") if plan.basis == "OFS" else cfs
        if status == "no_data" and not plan.basis:
            status = _statuses(repository, company, base, year, "OFS")
        note = " 연결 대신 별도로 바꿔 보여드리지 않습니다." if failed else ""
        label = f"{BASES[plan.basis]} " if plan.basis else "연결 " if failed else ""
        sections.append(("최근 3년 실적·재무비율·잉여현금흐름",
                         [f"- {label}재무제표: {_missing_reason(status)}.{note}"]))

    def quarter() -> list[str]:
        lines, found = _quarter(repository, company, basis=plan.basis or ("CFS" if failed else ""),
                                annual=entry.basis if entry else "", as_of=as_of, data_dir=data_dir,
                                short=str(year) in _short_years(company.corp_code))
        facts.extend(found)
        return lines

    sections.append(("2026년 3분기 (7~9월 3개월)" if not _ended(company) else "2026년 3분기 (3개월)", _guarded(quarter)))
    sections += annual[1:]
    sections.append((f"배당·직원·최대주주 ({year}년 사업보고서 표)", _guarded(tables) if manifest else missing))

    def events() -> list[str]:
        lines, found = _events(repository, company)
        facts.extend(found)
        return lines

    sections.append(("증자·사채·자사주 공시", _guarded(events)))

    tags = [_market(data_dir, as_of, company.corp_code), f"{BASES[entry.basis]} 재무제표" if entry else "",
            f"{int(_ended(company)[5:])}월 결산" if _ended(company) else "",
            "매출액 항목이 없는 금융회사" if entry and entry.financial else ""]
    lines = [f"{company.corp_name}({company.stock_code}) 한눈에 보기", " · ".join(t for t in tags if t)]
    for title, body in sections:
        lines += [f"\n[{title}]", *body]
    notes = []
    if entry:
        if entry.basis == "OFS" and not plan.basis:
            notes.append("- 연결 재무제표가 없어 별도 재무제표를 보여드립니다.")
        notes.append(f"- {year}년 이전 금액은 {year}년 사업보고서에 함께 실린 값입니다. 금액은 억 원 아래를 줄였습니다.")
        notes.append("- 부채비율 = 부채총계 / 자본총계, 유동비율 = 유동자산 / 유동부채, "
                     "ROE·ROA = 당기순이익 / 기말 자본총계·자산총계"
                     + ("" if entry.financial else ", 잉여현금흐름 = 영업활동현금흐름 - 유형자산 취득액"))
    notes.append("- 좋고 나쁨을 판단하거나 투자 의견을 내지 않습니다.")
    lines += ["\n기준:", *notes]
    return {"question": question, "as_of": as_of, "year": year,
            "financial_basis": entry.basis if entry else plan.basis or next(
                (f["financial_basis"] for f in facts if f.get("financial_basis")), "CFS"), "basis_asked": bool(plan.basis),
            "companies": [vars(company)], "facts": facts, "answer": "\n".join(line for line in lines if line),
            "interpreter": "overview"}


def _ended(company: Company) -> str:
    """12월이 아닌 결산월. 'YYYY-MM' 형식."""
    return _periods(PERIOD_PATH).get("year_end", {}).get(company.corp_code, {}).get("year_end", "")
