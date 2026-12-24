"""공시 답변 생성 평가: 응답 여부와 기대 답의 핵심어 포함 여부."""
from __future__ import annotations

import argparse
import csv
import json
import re
import time
from pathlib import Path

from dart_agent.disclosures.filing_answer import answer_from_filing
from dart_agent.disclosures.filing_rag import FilingRagError
from dart_agent.disclosures.vector_search import combined_retriever


def key_terms(expected: str) -> list[str]:
    """기대 답을 쉼표 등으로 나눈 핵심어."""
    parts = re.split(r"[,·()×+]|\s및\s|\s등|와\s|과\s", expected)
    return [p.strip() for p in parts if len(p.strip()) >= 2]


def coverage(answer: str, expected: str) -> float:
    """핵심어의 글자 쌍이 답변에 있는 비율의 평균."""
    norm = lambda s: re.sub(r"[^0-9A-Za-z가-힣]", "", s).casefold()
    body, scores = norm(answer), []
    for term in key_terms(expected):
        clean = norm(term)
        grams = {clean[i:i + 2] for i in range(len(clean) - 1)}
        if grams:
            scores.append(sum(g in body for g in grams) / len(grams))
    return sum(scores) / len(scores) if scores else 0.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="공시 답변 평가")
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/filing_questions_v2.csv"))
    parser.add_argument("--split", choices=("튜닝", "시험"), default="튜닝")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--model")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    with args.cases.open(encoding="utf-8-sig", newline="") as stream:
        cases = [r for r in csv.DictReader(stream) if r["split"] == args.split]
    if args.limit:
        nothing = [c for c in cases if c["type"] == "답없음"]
        cases = [c for c in cases if c["type"] != "답없음"][:args.limit] + nothing
    retriever = combined_retriever(args.data_dir)
    rows = []
    for case in cases:
        started = time.perf_counter()
        try:
            result = answer_from_filing(args.data_dir, case["question"], retriever=retriever,
                                        **({"model": args.model} if args.model else {}))
        except FilingRagError as exc:
            print(f"거부: {case['id']} {exc}")
            result = {"short_answer": "", "evidence": []}
        rows.append({"id": case["id"], "type": case["type"], "question": case["question"].split("기준으로, ")[-1],
                     "expected": case["expected_answer"], "answer": result["short_answer"],
                     "quote": [e["quote"] for e in result["evidence"]],
                     "coverage": coverage(result["short_answer"], case["expected_answer"]),
                     "seconds": time.perf_counter() - started})
    real = [r for r in rows if r["type"] != "답없음"]
    none = [r for r in rows if r["type"] == "답없음"]
    if real:
        answered = [r for r in real if r["answer"]]
        print(f"답변함 {len(answered)}/{len(real)}, 핵심어 60% 이상 포함 "
              f"{sum(r['coverage'] >= .6 for r in real)}/{len(real)}")
    if none:
        print(f"답없음을 바르게 안내 {sum(not r['answer'] for r in none)}/{len(none)}")
    seconds = sorted(r["seconds"] for r in rows)
    print(f"시간 중앙값 {seconds[len(seconds) // 2]:.1f}초, p95 {seconds[int(len(seconds) * .95) - 1]:.1f}초")
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
