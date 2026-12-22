"""상장종목 마스터 검토 보고서 생성"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from dart_agent.processing.listing_audit import (
    CANDIDATE_COLUMNS, NAME_REVIEW_COLUMNS, TYPE_REVIEW_COLUMNS, audit_listings,
)
from dart_agent.storage.files import write_csv, write_json


def _read_links(path: Path) -> list[dict[str, str]]:
    """기존 기업 매핑 CSV 조회"""

    if not path.is_file():
        raise FileNotFoundError(f"기업 매핑 파일 없음: {path}")
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        required = {"base_date", "market", "stock_code", "corp_code", "match_status", "security_type"}
        if not required.issubset(set(reader.fieldnames or [])):
            raise ValueError("기업 매핑 CSV 필수 컬럼 누락")
        return list(reader)


def review(data_dir: Path, base_date: str) -> dict[str, object]:
    """기존 매핑 데이터로 검토 파일 생성"""

    if len(base_date) != 8 or not base_date.isdigit():
        raise ValueError("기준일은 YYYYMMDD 형식 필요")
    source = data_dir / "curated" / "listings" / base_date / "company_links.csv"
    rows = _read_links(source)
    names, types, candidates, report = audit_listings(rows, base_date)
    folder = data_dir / "manifests" / "listings" / base_date / "review"
    write_csv(folder / "name_mismatches.csv", NAME_REVIEW_COLUMNS, names)
    write_csv(folder / "security_type_candidates.csv", TYPE_REVIEW_COLUMNS, types)
    write_csv(folder / "collection_candidates.csv", CANDIDATE_COLUMNS, candidates)
    write_json(folder / "review_summary.json", report)
    return {**report, "name_reviews": names, "output_dir": str(folder)}


def run(argv: list[str] | None = None) -> int:
    """상장종목 검토 실행"""

    parser = argparse.ArgumentParser(description="상장종목 기업명·유형 검토")
    parser.add_argument("--as-of", required=True, help="기준일 YYYYMMDD")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="데이터 폴더")
    args = parser.parse_args(argv)
    try:
        result = review(args.data_dir, args.as_of)
    except (ValueError, OSError, csv.Error) as exc:
        print(f"상장종목 검토 중단: {exc}", file=sys.stderr)
        return 1
    print(
        f"기업명 검토 {result['name_review_count']}건, 종목유형 후보 {result['type_review_count']}건, "
        f"재무수집 후보 {result['collection_candidate_count']}건 "
        f"(유형 확정 {result['confirmed_common_count']}건, 잠정 {result['provisional_count']}건)"
    )
    for row in result["name_reviews"]:
        print(
            f"[검토] {row['market']} {row['stock_code']} | "
            f"DART: {row['dart_corp_name']} | 발행법인: {row['source_corp_name']} | "
            f"종목명: {row['security_name']}"
        )
    print(f"보고서: {result['output_dir']}")
    return 0


def main() -> None:
    """실행 진입점"""

    sys.exit(run())


if __name__ == "__main__":
    main()
