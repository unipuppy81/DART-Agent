"""결합 검색 후보의 재정렬 전후 비교."""
from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

from compare_retrieval import load_cases
from dart_agent.disclosures.evidence_gold import evidence_keys, is_positive
from dart_agent.disclosures.filing_rag import load_manifests, search_chunks
from dart_agent.disclosures.rerank import rerank_chunks
from dart_agent.disclosures.retrieval_evaluation import _lexical_query, _load_case_corpus
from dart_agent.disclosures.vector_search import (
    COMBINED_RRF_K, LEXICAL_DEPTH, LEXICAL_WEIGHT, SEARCH_MODEL, VECTOR_DEPTH,
    Embedder, fuse_rankings, rank_by_vector,
)

CUTOFFS = (1, 4, 5)


def first_hit(chunks: list[dict], keys: list) -> int | None:
    return next((i for i, c in enumerate(chunks, 1) if is_positive(c["text"], keys)), None)


def summarize(ranks: list[int | None]) -> dict:
    result = {f"hit{k}": statistics.mean(bool(r and r <= k) for r in ranks) for k in CUTOFFS}
    result["mrr5"] = statistics.mean(1 / r if r and r <= 5 else 0.0 for r in ranks)
    return {"n": len(ranks), **result}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="재정렬 전후 비교")
    parser.add_argument("--benchmark", type=Path, nargs="+",
                        default=[Path("benchmarks/filing_questions_v2.csv"),
                                 Path("benchmarks/filing_questions_hard.csv")])
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--output", type=Path,
                        default=Path("data/reports/filing_search_quality/rerank_comparison.json"))
    args = parser.parse_args(argv)

    manifests = load_manifests(args.data_dir)
    cache: dict = {}
    embedder = Embedder(SEARCH_MODEL, args.data_dir / "curated" / "embeddings" / f"{SEARCH_MODEL}.sqlite")
    report = {}
    for path in args.benchmark:
        cases = load_cases(path)
        ranks: dict[str, dict] = {"재정렬 전": {}, "재정렬 후": {}}
        seconds, sizes = [], []
        for case in cases:
            manifest, chunks = _load_case_corpus(args.data_dir, case, manifests, cache)
            by_id = {c["chunk_id"]: c for c in chunks}
            query = _lexical_query(case, manifest["corp_name"])
            lexical = [r["chunk_id"] for r in search_chunks(chunks, query, top_k=LEXICAL_DEPTH)]
            vector = rank_by_vector(embedder.query(query), embedder.documents(chunks),
                                    list(by_id), top_k=VECTOR_DEPTH)
            found = fuse_rankings([lexical, vector], top_k=LEXICAL_DEPTH + VECTOR_DEPTH,
                                  k=COMBINED_RRF_K, weights=[LEXICAL_WEIGHT, 1.0])
            candidates = [by_id[cid] for cid in found]
            started = time.perf_counter()
            ordered = rerank_chunks(query, candidates)
            seconds.append(time.perf_counter() - started)
            sizes.append(len(candidates))
            keys = evidence_keys([case["evidence"]])
            ranks["재정렬 전"][case["id"]] = first_hit(candidates, keys)
            ranks["재정렬 후"][case["id"]] = first_hit(ordered, keys)
        summary = {name: {split: summarize([rows[c["id"]] for c in cases if c["split"] == split])
                          for split in ("튜닝", "시험")} for name, rows in ranks.items()}
        report[path.stem] = {"summary": summary, "ranks": ranks,
                             "seconds_mean": statistics.mean(seconds), "seconds_max": max(seconds),
                             "candidates_mean": statistics.mean(sizes)}
        print(f"\n== {path.stem} 후보 {statistics.mean(sizes):.1f}개, "
              f"재정렬 평균 {statistics.mean(seconds):.2f}초 최대 {max(seconds):.2f}초")
        for name, groups in summary.items():
            print(name + " | " + " | ".join(
                f"{split}({v['n']}) h1={v['hit1']:.1%} h4={v['hit4']:.1%} h5={v['hit5']:.1%} "
                f"mrr={v['mrr5']:.3f}" for split, v in groups.items()))
    embedder.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
