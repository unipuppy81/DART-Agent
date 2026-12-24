"""공시 검색 판정표 생성(build)과 평가셋 반영(apply)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dart_agent.disclosures.judgment_pool import (
    apply_judgments, build_pool, read_pool, write_pool,
)
from dart_agent.disclosures.retrieval_evaluation import EvaluationError, load_benchmark


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="공시 검색 관련성 판정")
    parser.add_argument("command", choices=("build", "apply"))
    parser.add_argument("--benchmark", type=Path,
                        default=Path("data/archive/filing_search_expert_consensus.json"))
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--sheet", type=Path, default=Path("data/evaluation/filing_judgment_pool.csv"))
    parser.add_argument("--out", type=Path, default=Path("benchmarks/filing_search_pooled.json"))
    parser.add_argument("--label-source", help="판정자와 판정 방식 (apply 필수)")
    args = parser.parse_args(argv)
    if args.command == "apply" and not args.label_source:
        parser.error("apply에는 --label-source가 필요합니다.")
    try:
        suite = load_benchmark(args.benchmark)
        if args.command == "build":
            rows = build_pool(args.data_dir, suite)
            write_pool(rows, args.sheet)
            print(f"판정표: {args.sheet} / {len(suite['cases'])}문항 {len(rows)}문단")
            return 0
        result, report = apply_judgments(suite, read_pool(args.sheet), args.label_source)
        with args.out.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        print(f"평가셋: {args.out} / {len(result['cases'])}문항")
        for reason, ids in report.items():
            if ids:
                print(f"  {reason}: {len(ids)}건 {', '.join(ids)}")
        return 0
    except (EvaluationError, OSError, ValueError) as exc:
        print(f"실패: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
