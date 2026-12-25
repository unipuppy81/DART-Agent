"""수집된 전체 재무제표 표준화·검증 배치 실행"""

from __future__ import annotations

import argparse
from pathlib import Path

from dart_agent.financial.batch_quality import process_quality_batch


def main() -> None:
    """기수집 데이터 후처리 실행"""

    parser = argparse.ArgumentParser(description="기수집 전체 재무제표 표준화·검증")
    parser.add_argument("--as-of", required=True, help="상장기업 기준일")
    parser.add_argument("--year", required=True, type=int, help="사업연도")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--report-code", default="11011", choices=("11011", "11014"))
    parser.add_argument("--max-companies", type=int, default=20)
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--execute", action="store_true", help="기본은 미리보기")
    args = parser.parse_args()
    result = process_quality_batch(
        args.data_dir, args.as_of, args.year, args.report_code, ("CFS", "OFS"),
        max_companies=args.max_companies, retry_failed=args.retry_failed, execute=args.execute,
    )
    print(f"표준화·검증 {result['status']}: 대상 {result['touched_companies']}개 기업, {result['counts']}")
    for item in result["preview"]:
        print(f"[예정] {item['corp_name']}({item['corp_code']}) {item['fs_div']}")
    if result["counts"].get("quality_failed"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
