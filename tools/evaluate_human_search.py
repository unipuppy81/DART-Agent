"""검증된 인간 판정의 문단 ID를 검색 결과와 연결하는 독립 오프라인 평가 도구.

미판정은 오답이 아니다. Precision@K는 해당 질문의 Top-K 전부 판정되었을 때만 산출.
"""
from __future__ import annotations
import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

LABELS = {"1", "0", "partial"}
METHODS = ("lexical", "section_aware", "hybrid")


def load_labels(path: Path) -> dict[tuple[str, str], dict]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"case_id", "chunk_id", "human_label", "label_source", "excerpt"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("인간 판정 CSV의 열이 누락되었습니다.")
        labels = {}
        for row in reader:
            key = (row["case_id"], row["chunk_id"])
            if row["human_label"] not in LABELS or len(row["chunk_id"]) != 64 or key in labels:
                raise ValueError("인간 판정 값·문단 ID·중복 오류")
            labels[key] = row
    if not labels:
        raise ValueError("인간 판정 데이터가 비어 있습니다.")
    return labels


def evaluate(labels: dict, review_path: Path, k: int = 5) -> dict:
    if not 1 <= k <= 8:
        raise ValueError("Top-K는 1~8 범위여야 합니다.")
    with review_path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"case_id", "method", "rank", "chunk_id", "excerpt"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("검색 결과 CSV의 열이 누락되었습니다.")
        groups = defaultdict(dict)
        for row in reader:
            method = row["method"]
            if method not in METHODS:
                continue
            rank = int(row["rank"])
            if not 1 <= rank <= k:
                continue
            key = (row["case_id"], method)
            if rank in groups[key]:
                raise ValueError("중복된 검색 결과 순위")
            groups[key][rank] = row
    cases = []
    for (case_id, method), ranks in sorted(groups.items()):
        judged = 0
        relevant = 0
        partial = 0
        first_direct = None
        verdict_rows = []
        for rank, row in sorted(ranks.items()):
            record = labels.get((case_id, row["chunk_id"]))
            verdict = record["human_label"] if record else None
            if record and record["excerpt"] != row["excerpt"]:
                raise ValueError(f"문단 ID는 같지만 원문 내용이 다릅니다: {case_id} / {rank}")
            if verdict is not None:
                judged += 1
                relevant += int(verdict == "1")
                partial += int(verdict == "partial")
                if verdict == "1" and first_direct is None:
                    first_direct = rank
            verdict_rows.append({"rank": rank, "chunk_id": row["chunk_id"], "human_label": verdict})
        fully_judged = len(ranks) == k and judged == k
        cases.append({"case_id": case_id, "method": method, "retrieved": len(ranks),
                      "judged": judged, "direct": relevant, "partial": partial,
                      "top1_label": next((x["human_label"] for x in verdict_rows if x["rank"] == 1), None),
                      "first_direct_rank_among_judged": first_direct,
                      "precision_at_k": relevant / k if fully_judged else None,
                      "ranked_results": verdict_rows})
    summary = {}
    for method in METHODS:
        subset = [r for r in cases if r["method"] == method]
        reviewed_top1 = [r for r in subset if r["top1_label"] is not None]
        fully = [r["precision_at_k"] for r in subset if r["precision_at_k"] is not None]
        denom = sum(r["judged"] for r in subset)
        summary[method] = {"questions": len(subset), "reviewed_rows": denom,
                           "total_top_k_rows": sum(r["retrieved"] for r in subset),
                           "top1_judged": len(reviewed_top1),
                           "top1_direct_relevance": (sum(r["top1_label"] == "1" for r in reviewed_top1) / len(reviewed_top1)) if reviewed_top1 else None,
                           "top1_direct_count": sum(r["top1_label"] == "1" for r in reviewed_top1),
                           "top1_partial_count": sum(r["top1_label"] == "partial" for r in reviewed_top1),
                           "top1_irrelevant_count": sum(r["top1_label"] == "0" for r in reviewed_top1),
                           "judged_direct_rate": sum(r["direct"] for r in subset) / denom if denom else None,
                           "full_precision_cases": len(fully),
                           "mean_precision_at_k": sum(fully)/len(fully) if fully else None}
    # 같은 질문이 두 검색기에서 모두 1위 판정을 가진 경우에만 직접 비교한다.
    by_case = {(r["case_id"], r["method"]): r for r in cases}
    paired = []
    for case_id in sorted({r["case_id"] for r in cases}):
        left, right = by_case.get((case_id, "lexical")), by_case.get((case_id, "hybrid"))
        if left and right and left["top1_label"] is not None and right["top1_label"] is not None:
            paired.append({"case_id": case_id, "lexical": left["top1_label"], "hybrid": right["top1_label"]})
    return {"labels": len(labels), "k": k, "summary": summary, "paired_top1": paired, "cases": cases,
            "note": "미판정은 부적합이 아니며, 부분 적합은 직접 적합 점수에 포함하지 않았습니다."}


def markdown(result: dict) -> str:
    lines = ["# 인간 판정 기반 검색 품질 평가", "", f"판정 문단 {result['labels']}건 / Top-{result['k']}", "",
             "| 검색기 | 검토된 Top-K 행 / 전체 | 판정된 1위 / 전체 | 1위 직접 적합 | 완전 판정 질문 | Precision@K |",
             "|---|---:|---:|---:|---:|---:|"]
    for key, d in result["summary"].items():
        fmt = lambda v: "측정 불가" if v is None else f"{v:.1%}"
        lines.append(f"| {key} | {d['reviewed_rows']}/{d['total_top_k_rows']} | {d['top1_judged']}/{d['questions']} | {d['top1_direct_count']}/{d['top1_judged']} ({fmt(d['top1_direct_relevance'])}) | {d['full_precision_cases']} | {fmt(d['mean_precision_at_k'])} |")
    lines += ["", f"양쪽 1위가 모두 판정된 공통 질문: {len(result['paired_top1'])}개", "",
              "주의: 46개 문단의 부분 판정으로 전체 Precision@5 또는 전체 기업 검색 정확도를 추정하지 않습니다.",
              "부분 적합은 별도로 표시하고 1위 직접 적합률에는 포함하지 않았습니다."]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="인간 판정 46건을 기존 검색 결과에 연결하여 평가")
    parser.add_argument("--labels", type=Path, default=Path("benchmarks/filing_search_human_judgments.csv"))
    parser.add_argument("--review", type=Path, default=Path("data/evaluation/filing_search_review_extended.csv"))
    parser.add_argument("--output", type=Path, default=Path("data/reports/filing_search_quality/human_review"))
    args = parser.parse_args()
    try:
        result = evaluate(load_labels(args.labels), args.review)
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "evaluation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        (args.output / "evaluation.md").write_text(markdown(result), encoding="utf-8")
        print(markdown(result))
        print(f"보고서: {args.output / 'evaluation.md'}")
        return 0
    except (ValueError, OSError, UnicodeError) as exc:
        print(f"평가 실패: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
