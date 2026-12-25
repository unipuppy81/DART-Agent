"""상장기업 수집대상 선정 보고서 실행"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any

from dart_agent.clients.public_data import validate_base_date
from dart_agent.processing.listing_selection import (
    COMPANY_MASTER_COLUMNS, QUEUE_COLUMNS, SECURITY_DECISION_COLUMNS, TYPE_DETAIL_COLUMNS,
    select_listing_companies,
)
from dart_agent.storage.files import write_csv, write_json


REQUIRED_SOURCE_COLUMNS = {
    "base_date", "market", "stock_code", "corp_code", "corp_name", "match_status",
    "security_type", "isu_nm", "isu_cd", "source_sha256",
}
REQUIRED_CANDIDATE_COLUMNS = {"market", "stock_code", "type_review_reason"}
REQUIRED_POLICY = {
    "preferred_security": "EXCLUDE_SECURITY_ONLY",
    "spac": "HOLD_IF_CANDIDATE_EXCLUDE_IF_CONFIRMED",
    "reit": "HOLD_IF_CANDIDATE_EXCLUDE_IF_CONFIRMED",
    "etf_etn": "EXCLUDE_IF_CONFIRMED_HOLD_IF_CANDIDATE",
    "name_mismatch": "HOLD",
    "unknown_share_type": "PROVISIONAL",
    "multiple_primary_candidates": "HOLD",
    "allow_provisional_queue_by_default": False,
}


def _read_csv(path: Path, required: set[str]) -> list[dict[str, str]]:
    """CSV 헤더와 행 읽기"""

    if not path.is_file():
        raise FileNotFoundError(f"입력 파일 없음: {path}")
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if not required.issubset(reader.fieldnames or []):
            raise ValueError(f"입력 CSV 컬럼 누락: {path}")
        return list(reader)


def _load_policy(path: Path) -> dict[str, Any]:
    """정책 버전과 보수적 분류 규칙 검사"""

    if not path.is_file():
        raise FileNotFoundError(f"정책 파일 없음: {path}")
    with path.open(encoding="utf-8") as file:
        policy = json.load(file)
    if not isinstance(policy, dict) or not policy.get("policy_version"):
        raise ValueError("수집 정책 버전 누락")
    if policy.get("markets") != ["KOSPI", "KOSDAQ"]:
        raise ValueError("지원 시장 정책 불일치")
    for key, value in REQUIRED_POLICY.items():
        if policy.get(key) != value:
            raise ValueError(f"미지원 정책 설정: {key}")
    return policy


CONFIRMED_NAMES_PATH = Path("configs/listing_confirmed_names.json")


def _confirmed_names(path: Path) -> frozenset[tuple[str, str]]:
    """법인등록번호까지 같아 동일 회사로 확인한 목록"""

    if not path.is_file():
        return frozenset()
    rows = json.loads(path.read_text(encoding="utf-8"))
    return frozenset((row["corp_code"], row["stock_code"]) for row in rows)


def select(
    data_dir: Path,
    base_date: str,
    policy_path: Path,
    *,
    include_provisional: bool = False,
) -> dict[str, Any]:
    """기존 수집 결과로 기업 단위 목록 생성"""

    validate_base_date(base_date)
    policy = _load_policy(policy_path)
    listing_folder = data_dir / "curated" / "listings" / base_date
    review_folder = data_dir / "manifests" / "listings" / base_date / "review"
    rows = _read_csv(listing_folder / "company_links.csv", REQUIRED_SOURCE_COLUMNS)
    previous = _read_csv(review_folder / "security_type_candidates.csv", REQUIRED_CANDIDATE_COLUMNS)
    details, decisions, companies, queue, report = select_listing_companies(
        rows, previous, base_date,
        include_provisional=include_provisional,
        policy_version=policy["policy_version"],
        confirmed_names=_confirmed_names(CONFIRMED_NAMES_PATH),
    )
    output = data_dir / "manifests" / "listings" / base_date / "selection"
    write_csv(output / "type_candidate_details.csv", TYPE_DETAIL_COLUMNS, details)
    write_csv(output / "security_decisions.csv", SECURITY_DECISION_COLUMNS, decisions)
    write_csv(listing_folder / "company_master.csv", COMPANY_MASTER_COLUMNS, companies)
    write_csv(output / "company_collection_queue.csv", QUEUE_COLUMNS, queue)
    write_json(output / "selection_summary.json", report)
    return {**report, "output_dir": str(output), "master_path": str(listing_folder / "company_master.csv")}


def run(argv: list[str] | None = None) -> int:
    """기업 단위 수집대상 선정 실행"""

    parser = argparse.ArgumentParser(description="상장종목 유형 검토 및 기업별 재무수집 목록 선정")
    parser.add_argument("--as-of", required=True, help="기준일 YYYYMMDD")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="기존 데이터 경로")
    parser.add_argument(
        "--policy", type=Path, default=Path("configs/listing_collection_policy.json"),
        help="수집 정책 JSON 경로",
    )
    parser.add_argument(
        "--include-provisional", action="store_true", help="잠정 기업도 수집 대기열에 포함",
    )
    args = parser.parse_args(argv)
    try:
        result = select(
            args.data_dir, args.as_of, args.policy,
            include_provisional=args.include_provisional,
        )
    except (ValueError, OSError, csv.Error, json.JSONDecodeError) as exc:
        print(f"기업 수집대상 선정 중단: {exc}", file=sys.stderr)
        return 1
    print(f"종목유형 검토 {result['source_review_candidates']}건, 유형별 {result['type_candidate_counts']}")
    print(f"기업 기준 {result['unique_mapped_companies']}개, 상태별 {result['company_status_counts']}")
    print(
        f"재무수집 대기열 {result['queue_count']}개 "
        f"(잠정 포함: {'예' if result['queue_includes_provisional'] else '아니요'})"
    )
    if result["new_type_candidates_outside_previous_review"]:
        print(f"기존 검토 목록 밖 신규 유형 후보 {result['new_type_candidates_outside_previous_review']}건")
    print(f"상세 보고서: {result['output_dir']}")
    print(f"기업 마스터: {result['master_path']}")
    return 0


def main() -> None:
    """CLI 실행"""

    sys.exit(run())


if __name__ == "__main__":
    main()
