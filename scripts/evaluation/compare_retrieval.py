"""단어 검색, 벡터 검색, 결합 검색 비교. 기존 색인은 읽기만 함."""
from __future__ import annotations

import argparse
import csv
import json
import statistics
from pathlib import Path

from dart_agent.disclosures.chunking import build_chunks
from dart_agent.disclosures.evidence_gold import evidence_keys, is_positive
from dart_agent.disclosures.filing_rag import load_manifests, search_chunks
from dart_agent.disclosures.retrieval_evaluation import _lexical_query, _load_case_corpus
from dart_agent.disclosures.vector_search import Embedder, fuse_rankings, rank_by_vector

TOP_K = 5
BUDGET = 3000
LEXICAL_DEPTH = 8
VECTOR_DEPTH = 20
CORPORA = {"기존": None, "400자": 400, "950자": 950}
WEIGHTS = (0.25, 0.5, 0.75, 1.0)
RRF_KS = (10, 60)


def load_cases(path: Path) -> list[dict]:
    """답이 있는 문항만 사용."""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return [{**row, "year": int(row["year"])} for row in csv.DictReader(stream)
                if row["type"] != "답없음"]


def score(found: list[str], texts: dict[str, str], keys: list) -> dict:
    hits = [is_positive(texts[cid], keys) for cid in found]
    first = next((i for i, hit in enumerate(hits[:TOP_K], 1) if hit), None)
    used, within = 0, False
    for cid, hit in zip(found, hits):
        used += len(texts[cid])
        if used > BUDGET:
            break
        within = within or hit
    return {"hit": first is not None, "rr": 1 / first if first else 0.0, "budget": within}


def summarize(results: dict[str, dict], cases: list[dict]) -> dict:
    summary = {}
    for split in ("튜닝", "시험"):
        rows = [results[c["id"]] for c in cases if c["split"] == split]
        summary[split] = {"n": len(rows), **{key: statistics.mean(r[key] for r in rows) if rows else 0.0
                                             for key in ("hit", "rr", "budget")}}
    return summary


def select_config(report: dict) -> list[dict]:
    """튜닝 문항만 사용: 평가셋별 Hit@5 평균, 동률이면 MRR 평균 순."""
    labels = next(iter(report.values()))["summary"]
    ranked = []
    for label in labels:
        tune = [result["summary"][label]["튜닝"] for result in report.values()]
        ranked.append({"label": label, "hit": statistics.mean(t["hit"] for t in tune),
                       "rr": statistics.mean(t["rr"] for t in tune)})
    return sorted(ranked, key=lambda r: (-r["hit"], -r["rr"], r["label"]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="검색 방식 비교")
    parser.add_argument("--benchmark", type=Path, nargs="+",
                        default=[Path("benchmarks/filing_questions_v2.csv"),
                                 Path("benchmarks/filing_questions_hard.csv")])
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--models", nargs="+", default=["bge-m3", "embeddinggemma"])
    parser.add_argument("--output", type=Path,
                        default=Path("data/reports/filing_search_quality/retrieval_comparison.json"))
    args = parser.parse_args(argv)

    manifests = load_manifests(args.data_dir)
    cache: dict = {}
    corpora: dict[tuple[str, str], list] = {}
    embedders = {m: Embedder(m, args.data_dir / "curated" / "embeddings" / f"{m.replace(':', '_')}.sqlite")
                 for m in args.models}

    def corpus(case: dict, name: str) -> tuple[str, list]:
        manifest, base = _load_case_corpus(args.data_dir, case, manifests, cache)
        key = (case["rcept_no"], name)
        if key not in corpora:
            if CORPORA[name] is None:
                corpora[key] = base
            else:
                archive = (args.data_dir / "raw" / "disclosure_documents" / case["rcept_no"] /
                           f"{manifest['source_sha256']}.zip")
                corpora[key] = build_chunks(archive.read_bytes(), manifest,
                                            size=CORPORA[name], overlap=1)[0]
        return manifest["corp_name"], corpora[key]

    # 모델 교체를 줄이기 위해 문단을 모델별로 먼저 임베딩
    every = {c["rcept_no"]: c for path in args.benchmark for c in load_cases(path)}
    chunks_all = [chunk for case in every.values() for name in CORPORA for chunk in corpus(case, name)[1]]
    for model, embedder in embedders.items():
        for start in range(0, len(chunks_all), 2000):
            embedder.documents(chunks_all[start:start + 2000])
            print(f"임베딩 {model} {min(start + 2000, len(chunks_all))}/{len(chunks_all)}", flush=True)

    report = {}
    for path in args.benchmark:
        cases = load_cases(path)
        results: dict[str, dict] = {}
        top: dict[str, dict] = {}
        for name in CORPORA:
            for number, case in enumerate(cases, 1):
                company, chunks = corpus(case, name)
                texts = {c["chunk_id"]: c["text"] for c in chunks}
                ids = list(texts)
                keys = evidence_keys([case["evidence"]])
                query = _lexical_query(case, company)
                lexical = [r["chunk_id"] for r in search_chunks(chunks, query, top_k=LEXICAL_DEPTH)]
                rankings = {"단어": lexical}
                for model, embedder in embedders.items():
                    vectors = embedder.documents(chunks)
                    found = rank_by_vector(embedder.query(query), vectors,
                                           [c["chunk_id"] for c in chunks], top_k=VECTOR_DEPTH)
                    rankings[f"벡터:{model}"] = found
                    for k in RRF_KS:
                        for weight in WEIGHTS:
                            rankings[f"결합:{model}:w{weight}:k{k}"] = fuse_rankings(
                                [lexical, found], top_k=LEXICAL_DEPTH, k=k, weights=[weight, 1.0])
                for method, found in rankings.items():
                    label = f"{name}/{method}"
                    results.setdefault(label, {})[case["id"]] = score(found[:LEXICAL_DEPTH], texts, keys)
                    top.setdefault(label, {})[case["id"]] = [texts[c] for c in found[:TOP_K] if c in ids]
                if number % 20 == 0:
                    print(f"{path.stem} {name} {number}/{len(cases)}", flush=True)
        summary = {label: summarize(rows, cases) for label, rows in results.items()}
        report[path.stem] = {"summary": summary, "cases": results, "top5": top}
        print(f"\n== {path.stem}")
        for label, groups in summary.items():
            print(label + " | " + " | ".join(
                f"{split}({v['n']}) h5={v['hit']:.1%} mrr={v['rr']:.3f} h3k={v['budget']:.1%}"
                for split, v in groups.items()))

    for embedder in embedders.values():
        embedder.close()
    ranking = select_config(report)
    print("\n== 튜닝 문항 기준 순위")
    for row in ranking[:8]:
        groups = " | ".join(f"{name} 시험 h5={r['summary'][row['label']]['시험']['hit']:.1%} "
                            f"mrr={r['summary'][row['label']]['시험']['rr']:.3f}"
                            for name, r in report.items())
        print(f"{row['label']} 튜닝평균 h5={row['hit']:.1%} mrr={row['rr']:.3f} | {groups}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
