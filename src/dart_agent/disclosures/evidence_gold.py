"""청킹과 무관한 근거 문장 기반 정답."""
from __future__ import annotations

import re
from typing import Any, Iterable

from dart_agent.disclosures.chunking import split_sentences

MIN_EVIDENCE = 30
MIN_FRAGMENT = 60


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text)


def evidence_keys(evidence: Iterable[str]) -> list[tuple[str, list[str]]]:
    """근거별 (전체 본문, 대조할 문장) 목록."""
    keys = []
    for text in evidence:
        sentences = [_norm(s) for s in split_sentences(text)]
        keys.append((_norm(text), [s for s in sentences if len(s) >= MIN_EVIDENCE] or [_norm(text)]))
    return keys


def is_positive(chunk_text: str, keys: list[tuple[str, list[str]]]) -> bool:
    """근거 문장을 담았거나 근거의 일부인 청크."""
    body = _norm(chunk_text)
    return any(any(s in body for s in sentences) or (len(body) >= MIN_FRAGMENT and body in full)
               for full, sentences in keys)


def positive_evidence(case: dict[str, Any], chunks: list[dict[str, Any]]) -> list[str]:
    """문단 번호로 지정된 정답의 본문."""
    by_location = {(c["file_name"], c["paragraph_no"]): c["text"] for c in chunks}
    return [by_location[(p["file_name"], p["paragraph_no"])] for p in case["positives"]]
