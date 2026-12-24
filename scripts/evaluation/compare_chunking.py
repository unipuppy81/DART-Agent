"""청킹 설정별 검색 품질 비교. 기존 색인은 읽기만 함."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import statistics
from pathlib import Path

from dart_agent.disclosures.chunking import build_chunks, drop_near_duplicates
from dart_agent.disclosures.evidence_gold import evidence_keys, is_positive, positive_evidence
from dart_agent.disclosures.filing_rag import load_manifests
from dart_agent.disclosures.retrieval_evaluation import _load_case_corpus, _search, load_benchmark

TOP_K = 5
BUDGET = 3000


def split_companies(cases: list[dict]) -> set[str]:
    """기업 단위 분할: 해시순 절반을 튜닝용으로 사용."""
    codes = sorted({c["corp_code"] for c in cases},
                   key=lambda code: hashlib.sha256(code.encode()).hexdigest())
    return set(codes[:len(codes) // 2])


def build_gold(data_dir: Path, suite: dict, review: Path | None, manifests: list, cache: dict) -> dict:
    gold = {c["id"]: {"consensus": positive_evidence(c, _load_case_corpus(data_dir, c, manifests, cache)[1])}
            for c in suite["cases"]}
    if review and review.is_file():
        with review.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                # 근거 문장으로 자동 판정된 행은 정답 범위를 넓히지 않음
                if row["ai_label"] == "1" and row.get("basis") != "근거문장":
                    gold[row["case_id"]].setdefault("ai", []).append(row.get("evidence") or row["text"])
    return gold


def score_case(chunks: list, case: dict, company: str, method: str, keys: list,
               *, dedupe: bool, context: bool) -> dict:
    searchable = chunks if context else [{**c, "section_path": ""} for c in chunks]
    texts = {c["chunk_id"]: c["text"] for c in chunks}
    found = _search(method, searchable, case, company, 8)
    if dedupe:
        found = drop_near_duplicates(found, texts)
    hits = [is_positive(texts[item["chunk_id"]], keys) for item in found]
    first = next((i for i, hit in enumerate(hits[:TOP_K], 1) if hit), None)
    used, within = 0, False
    for item, hit in zip(found, hits):
        used += len(texts[item["chunk_id"]])
        if used > BUDGET:
            break
        within = within or hit
    return {"hit": first is not None, "rr": 1 / first if first else 0.0, "budget": within}


def mean(rows: list[dict], key: str) -> float:
    return statistics.mean(r[key] for r in rows) if rows else 0.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="청킹 설정 비교")
    parser.add_argument("--benchmark", type=Path,
                        default=Path("data/archive/filing_search_expert_consensus.json"))
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--review", type=Path,
                        default=Path("data/evaluation/filing_judgment_review.csv"))
    parser.add_argument("--output", type=Path,
                        default=Path("data/reports/chunking/comparison.json"))
    args = parser.parse_args(argv)

    suite = load_benchmark(args.benchmark)
    cases = suite["cases"]
    manifests = load_manifests(args.data_dir)
    cache: dict = {}
    gold = build_gold(args.data_dir, suite, args.review, manifests, cache)
    tuning = split_companies(cases)
    archives = {}
    for receipt, (manifest, _) in cache.items():
        path = args.data_dir / "raw" / "disclosure_documents" / receipt / (manifest["source_sha256"] + ".zip")
        archives[receipt] = path.read_bytes()

    corpora: dict[tuple, tuple[dict, int]] = {}

    def corpus(config):
        if config is None:
            return {r: rows for r, (_, rows) in cache.items()}, 0
        if config not in corpora:
            built, forced = {}, 0
            for receipt, (manifest, _) in cache.items():
                built[receipt], cut = build_chunks(archives[receipt], manifest, size=config[0],
                                                   overlap=config[1], keep_tables=config[2])
                forced += cut
            corpora[config] = (built, forced)
        return corpora[config]

    def run(name, config, *, dedupe=False, context=True):
        built, forced = corpus(config)
        lengths = [len(c["text"]) for rows in built.values() for c in rows]
        result = {"name": name, "chunks": len(lengths), "forced_splits": forced,
                  "under_60": sum(n < 60 for n in lengths) / len(lengths), "scores": {}}
        for labels in ("consensus", "ai"):
            for method in ("lexical", "hybrid"):
                rows = {"tune": [], "test": []}
                for case in cases:
                    if labels not in gold[case["id"]]:
                        continue
                    group = "tune" if case["corp_code"] in tuning else "test"
                    rows[group].append(score_case(
                        built[case["rcept_no"]], case, cache[case["rcept_no"]][0]["corp_name"],
                        method, evidence_keys(gold[case["id"]][labels]),
                        dedupe=dedupe, context=context))
                rows["all"] = rows["tune"] + rows["test"]
                result["scores"][f"{labels}/{method}"] = {
                    group: {"n": len(v), "hit5": mean(v, "hit"), "mrr5": mean(v, "rr"),
                            "hit_budget": mean(v, "budget")} for group, v in rows.items()}
        print(name, "done", flush=True)
        return result

    results = [run("baseline", None)]
    grid = [(size, overlap, False) for size in (400, 700, 950) for overlap in (0, 1, 2)]
    for config in grid:
        results.append(run(f"size{config[0]}-overlap{config[1]}", config))

    def tune_score(result):
        values = [result["scores"][key]["tune"] for key in ("consensus/lexical", "consensus/hybrid")]
        return (mean(values, "hit_budget"), mean(values, "mrr5"))

    best = max(range(len(grid)), key=lambda i: tune_score(results[i + 1]))
    size, overlap, _ = grid[best]
    results.append(run("best+dedupe", (size, overlap, False), dedupe=True))
    results.append(run("best-no-section", (size, overlap, False), context=False))
    results.append(run("best+tables", (size, overlap, True)))
    results.append(run("best+tables+dedupe", (size, overlap, True), dedupe=True))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(
        {"selected": {"size": size, "overlap": overlap}, "budget_chars": BUDGET,
         "results": results}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    gold_path = args.output.with_name("evidence_gold.json")
    gold_path.write_text(json.dumps(gold, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"선택: size={size} overlap={overlap}")
    for result in results:
        print(f"\n{result['name']}: chunks={result['chunks']} under60={result['under_60']:.1%} "
              f"forced={result['forced_splits']}")
        for key, groups in result["scores"].items():
            print("  " + key + " | " + " | ".join(
                f"{g}({v['n']}) h5={v['hit5']:.1%} mrr={v['mrr5']:.3f} h3k={v['hit_budget']:.1%}"
                for g, v in groups.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
