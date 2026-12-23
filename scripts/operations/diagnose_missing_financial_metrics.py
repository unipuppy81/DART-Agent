"""누락 재무지표를 원본 계정과 대조하는 읽기 전용 CLI."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from dart_agent.operations.financial_missing_diagnosis import (  # noqa: E402
    DiagnosisInputError, diagnose, save_report,
)


def normalize_review_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """검토 결과 CSV와 이전 작업 대기열 CSV의 상태 필드 차이를 흡수한다.

    검토 CSV는 quality_status를 저장하지 않으므로 action에서 검증 상태를
    복원한다. 이미 상태가 있다면 일치 여부를 검사한다.
    """
    required = {"corp_code", "corp_name", "fs_div", "year", "reprt_code", "action", "issues"}
    if not rows or not required.issubset(rows[0]):
        raise DiagnosisInputError("품질 검토 CSV 컬럼 누락: " + ", ".join(sorted(required - set(rows[0] if rows else {}))))
    expected = {"REVIEW_FAIL": "fail", "REVIEW_WARNING": "warning"}
    for index, row in enumerate(rows, 1):
        action = (row.get("action") or "").strip()
        if action not in expected:
            raise DiagnosisInputError(f"품질 검토 CSV 작업 상태 오류: {index}행 {action!r}")
        status = (row.get("quality_status") or "").strip()
        if status and status != expected[action]:
            raise DiagnosisInputError(f"품질 검토 CSV 품질 상태 불일치: {index}행 {status!r}/{action!r}")
        row["quality_status"] = expected[action]
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="재무지표 누락 원인 분석 (읽기 전용)")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--review-csv", type=Path, help="품질 검토 CSV (미지정 시 최신 파일)")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "data/reports/financial_missing_diagnosis")
    args = parser.parse_args()
    try:
        path = args.review_csv
        if path is None:
            candidates = sorted((args.data_dir / "reports/financial_quality_review").glob("financial_quality_review_*.csv"))
            if not candidates:
                raise DiagnosisInputError("품질 검토 CSV 없음. review_financial_quality.py를 먼저 실행하세요.")
            path = candidates[-1]
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        rows = normalize_review_rows(rows)
        summary, cases = diagnose(args.data_dir, rows, progress=lambda n: print(f"  원인 분류 {n}건", flush=True))
        print(f"missing_metrics 포함 작업 {summary['review_tasks_with_missing_metrics']}건")
        print(f"누락 지표 항목 {summary['missing_metric_instances']}개 | 분류: {summary['classifications']}")
        for ext, out in save_report(args.output_dir, summary, cases).items():
            print(f"결과 {ext}: {out}")
        return 0
    except (DiagnosisInputError, OSError, ValueError, csv.Error) as exc:
        print(f"누락 지표 진단 실패: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
