"""재무지표 정합성 검사 실행"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from dart_agent.financial.validation import validate_annual_financials
from dart_agent.storage.files import write_json


def _read_csv(path: Path) -> list[dict[str, str]]:
    """CSV 원본 읽기"""

    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def run(argv: list[str] | None = None) -> int:
    """기업별 연결·별도 재무지표 검사"""

    parser = argparse.ArgumentParser(description="OpenDART 연간 재무지표 정합성 검사")
    parser.add_argument("--year", type=int, required=True, help="사업연도")
    parser.add_argument("--stock-codes", nargs="+", required=True, help="종목코드")
    parser.add_argument("--report-code", choices=["11011"], default="11011", help="사업보고서 코드")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="데이터 경로")
    parser.add_argument("--skip-raw-check", action="store_true", help="원본 JSON 해시 검사 생략")
    args = parser.parse_args(argv)

    master = args.data_dir / "curated" / "companies.csv"
    if not master.exists():
        print(f"기업 목록 없음: {master}", file=sys.stderr)
        return 1
    companies: dict[str, list[dict[str, str]]] = {}
    for company in _read_csv(master):
        if company.get("stock_code"):
            companies.setdefault(company["stock_code"], []).append(company)

    failures = 0
    for stock_code in dict.fromkeys(args.stock_codes):
        candidates = companies.get(stock_code, [])
        if len(candidates) != 1:
            print(f"{stock_code}: 기업 식별 {len(candidates)}건", file=sys.stderr)
            failures += 1
            continue
        company = candidates[0]
        for basis in ("CFS", "OFS"):
            relative = Path(str(args.year)) / args.report_code / company["corp_code"] / f"{basis}.csv"
            full_path = args.data_dir / "curated" / "full_financials" / relative
            standard_path = args.data_dir / "curated" / "standardized_financials" / relative
            missing = [str(path) for path in (full_path, standard_path) if not path.exists()]
            if missing:
                print(f"{company['corp_name']} {basis}: 필수 CSV 없음: {', '.join(missing)}", file=sys.stderr)
                failures += 1
                continue
            try:
                raw_dir = None if args.skip_raw_check else (
                    args.data_dir / "raw" / "full_financials" / str(args.year)
                    / args.report_code / company["corp_code"] / basis
                )
                report = validate_annual_financials(
                    _read_csv(full_path), _read_csv(standard_path),
                    company=company, year=args.year, report_code=args.report_code,
                    financial_basis=basis, raw_dir=raw_dir,
                )
                target = args.data_dir / "manifests" / "financial_validation" / relative.with_suffix(".json")
                write_json(target, report)
                print(
                    f"{company['corp_name']}({stock_code}) {basis}: {report['status']}, "
                    f"오류 {report['error_count']}건, 경고 {report['warning_count']}건, "
                    f"자산검증 {report['balance_sheet']['status']}"
                )
                if report["status"] == "fail":
                    for issue in report["issues"]:
                        if issue["severity"] == "error":
                            print(f"  {issue['code']}: {issue['detail']}", file=sys.stderr)
                    failures += 1
            except (ValueError, OSError, csv.Error) as exc:
                print(f"{stock_code} {basis}: 검증 실패: {exc}", file=sys.stderr)
                failures += 1
    return 1 if failures else 0


def main() -> None:
    """CLI 진입점"""

    sys.exit(run())


if __name__ == "__main__":
    main()
