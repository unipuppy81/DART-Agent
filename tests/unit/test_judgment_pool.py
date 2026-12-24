"""판정표 생성과 평가셋 반영 테스트."""
from __future__ import annotations

import pytest

from dart_agent.disclosures.judgment_pool import (
    apply_judgments, build_pool, read_pool, write_pool,
)
from dart_agent.disclosures.retrieval_evaluation import EvaluationError, evaluate_benchmark
from test_retrieval_evaluation import data


def test_pool_round_trip(tmp_path):
    suite = data(tmp_path)
    rows = build_pool(tmp_path, suite)
    assert len({(r["case_id"], r["chunk_id"]) for r in rows}) == len(rows)
    sheet = tmp_path / "pool.csv"
    write_pool(rows, sheet)
    with pytest.raises(FileExistsError):
        write_pool(rows, sheet)
    judged = read_pool(sheet)
    for row in judged:
        row["relevant"] = "1"
    result, report = apply_judgments(suite, judged, "테스트")
    assert len(result["cases"]) == len(suite["cases"]) and not report["unjudged"]
    evaluate_benchmark(tmp_path, result, top_k=3)


def test_unjudged_and_negative_cases_are_excluded(tmp_path):
    suite = data(tmp_path)
    rows = build_pool(tmp_path, suite)
    first, second = suite["cases"][0]["id"], suite["cases"][1]["id"]
    for row in rows:
        row["relevant"] = "" if row["case_id"] == first else "0" if row["case_id"] == second else "1"
    result, report = apply_judgments(suite, rows, "테스트")
    assert report["unjudged"] == [first] and report["no_positive"] == [second]
    assert len(result["cases"]) == len(suite["cases"]) - 2
    rows[0]["relevant"] = "yes"
    with pytest.raises(EvaluationError):
        apply_judgments(suite, rows, "테스트")
