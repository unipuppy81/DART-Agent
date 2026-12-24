"""문장 단위 청킹: 절 내부 병합, 겹침, 표 복원."""
from __future__ import annotations

import hashlib
import re
from itertools import groupby
from typing import Any

from dart_agent.disclosures.filing_rag import (
    SOURCE_URL, _clean, _decode_document, _FilingTextParser, _zip_members,
)

PARSER_VERSION = "filing-sentences-2.0"
MAX_SIZE = 950
MIN_CHUNK = 24
SHORT_TAIL = 60
# 마침표 뒤 공백이 없는 공시 문체까지 분리
SENTENCE_END = re.compile(
    r"(?<=[가-힣][다요]\.)(?![\d)\]」』”\"'])|(?<=[A-Za-z가-힣)\]]{2}[.!?])(?=\s)")
CELLS = frozenset({"td", "th", "te", "tu"})


def split_sentences(text: str) -> list[str]:
    return [part.strip() for part in SENTENCE_END.split(text) if part.strip()]


def linearize_table(rows: list[list[str]]) -> list[str]:
    """머리글이 있으면 '열: 값' 형태의 행 문장."""
    rows = [row for row in rows if any(row)]
    if not rows:
        return []
    head = rows[0]
    labelled = (len(rows) > 1 and len(head) > 1 and all(head)
                and not any(re.fullmatch(r"[\d,.()%△\-\s]+", cell) for cell in head))
    lines = []
    for row in rows[1:] if labelled else rows:
        if labelled and len(row) == len(head):
            lines.append(" | ".join(f"{h}: {v}" for h, v in zip(head, row) if v))
        else:
            lines.append(" | ".join(cell for cell in row if cell))
    return lines


class _UnitParser(_FilingTextParser):
    """문단을 자르지 않고 수집, 선택 시 표를 행 단위로 보존."""

    def __init__(self, keep_tables: bool) -> None:
        super().__init__()
        self.keep_tables = keep_tables
        self._table_depth = 0
        self._rows: list[list[str]] = []
        self._cell: list[str] | None = None

    def _flush(self) -> None:
        text = _clean("".join(self._buffer))
        self._buffer.clear()
        if len(text) >= 2 and re.search(r"[가-힣A-Za-z]", text):
            self.paragraphs.append({"section": self._section(), "text": text, "row": False})

    def _close_cell(self) -> None:
        if self._cell is not None:
            if not self._rows:
                self._rows.append([])
            self._rows[-1].append(_clean("".join(self._cell)))
            self._cell = None

    def _close_table(self) -> None:
        self._close_cell()
        for line in linearize_table(self._rows):
            self.paragraphs.append({"section": self._section(), "text": line, "row": True})
        self._rows = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self.keep_tables and not self._skips and tag == "table":
            self._flush()
            self._table_depth += 1
        elif self._table_depth:
            if tag == "tr":
                self._close_cell()
                self._rows.append([])
            elif tag in CELLS:
                self._close_cell()
                self._cell = []
        else:
            super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if not self._table_depth:
            super().handle_endtag(tag)
        elif tag == "table":
            self._table_depth -= 1
            if not self._table_depth:
                self._close_table()
        elif tag in CELLS or tag == "tr":
            self._close_cell()

    def handle_data(self, data: str) -> None:
        if not self._table_depth:
            super().handle_data(data)
        elif self._cell is not None:
            self._cell.append(data)

    def finish(self) -> list[dict[str, Any]]:
        if self._table_depth:
            self._close_table()
        return super().finish()


def pack(sentences: list[str], *, size: int, overlap: int) -> tuple[list[str], int]:
    """문장을 size 이내로 묶고 이웃 청크가 overlap 문장을 공유."""
    pieces: list[str] = []
    forced = 0
    for sentence in sentences:
        if len(sentence) > size:
            forced += 1
            pieces.extend(sentence[i:i + size] for i in range(0, len(sentence), size))
        else:
            pieces.append(sentence)
    chunks: list[list[str]] = []
    current: list[str] = []
    fresh = 0
    for piece in pieces:
        if fresh and len(" ".join(current + [piece])) > size:
            chunks.append(current)
            current = current[-overlap:] if overlap else []
            fresh = 0
        while current and not fresh and len(" ".join(current + [piece])) > size:
            current = current[1:]
        current = current + [piece]
        fresh += 1
    if fresh:
        tail = current[-fresh:]
        if (chunks and len(" ".join(tail)) < SHORT_TAIL
                and len(" ".join(chunks[-1] + tail)) <= size):
            chunks[-1] = chunks[-1] + tail
        else:
            chunks.append(current)
    return [" ".join(chunk) for chunk in chunks], forced


def build_chunks(raw_zip: bytes, manifest: dict[str, Any], *, size: int = 700, overlap: int = 1,
                 keep_tables: bool = False) -> tuple[list[dict[str, Any]], int]:
    """원문 ZIP을 새 규칙으로 분할. 반환값은 (청크, 강제 분할 문장 수)."""
    if not 100 <= size <= MAX_SIZE or not 0 <= overlap <= 3:
        raise ValueError("청크 크기 또는 겹침 값이 올바르지 않습니다.")
    receipt, source_hash = manifest["rcept_no"], manifest["source_sha256"]
    chunks: list[dict[str, Any]] = []
    forced = 0
    for name, content in _zip_members(raw_zip):
        parser = _UnitParser(keep_tables)
        parser.feed(_decode_document(content))
        pno = 0
        # 다른 절의 내용은 병합하지 않음
        for section, units in groupby(parser.finish(), key=lambda u: u["section"]):
            sentences: list[str] = []
            for unit in units:
                sentences.extend([unit["text"]] if unit["row"] else split_sentences(unit["text"]))
            texts, cut = pack(sentences, size=size, overlap=overlap)
            forced += cut
            for text in texts:
                if len(text) < MIN_CHUNK:
                    continue
                pno += 1
                uid = f"{receipt}:{source_hash}:{name}:{pno}:{text}"
                chunks.append({
                    "chunk_id": hashlib.sha256(uid.encode("utf-8")).hexdigest(),
                    "rcept_no": receipt, "corp_code": manifest["corp_code"],
                    "corp_name": manifest["corp_name"], "stock_code": manifest["stock_code"],
                    "year": manifest["year"], "file_name": name, "section_path": section,
                    "paragraph_no": pno, "text": text, "source_sha256": source_hash,
                    "source_url": SOURCE_URL.format(receipt), "parser_version": PARSER_VERSION,
                })
    return chunks, forced


def drop_near_duplicates(results: list[dict[str, Any]], texts: dict[str, str],
                         *, threshold: float = 0.5) -> list[dict[str, Any]]:
    """상위 결과와 많이 겹치는 청크 제거."""
    def grams(text: str) -> set[str]:
        body = re.sub(r"\s+", "", text)
        return {body[i:i + 20] for i in range(max(1, len(body) - 19))}

    kept: list[tuple[set[str], dict[str, Any]]] = []
    for item in results:
        mine = grams(texts[item["chunk_id"]])
        if all(len(mine & other) / min(len(mine), len(other)) < threshold for other, _ in kept):
            kept.append((mine, item))
    return [item for _, item in kept]
