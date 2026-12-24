"""검색 결과를 모은 판정표 생성과 평가셋 반영."""
from __future__ import annotations

import copy
import csv
from pathlib import Path
from typing import Any

from dart_agent.disclosures.filing_rag import load_manifests
from dart_agent.disclosures.retrieval_evaluation import (
    EvaluationError, _load_case_corpus, _positive_ids, _search,
)

FIELDS = ("case_id", "chunk_id", "relevant", "question", "section_path",
          "file_name", "paragraph_no", "text")
MAX_POSITIVES = 20


def build_pool(data_dir: Path, suite: dict[str, Any], *,
               methods: tuple[str, ...] = ("lexical", "hybrid"),
               top_k: int = 5) -> list[dict[str, Any]]:
    """검색기별 상위 문단과 기존 정답의 합집합."""
    data_dir = Path(data_dir)
    manifests = load_manifests(data_dir)
    cache: dict = {}
    rows: list[dict[str, Any]] = []
    for case in suite["cases"]:
        manifest, chunks = _load_case_corpus(data_dir, case, manifests, cache)
        by_id = {chunk["chunk_id"]: chunk for chunk in chunks}
        pooled = _positive_ids(case, chunks)
        for method in methods:
            found = _search(method, chunks, case, manifest["corp_name"], top_k)
            pooled.update(item["chunk_id"] for item in found)
        # 검색기와 순위를 숨기기 위한 ID순 정렬
        for chunk_id in sorted(pooled):
            chunk = by_id[chunk_id]
            rows.append({"case_id": case["id"], "chunk_id": chunk_id, "relevant": "",
                         "question": case["question"], "section_path": chunk["section_path"],
                         "file_name": chunk["file_name"],
                         "paragraph_no": chunk["paragraph_no"], "text": chunk["text"]})
    return rows


def write_pool(rows: list[dict[str, Any]], path: Path) -> None:
    """기존 판정 파일 보호."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def read_pool(path: Path) -> list[dict[str, str]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not set(FIELDS).issubset(reader.fieldnames or ()):
            raise EvaluationError("판정표의 필수 열이 없습니다.")
        return list(reader)


def apply_judgments(suite: dict[str, Any], rows: list[dict[str, str]],
                    label_source: str) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """전체 문단이 판정된 문항만 새 평가셋에 반영."""
    grouped: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        if row["relevant"].strip() not in {"", "0", "1"}:
            raise EvaluationError(f"판정 값은 빈칸, 0, 1만 허용합니다: {row['case_id']}")
        grouped.setdefault(row["case_id"], []).append(row)
    report: dict[str, list[str]] = {"unjudged": [], "no_positive": [], "truncated": []}
    cases = []
    for case in suite["cases"]:
        judged = grouped.get(case["id"], [])
        if not judged or any(not row["relevant"].strip() for row in judged):
            report["unjudged"].append(case["id"])
            continue
        positives = [{"file_name": row["file_name"],
                      "paragraph_no": int(row["paragraph_no"]),
                      "anchor": row["text"][:80]}
                     for row in judged
                     if row["relevant"].strip() == "1" and len(row["text"]) >= 4]
        if not positives:
            report["no_positive"].append(case["id"])
            continue
        if len(positives) > MAX_POSITIVES:
            report["truncated"].append(case["id"])
        cases.append({**copy.deepcopy(case), "positives": positives[:MAX_POSITIVES],
                      "cohort": "pooled_judgment"})
    if not cases:
        raise EvaluationError("판정이 끝난 문항이 없습니다.")
    return {**suite, "label_source": label_source, "cases": cases}, report
