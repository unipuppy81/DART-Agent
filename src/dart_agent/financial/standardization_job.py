"""연간 재무지표 표준화 작업"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from dart_agent.financial.standardization import STANDARD_COLUMNS, standardize_annual_financials
from dart_agent.storage.files import write_csv, write_json


def _read_csv(path: Path) -> list[dict[str, str]]:
    """UTF-8 BOM CSV 불러오기"""

    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def run(argv: list[str] | None = None) -> int:
    """기존 CSV를 기준으로 표준 지표 생성"""

    parser = argparse.ArgumentParser(description="기수집 연간 재무제표 핵심지표 표준화")
    parser.add_argument("--year", type=int, required=True, help="사업연도")
    parser.add_argument("--stock-codes", nargs="+", required=True, help="종목코드")
    parser.add_argument("--report-code", default="11011", choices=["11011"], help="사업보고서")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="데이터 경로")
    args = parser.parse_args(argv)

    master = args.data_dir / "curated" / "companies.csv"
    if not master.exists():
        print(f"기업 목록 없음: {master}", file=sys.stderr)
        return 1
    companies = {}
    for row in _read_csv(master):
        if row.get("stock_code"):
            companies.setdefault(row["stock_code"], []).append(row)

    errors = 0
    for stock_code in dict.fromkeys(args.stock_codes):
        candidates = companies.get(stock_code, [])
        if len(candidates) != 1:
            print(f"종목코드 {stock_code}: 기업 식별 {len(candidates)}건", file=sys.stderr)
            errors += 1
            continue
        company = candidates[0]
        for basis in ("CFS", "OFS"):
            relative = Path(str(args.year)) / args.report_code / company["corp_code"] / f"{basis}.csv"
            source = args.data_dir / "curated" / "full_financials" / relative
            if not source.exists():
                print(f"{company['corp_name']} {basis}: 원본 정제 CSV 없음", file=sys.stderr)
                errors += 1
                continue
            try:
                rows = _read_csv(source)
                output, manifest = standardize_annual_financials(
                    rows, company=company, year=args.year,
                    report_code=args.report_code, financial_basis=basis,
                )
                destination = args.data_dir / "curated" / "standardized_financials" / relative
                report = args.data_dir / "manifests" / "standardized_financials" / relative.with_suffix(".json")
                write_csv(destination, STANDARD_COLUMNS, output)
                write_json(report, manifest)
                print(f"{company['corp_name']}({stock_code}) {basis}: "
                      f"표준화 {len(output)}개, 미매핑 {len(manifest['missing_metrics'])}개, "
                      f"충돌 {len(manifest['ambiguous_metrics'])}개")
            except (ValueError, OSError, csv.Error) as error:
                print(f"{stock_code} {basis}: 표준화 실패: {error}", file=sys.stderr)
                errors += 1
    return 1 if errors else 0


def main() -> None:
    """CLI 실행"""

    sys.exit(run())


if __name__ == "__main__":
    main()
