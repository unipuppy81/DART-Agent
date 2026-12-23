"""터미널 전용 사업보고서 원문 검색 품질 벤치마크."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dart_agent.disclosures.retrieval_evaluation import (
    METHODS, AVAILABLE_METHODS, EvaluationError, evaluate_benchmark, export_review_csv,
    load_benchmark, read_judgments, render_markdown, compare_search_methods,
    render_comparison_markdown,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="사업보고서 원문 검색의 질문별 검색 품질 평가")
    parser.add_argument("--benchmark", type=Path, default=Path("benchmarks/filing_search_seed.json"))
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--output-dir", type=Path, default=Path("data/reports/filing_search_quality"))
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--methods", nargs="+", choices=AVAILABLE_METHODS, default=list(METHODS))
    parser.add_argument("--review-out", type=Path, default=None, help="사람 검토용 CSV 생성(기존 파일 덮어쓰기 금지)")
    parser.add_argument("--judgments", type=Path, default=None, help="0/1로 판정한 검토 CSV")
    args = parser.parse_args(argv)
    try:
        suite = load_benchmark(args.benchmark)
        decisions = read_judgments(args.judgments) if args.judgments else None
        result = evaluate_benchmark(args.data_dir, suite, top_k=args.top_k,
                                    methods=tuple(args.methods), judgments=decisions)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        json_path = args.output_dir / "evaluation.json"
        md_path = args.output_dir / "evaluation.md"
        if args.review_out:
            export_review_csv(result, args.review_out)
        json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        md_path.write_text(render_markdown(result), encoding="utf-8")
        if 'lexical' in result['summary'] and 'hybrid' in result['summary']:
            comparison = compare_search_methods(result)
            (args.output_dir / 'comparison.json').write_text(
                json.dumps(comparison, ensure_ascii=False, indent=2) + "\n", encoding='utf-8')
            (args.output_dir / 'comparison.md').write_text(
                render_comparison_markdown(comparison), encoding='utf-8')
    except (EvaluationError, FileExistsError, OSError) as exc:
        print(f"검색 품질 평가 실패: {exc}", file=sys.stderr)
        return 1
    print(f"평가 완료: 질문 {result['case_count']}개 / Top-{args.top_k} / 공시 {result['unique_indexed_receipts']}건")
    for method, summary in result["summary"].items():
        precision = (f"{summary['reviewed_precision_at_k'] * 100:.1f}%"
                     if summary["reviewed_precision_at_k"] is not None else "미평가(사람 판정 필요)")
        print(f"  {method}: Hit@{args.top_k}={summary['hit_rate_at_k'] * 100:.1f}% "
              f"MRR@{args.top_k}={summary['mrr_at_k']:.3f} "
              f"KnownRecall@{args.top_k}={summary['known_positive_recall_at_k'] * 100:.1f}% "
              f"Precision@{args.top_k}={precision} / 초기 정답 미발견 {summary['failures']}건")
    misses = [c for c in result["cases"] if not c["hit_at_k"]]
    low = [c for c in result["cases"] if c["first_relevant_rank"] is not None
           and c["first_relevant_rank"] > 1]
    if misses:
        print("  초기 정답 미발견:", ", ".join(f"{c['id']}({c['method']})" for c in misses))
    if low:
        print("  정답이 2위 이하:", ", ".join(
            f"{c['id']}({c['method']}: {c['first_relevant_rank']}위)" for c in low))
    if 'hybrid' in result['summary'] and 'lexical' in result['summary']:
        base, hybrid = result['summary']['lexical'], result['summary']['hybrid']
        dhit = (hybrid['hit_rate_at_k'] - base['hit_rate_at_k']) * 100
        dmrr = hybrid['mrr_at_k'] - base['mrr_at_k']
        print(f"  하이브리드 - 일반 검색: Hit@{args.top_k} {dhit:+.1f}%p / MRR@{args.top_k} {dmrr:+.3f}")
        if dhit < 0 or dmrr < 0:
            print("  판정: 기준선보다 일부 지표 하락. 일반 검색 기본값 유지.")
        elif dhit > 0 or dmrr > 0:
            print("  판정: 초기 양성 기준 개선. 사용자 판정 전 자동 기본값 전환 금지.")
        else:
            print("  판정: 초기 양성 기준 동률. 일반 검색 기본값 유지.")
    print(f"보고서: {md_path}")
    print(f"상세 JSON: {json_path}")
    if args.review_out:
        print(f"판정 CSV: {args.review_out} (relevant 열 1=관련, 0=무관, 빈칸=미판정)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
