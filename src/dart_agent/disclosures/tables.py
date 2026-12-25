"""공시 원문의 표 추출: 병합 칸, 단위, 제목을 보존."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from dart_agent.disclosures.filing_rag import _clean, _decode_document, _FilingTextParser, _zip_members

# 재무제표와 주석을 제외한 검색 대상 절
_SCOPE = re.compile(r"사업의\s*내용|배당에\s*관한|주주에\s*관한|임원\s*및\s*직원")
_EXCLUDED = re.compile(r"주\s*석|재\s*무\s*제\s*표")
_NOTE = re.compile(r"단위|기준일")
_SUBHEADING = re.compile(r"^(?:[가-하]\.|\(\d{1,2}\)|\d{1,2}[.)]|\d-\d\.?|[①-⑮]|\[|<|【|■|□|○|●)")
_CELLS = frozenset({"td", "th", "te", "tu"})
MAX_TITLE = 60
MAX_SPAN = 60


@dataclass(frozen=True)
class Table:
    """표 하나."""

    file_name: str
    table_no: int
    section_path: str
    title: str
    unit: str
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


def in_scope(section_path: str) -> bool:
    return bool(_SCOPE.search(section_path)) and not _EXCLUDED.search(section_path)


def _span(attrs: dict[str, str | None], name: str) -> int:
    try:
        return max(1, min(int(attrs.get(name) or 1), MAX_SPAN))
    except ValueError:
        return 1


def expand(rows: list[list[tuple[str, int, int]]]) -> list[list[str]]:
    """병합 칸의 값을 차지하는 모든 위치에 채움. 칸은 (값, 행 병합, 열 병합)."""
    grid: dict[tuple[int, int], str] = {}
    for y, row in enumerate(rows):
        x = 0
        for text, down, across in row:
            while (y, x) in grid:
                x += 1
            for dy in range(min(down, len(rows) - y)):
                for dx in range(across):
                    grid[y + dy, x + dx] = text
            x += across
    width = 1 + max((x for _, x in grid), default=-1)
    return [[grid.get((y, x), "") for x in range(width)] for y in range(len(rows))]


def _header(rows: list[list[str]]) -> tuple[str, ...]:
    """여러 줄 머리글을 열별로 합침."""
    return tuple(" ".join(dict.fromkeys(cell for cell in column if cell)) for column in zip(*rows))


class _TableParser(_FilingTextParser):
    """절 경로는 본문 추출과 같게 유지하며 표를 수집."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[dict[str, Any]] = []
        self._depth = 0
        self._border = True
        self._head = False
        self._rows: list[list[tuple[str, int, int]]] = []
        self._head_rows: set[int] = set()
        self._cell: list[str] | None = None
        self._spans = (1, 1)
        self._title = ""
        self._note = ""
        self._bold: list[str] | None = None
        self._bold_tag = ""
        self._bolded = False

    def _flush(self) -> None:
        text = _clean("".join(self._buffer))
        # 굵은 소제목이 있는 문단은 그 소제목을 유지
        if not self._bolded and len(text) <= MAX_TITLE and _SUBHEADING.match(text):
            self._title, self._note = text, ""
        self._bolded = False
        super()._flush()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        values = dict(attrs)
        if tag == "table" and not self._skips:
            if not self._depth:
                self._flush()
                self._rows, self._head_rows = [], set()
                self._border = values.get("border") != "0"
            self._depth += 1
        elif self._depth:
            if tag == "thead":
                self._head = True
            elif tag == "tr":
                self._close_cell()
                self._rows.append([])
                if self._head:
                    self._head_rows.add(len(self._rows) - 1)
            elif tag in _CELLS:
                self._close_cell()
                self._cell = []
                self._spans = (_span(values, "rowspan"), _span(values, "colspan"))
            elif tag in {"p", "br"} and self._cell is not None:
                self._cell.append(" ")
        else:
            # 굵게 표시한 소제목
            if tag in {"p", "span"} and "B" in (values.get("usermark") or "").split():
                self._bold, self._bold_tag = [], tag
            if re.fullmatch(r"section(?:-\d+)?", tag):
                self._title = self._note = ""
            super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._depth:
            if tag == "table":
                self._depth -= 1
                if not self._depth:
                    self._close_table()
            elif tag == "thead":
                self._head = False
            elif tag in _CELLS or tag == "tr":
                self._close_cell()
            return
        if self._bold is not None and tag == self._bold_tag:
            text = _clean("".join(self._bold))
            if text and len(text) <= MAX_TITLE:
                self._title, self._note = text, ""
                self._bolded = True
            self._bold = None
        # 절 안의 작은 제목이 절 이름을 덮어쓰지 않도록 표 제목으로만 사용
        if (tag in self.HEADING and self._heading_depth == 1
                and self._section_names and self._section_names[-1]):
            text = _clean("".join(self._heading_buffer))[:MAX_TITLE]
            self._heading_buffer.clear()
            self._heading_depth = 0
            if text:
                self._title, self._note = text, ""
            return
        super().handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._depth:
            if self._cell is not None:
                self._cell.append(data)
            return
        if self._bold is not None:
            self._bold.append(data)
        super().handle_data(data)

    def _close_cell(self) -> None:
        if self._cell is not None:
            if not self._rows:
                self._rows.append([])
            self._rows[-1].append((_clean("".join(self._cell)), *self._spans))
            self._cell = None

    def _close_table(self) -> None:
        self._close_cell()
        grid = expand(self._rows)
        head = [row for i, row in enumerate(grid) if i in self._head_rows and any(row)]
        body = [row for i, row in enumerate(grid) if i not in self._head_rows and any(row)]
        # 테두리 없는 표는 단위·기준일 표기나 각주
        if not self._border:
            text = " ".join(dict.fromkeys(cell for row in head + body for cell in row if cell))
            if _NOTE.search(text) and len(text) <= 120:
                self._note = text
            return
        if not head and len(body) > 1:
            head, body = body[:1], body[1:]
        if not body:
            return
        self.tables.append({
            "section_path": self._section(), "title": self._title, "unit": self._note,
            "header": _header(head) if head else (), "rows": tuple(tuple(row) for row in body),
        })


def parse_document(text: str, file_name: str = "") -> list[Table]:
    """문서 하나의 표 전체."""
    parser = _TableParser()
    parser.feed(text)
    return [Table(file_name, number, **table) for number, table in enumerate(parser.tables, 1)]


def extract_tables(raw_zip: bytes) -> list[Table]:
    """원문 ZIP에서 검색 대상 절의 표 추출. 표 번호는 파일 안의 순번."""
    return [table for name, content in _zip_members(raw_zip)
            for table in parse_document(_decode_document(content), name)
            if in_scope(table.section_path)]
