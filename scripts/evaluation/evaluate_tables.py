"""공시 표 검색 평가: 정답 표 순위와 정답 값 표시 여부."""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from dart_agent.disclosures.filing_rag import FilingRagError
from dart_agent.disclosures.table_search import answer_from_tables


def main() -> int:
    parser = argparse.ArgumentParser(description="공시 표 검색 평가")
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/filing_table_questions.csv"))
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    with args.cases.open(encoding="utf-8-sig", newline="") as file:
        cases = list(csv.DictReader(file))
    top1 = top3 = shown = 0
    for case in cases:
        try:
            result = answer_from_tables(args.data_dir, case["question"])
        except FilingRagError as exc:
            print(f"{case['id']} 오류: {exc}")
            continue
        keys = [(m["file_name"], str(m["table_no"])) for m in result["matches"]]
        expected = (case["file_name"], case["table_no"])
        first, within = keys[:1] == [expected], expected in keys
        value = case["expected_value"] in result["answer"].split("위치:")[0]
        top1, top3, shown = top1 + first, top3 + within, shown + value
        if not (first and value):
            print(f"{case['id']} 1위={first} 3위안={within} 값표시={value} {case['question']}")
    total = len(cases)
    print(f"정답 표 1위 {top1}/{total}, 3위 안 {top3}/{total}, 답에 정답 값 {shown}/{total}")
    print(f"확인 표시가 있는 문항 {sum(bool(c['human_check'].strip()) for c in cases)}/{total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
