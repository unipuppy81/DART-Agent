"""공시 표 검색: 주제에 맞는 표를 고르고 원문 행을 그대로 보여줌."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from dart_agent.agent.financial_query import has_metric_alias
from dart_agent.disclosures.filing_rag import (
    SOURCE_URL, FilingRagError, load_manifests, resolve_company,
)
from dart_agent.disclosures.tables import Table, extract_tables

YEAR = 2025
MAX_ROWS = 8
_TOTAL = frozenset({"합계", "계", "총계", "총합계", "성별합계"})
# 항목 전체를 묻는 말
_BREAKDOWN = re.compile(r"[가-힣]\s*별\s|구성")
_PART_YEAR = re.compile(r"[1-4]\s*분기|[상하]?반기|지난\s*분기")
_NUMBER = re.compile(r"^[△▲\-(]?[\d,.]+\)?\s*%?$")


@dataclass(frozen=True)
class Topic:
    """표에서 답할 수 있는 질문 종류."""

    name: str
    question: str
    # (검사 대상, 정규식, 점수). 대상은 title, header, labels, section
    signals: tuple[tuple[str, str, int], ...]


TOPICS = (
    Topic("소액주주", r"소액\s*(?:주주|투자자)|개미\s*(?:주주|투자자)|주주\s*수(?![가-힣])|주주\S{0,2}\s*몇\s*명", (("header", r"소액", 4),)),
    Topic("최대주주", r"최대\s*주주|대주주|지분율",
          (("header", r"지분율", 2), ("header", r"관계", 2), ("title", r"특수관계인.*주식소유", 3), ("header", r"기말지분율", 2),
           ("section", r"주주에관한", 1))),
    Topic("배당", r"배당|주주\S*\s.{0,6}(?:돌려|환원)",
          (("labels", r"주당현금배당금", 4), ("labels", r"배당성향", 2), ("title", r"주요배당지표", 2))),
    Topic("직원", r"직원|임직원|근속|평균\s*(?:급여|연봉)|연봉|월급|(?:일하|근무)\S*\s*(?:사람|인원)|(?:사람|인원)\S?.{0,8}(?:일하|일해|근무)",
          (("header", r"근속", 3), ("header", r"1인평균", 2), ("title", r"직원", 1))),
    Topic("가동률", r"가동\s*[률율]|공장.*(?:돌아|돌리)", (("header", r"가동[률율]", 4), ("title", r"가동", 2))),
    Topic("생산", r"생산\s*(?:능력|실적|량)", (("title", r"생산(능력|실적)", 3), ("header", r"생산", 1))),
    Topic("수주", r"수주", (("header", r"수주잔고", 4), ("title", r"수주", 2), ("header", r"수주", 1))),
    Topic("매출구성",
          r"매출.{0,12}(?:비중|비율|구성)|(?:비중|비율).{0,6}매출|"
          r"(?:지역|국가|부문|제품|품목|사업부)\s*별\s*(?:매출|판매)|(?:수출|내수)\s*(?:매출|비중|비율)",
          (("header", r"비중|비율", 3), ("title", r"매출", 3), ("header", r"매출", 1),
           ("section", r"매출및수주|주요제품", 1))),
)

_PAYOUT = re.compile(r"배당\s*성향|이익.{0,12}(?:돌려|환원)|(?:번\s*돈|순이익|이익).{0,10}배당")
# 다루지 않는 표를 묻는 말
_OTHER_TABLE = {"직원": re.compile(r"임원(?!\s*및)|대표|사장|회장|사외\s*이사"),
                "최대주주": re.compile(r"타\s*법인|자회사|계열|외국인|기관"),
                # 재무비율과 재무제표 항목은 재무 조회가 답함
                "매출구성": re.compile(r"이익|대비|원가|채권|부채|자산")}
_DIVIDEND_YEARS = re.compile(r"(?<!\d)(20\d\d)(?!\d)")
_REGION = re.compile(r"수출|내수|국내|해외|지역|국가|미국|북미|유럽|중국|아시아")
_PLACES = re.compile(r"미국|북미|미주|남미|중남미|유럽|중국|일본|인도(?!네시아)|아시아|동남아|베트남|중동|러시아|독일|인도네시아")
_QUESTION_WORDS = re.compile(
    r"얼마|몇|어떻게|알려\S*|보여\S*|뭐\S*|무엇|어느|정도|야|니|나요|인가\S*|이에요|예요|\?")


# 모델이 고른 항목과 규칙이 아는 질문
_ITEMS = {"직원수": "직원 수", "근속연수": "직원 평균 근속연수", "급여": "직원 평균 급여",
          "대주주지분": "최대주주 지분율", "소액주주": "소액주주 비율", "배당금": "배당금",
          "배당성향": "배당성향", "수주잔고": "수주잔고"}
# 가동률·제품별매출은 공시 본문 질문과 자주 헷갈려 고르더라도 쓰지 않음
_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"item": {"type": "string", "enum": [*_ITEMS, "가동률", "제품별매출", "없음"]}},
    "required": ["item"], "additionalProperties": False,
}
_ITEM_PROMPT = """회사에 대한 질문이 사업보고서의 어떤 표 항목을 묻는지 고릅니다. JSON만 반환합니다.
직원수: 일하는 사람 수, 회사 인원 규모
근속연수: 직원이 회사를 다니는 기간
급여: 직원이 받는 돈, 연봉
대주주지분: 최대주주나 총수 일가가 가진 지분
소액주주: 일반 투자자가 가진 지분이나 주주 수
배당금: 주식 한 주에 주는 배당
배당성향: 순이익 가운데 배당으로 주는 비율
수주잔고: 주문을 받고 아직 납품하지 않은 금액
가동률: 공장이나 설비를 돌리는 비율
제품별매출: 제품, 부문, 지역별 매출 구성
없음: 위 항목이 아님. 사업 내용, 이유, 전망, 다른 수치
정확히 그 항목을 물을 때만 고르고 아니면 없음입니다."""


@lru_cache(maxsize=256)
def spoken_item(question: str) -> str | None:
    """규칙이 모르는 말투의 질문이 가리키는 표 항목. 로컬 LLM이 분류."""
    from dart_agent.agent.local_llm_financial import _request_json

    if any(pattern.search(question) for pattern in _OTHER_TABLE.values()):
        return None
    plan = _request_json(_ITEM_PROMPT, f"질문: {question}", _ITEM_SCHEMA)
    return _ITEMS.get(plan.get("item"))


def table_topic(question: str) -> Topic | None:
    """표로 답할 질문이면 주제."""
    topic = next((t for t in TOPICS if re.search(t.question, question)), None)
    if topic and topic.name in _OTHER_TABLE and _OTHER_TABLE[topic.name].search(question):
        return None
    return topic


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _grams(text: str) -> set[str]:
    words = re.findall(r"[0-9a-z가-힣]+", text.casefold())
    return {word[i:i + 2] for word in words for i in range(len(word) - 1)}


def _labels(row: tuple[str, ...]) -> list[str]:
    """행을 가리키는 글자 칸."""
    return [cell for cell in dict.fromkeys(row) if cell and cell != "-" and not _NUMBER.match(cell)
            and len(cell) <= 30]


def _fields(table: Table) -> dict[str, str]:
    return {"title": _squash(table.title), "header": _squash(" ".join(table.header)),
            "section": _squash(table.section_path),
            "labels": _squash(" ".join(cell for row in table.rows for cell in _labels(row)))}


def _query(question: str, company: str) -> str:
    text = question.replace(company, " ")
    return re.sub(r"\s+", " ", _QUESTION_WORDS.sub(" ", text)).strip()


def rank_tables(tables: list[Table], question: str, company: str = "", *, top_k: int = 3) -> list[Table]:
    """주제 신호가 있는 표를 신호 점수, 질문과 겹치는 글자 순으로 정렬."""
    topic = table_topic(question)
    if topic is None:
        return []
    query = _grams(_query(question, company))
    words = _words(question, company)
    scored = []
    for order, table in enumerate(tables):
        fields = _fields(table)
        signal = sum(score for name, pattern, score in topic.signals if re.search(pattern, fields[name]))
        if signal < 2:
            continue
        overlap = len(query & _grams(" ".join(
            [table.title, *table.header, *(cell for row in table.rows for cell in _labels(row))])))
        # 질문이 가리키는 행이 있는 표를 우선. 같은 점수면 앞에 나온 표
        named = max((_matches(row, words) for row in table.rows), default=0)
        scored.append((-(signal * 3 + overlap + named * 4), order, table))
    return [table for _, _, table in sorted(scored, key=lambda item: item[:2])[:top_k]]


def _matches(row: tuple[str, ...], words: list[str]) -> int:
    """질문 낱말이 가리키는 정도."""
    cells = [_squash(cell).casefold() for cell in _labels(row)]
    return sum(any(word in cell or (len(cell) >= 2 and cell in word) for cell in cells) for word in words)


def _words(question: str, company: str) -> list[str]:
    """행 이름과 대조할 낱말."""
    words = [w.casefold() for w in re.findall(r"[0-9A-Za-z가-힣/]{2,}", _query(question, company))]
    words = [re.sub(r"(?:에서|으로|의|은|는|이|가|을|를|도)$", "", w) for w in words]
    return [w for w in words if len(w) >= 2 and w not in ("매출", "비중", "비율", "직원", "평균", "회사", "부문", "사업", "제품별", "지역별")]


def select_rows(table: Table, question: str, company: str = "") -> list[tuple[str, ...]]:
    """질문이 가리키는 행. 없으면 합계 행, 그것도 없으면 앞의 행."""
    topic = table_topic(question)
    words = _words(question, company)
    rows = list(table.rows)
    totals = [r for r in rows if _squash(r[0]) in _TOTAL]
    if topic and topic.name == "배당":
        wanted = "배당성향" if _PAYOUT.search(question) else "주당현금배당금"
        found = [r for r in rows if wanted in _squash(" ".join(_labels(r)))]
    elif topic and topic.name == "최대주주":
        found = [r for r in totals if any("보통" in cell for cell in r)] or totals
    elif topic and topic.name == "소액주주":
        found = [r for r in rows if "소액" in _squash(r[0])]
    elif topic and topic.name == "매출구성" and (words or _BREAKDOWN.search(question)) and not any(
            _matches(r, words) for r in rows):
        found = rows  # 질문한 이름이 표에 없으면 전체 구성
    else:
        best = max((_matches(r, words) for r in rows), default=0)
        found = [r for r in rows if _matches(r, words) == best] if best else totals
    return (found or totals or rows)[:MAX_ROWS]


def _short_header(header: tuple[str, ...]) -> list[str]:
    """절반 넘는 열에 반복되는 첫 낱말(묶음 머리글)은 생략."""
    first = [head.split(" ")[0] for head in header]
    return [head[len(word):].strip() if first.count(word) * 2 > len(header) and len(head) > len(word) else head
            for head, word in zip(header, first)]


_HEADCOUNT = r"직원수.*(합계|전체)$"
_STAFF_COLUMNS = ((r"근속|몇\s*년\S*\s*(?:다니|다녀|근무|일)", r"근속"), (r"급여|연봉|월급", r"1인평균|급여"),
                  (r"직원\s*수|몇\s*명|인원", _HEADCOUNT))
# 함께 묻는 다른 표. 같은 묶음은 한 표로 답함
_TOPIC_GROUPS = {"소액주주": "주주", "최대주주": "주주", "가동률": "생산", "생산": "생산"}


def other_topics(question: str) -> list[str]:
    """이번 표로 답하지 못하는 다른 표 항목."""
    chosen = table_topic(question)
    if not chosen:
        return []
    group = _TOPIC_GROUPS.get(chosen.name, chosen.name)
    return [t.name for t in TOPICS
            if _TOPIC_GROUPS.get(t.name, t.name) != group and re.search(t.question, question)]


def focus_columns(table: Table, question: str) -> list[int] | None:
    """직원 표에서 질문한 항목의 열. 전체를 보여줄 때는 None."""
    topic = table_topic(question)
    if not topic or topic.name != "직원":
        return None
    # 여러 항목을 물으면 열을 모두 표시
    asked = [column for words, column in _STAFF_COLUMNS if re.search(words, question)]
    wanted = "|".join(asked) or _HEADCOUNT
    found = [i for i, head in enumerate(table.header) if re.search(wanted, _squash(head))]
    # 앞의 두 열은 사업부문·성별
    return sorted({0, 1, *found}) if found else None


def describe_row(table: Table, row: tuple[str, ...], columns: list[int] | None = None) -> str:
    """'열: 값' 형태. 숫자가 있는 행은 '-' 칸을 생략하고, 없으면 원문대로 표시."""
    parts = []
    header = _short_header(table.header)
    valued = any(_NUMBER.match(cell) for cell in row)
    for index, cell in enumerate(row):
        if not cell or (valued and cell == "-") or (columns is not None and index not in columns):
            continue
        head = header[index] if index < len(header) else ""
        part = f"{head}: {cell}" if head and head != cell else cell
        if part not in parts:
            parts.append(part)
    return " | ".join(parts)


@lru_cache(maxsize=8)
def _load(path: str, digest: str) -> tuple[Table, ...]:
    content = Path(path).read_bytes()
    if hashlib.sha256(content).hexdigest() != digest:
        raise FilingRagError("공시 원문 해시가 일치하지 않습니다. 원문을 다시 수집하세요.")
    return tuple(extract_tables(content))


def load_tables(data_dir: Path, manifest: dict[str, Any]) -> list[Table]:
    path = (Path(data_dir) / "raw" / "disclosure_documents" / manifest["rcept_no"]
            / f"{manifest['source_sha256']}.zip")
    try:
        return list(_load(str(path), manifest["source_sha256"]))
    except OSError:
        raise FilingRagError("공시 원문 파일을 읽지 못했습니다.") from None


def _company(question: str, manifests: list[dict[str, Any]], year: int) -> dict[str, Any]:
    """질문의 회사. '카카오페이증권' 같은 계열사 항목명은 회사 지정으로 보지 않음."""
    try:
        return resolve_company(question, manifests, year=year)[-1]
    except FilingRagError:
        names = {m["corp_name"] for m in manifests}
        masked = " ".join(word for word in question.split()
                          if word in names or not re.search(r"(?:증권|손해보험|생명|캐피탈)(?:의|은|는)?$", word))
        if masked == question:
            raise
        return resolve_company(masked, manifests, year=year)[-1]


def answer_from_tables(data_dir: Path, question: str, *, year: int = YEAR,
                       item: str | None = None) -> dict[str, Any]:
    """질문에 맞는 표 하나의 원문 행을 반환. item은 모델이 고른 항목."""
    if _PART_YEAR.search(question):
        raise FilingRagError("표는 연간 사업보고서만 검색합니다. 분기·반기 표는 지원하지 않습니다.")
    mentioned = {int(y) for y in _DIVIDEND_YEARS.findall(question)}
    if mentioned - {year, year - 1, year - 2}:
        raise FilingRagError(f"표는 {year}년 사업보고서에 실린 {year - 2}~{year}년 값만 보여드립니다.")
    manifest = _company(question, load_manifests(Path(data_dir)), year)
    company = manifest["corp_name"]
    original = question
    if item:
        # 구성을 물으면 질문에 적힌 제품이나 지역의 행을 찾도록 질문을 남김
        question = f"{question} {item}" if "매출" in item else f"{company} {item}"
    found = rank_tables(load_tables(data_dir, manifest), question, company, top_k=8 if item else 3)
    if item and item.startswith("지역"):
        found = [t for t in found if "매출" in _squash(t.title + "".join(t.header)) and _REGION.search(
            _squash("".join([*t.header, *(cell for row in t.rows for cell in row)])))]
    elif item and item.startswith("제품"):
        # 지역으로 나눈 매출실적 표보다 제품 표를 먼저 봄. 질문에 적힌 이름이 있는 표가 가장 앞
        words = _words(original, company)
        found = sorted(found, key=lambda t: (-max((_matches(r, words) for r in t.rows), default=0),
                                             "주요제품" not in _squash(t.section_path)))
    if (topic := table_topic(question)) and topic.name == "매출구성":
        # 질문한 지역이 없는 표로 답하지 않음
        for place in _PLACES.findall(original):
            found = [t for t in found if place in _squash("".join([*t.header, *(cell for row in t.rows for cell in row)]))]
    found = found[:3]
    url = SOURCE_URL.format(manifest["rcept_no"])
    lines, whole = [f"{company} {year}년 사업보고서의 표"], False
    if item:
        lines.append(f"'{item}'을(를) 묻는 것으로 이해했습니다.")
    matches = []
    if not found:
        lines.append("질문에 맞는 표를 찾지 못했습니다. 재무제표와 주석의 표는 검색하지 않습니다.")
    else:
        table = found[0]
        rows = select_rows(table, question, company)
        whole = topic is not None and topic.name == "매출구성" and not any(
            _matches(r, _words(original, company)) for r in rows)
        head = " · ".join(part for part in (table.title, table.unit) if part)
        lines.append(f"\n{head or table.section_path}")
        columns = focus_columns(table, question)
        lines += [f"- {describe_row(table, row, columns)}" for row in rows]
        lines.append(f"\n위치: {table.section_path}")
        if columns is not None:
            lines.append("질문과 관련된 열만 보여드립니다. 전체 열은 원문에서 확인하세요.")
        if len(rows) < len(table.rows):
            lines.append(f"표의 {len(table.rows)}개 행 중 {len(rows)}개를 보여드립니다.")
        matches = [{"file_name": t.file_name, "table_no": t.table_no, "section_path": t.section_path,
                    "title": t.title, "unit": t.unit} for t in found]
    if has_metric_alias(question) and table_topic(question).name != "매출구성":
        lines.append("매출액·영업이익 같은 재무 수치는 따로 물어보세요.")
    lines += ["\n출처 (OpenDART 사업보고서):", f"- {url}",
              "\n기준: 공시 원문의 표를 그대로 옮긴 값입니다. 맞는 표인지 원문에서 확인하세요."]
    return {"question": original, "year": year, "company": company, "matches": matches,
            "answer": "\n".join(lines), "answered": bool(found), "whole_breakdown": whole, "generated_summary": False}
