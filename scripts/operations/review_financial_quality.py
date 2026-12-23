"""재무 데이터 품질 검토 품질 검토 목록 생성 CLI."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from dart_agent.operations.financial_quality_review import (  # noqa: E402
    ReviewInputError, build_review, load_review_queue, write_review,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="재무 데이터 운영 품질 검토 대기열 생성 (읽기 전용)")
    parser.add_argument("--coverage-csv", type=Path, help="재무 데이터 커버리지 _work_queue.csv 경로 (생략하면 최신 파일)")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "data/reports/financial_quality_review")
    args = parser.parse_args()
    try:
        csv_file = args.coverage_csv
        if csv_file is None:
            matches = sorted((args.data_dir / "reports" / "financial_coverage").glob("financial_coverage_*_work_queue.csv"))
            if not matches:
                raise ReviewInputError("재무 데이터 커버리지 work_queue.csv 없음. 재무 데이터 운영 점검기를 먼저 실행하세요.")
            csv_file = matches[-1]
        cases = load_review_queue(csv_file)
        print(f"재무 데이터 품질 검토 검토 대상 {len(cases)}건 | 입력 {csv_file}", flush=True)
        report, details = build_review(args.data_dir, cases,
                                       progress=lambda i, total: print(f"  검토 분류 {i}/{total}", flush=True))
        outputs = write_review(args.output_dir, report, details)
        print(f"조치 상태: {report['actions']}")
        print(f"증거 상태: {report['evidence_status']}")
        print(f"오류 유형: {report['issue_counts']}")
        for name, path in outputs.items():
            print(f"결과 {name}: {path}")
        if report["evidence_status"].get("OK", 0) != report["review_tasks"]:
            print("주의: 증거 파일 일부가 누락·불일치합니다. 검토 전에 확인하세요.")
        return 0
    except (ReviewInputError, OSError) as exc:
        print(f"재무 데이터 품질 검토 분석 실패: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
