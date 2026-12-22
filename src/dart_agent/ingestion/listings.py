"""KRX 상장종목 수집·기업 연결"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from dart_agent.clients.krx import KrxAPIError, KrxClient, parse_krx_response, validate_base_date
from dart_agent.core.hashing import sha256
from dart_agent.processing.listings import (
    LINK_COLUMNS, SECURITY_COLUMNS, VERIFIED_COLUMNS, map_companies, normalize_listings,
)
from dart_agent.storage.files import find_cached_original, save_original, write_csv, write_json


def _read_companies(path: Path) -> list[dict[str, str]]:
    """DART 기업 목록 조회"""

    if not path.is_file():
        raise ValueError(f"기업 목록 CSV 없음: {path}")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or not {"corp_code", "corp_name", "stock_code"}.issubset(reader.fieldnames):
            raise ValueError("DART 기업 목록 필수 컬럼 누락")
        rows = list(reader)
    if not rows:
        raise ValueError("DART 기업 목록이 비어 있습니다.")
    return rows


def collect(
    data_dir: Path, base_date: str, *, refresh: bool = False, api_key: str = "",
) -> dict[str, object]:
    """상장종목 스냅샷 생성"""

    validate_base_date(base_date)
    companies = _read_companies(data_dir / "curated" / "companies.csv")
    cached: dict[str, bytes | None] = {}
    for market in ("KOSPI", "KOSDAQ"):
        cached[market] = None if refresh else find_cached_original(
            data_dir, f"krx/listings/{base_date}/{market}", "json"
        )
    if any(payload is None for payload in cached.values()) and not api_key:
        raise ValueError("KRX_API_KEY가 필요합니다. 별도 발급·서비스 승인을 확인하세요.")

    responses = {}
    client = KrxClient(api_key) if api_key else None
    try:
        for market in ("KOSPI", "KOSDAQ"):
            responses[market] = (
                parse_krx_response(cached[market], market)
                if cached[market] is not None else client.get_listings(market, base_date)
            )
    finally:
        if client is not None:
            client.close()

    # 두 시장의 입력을 먼저 검증
    securities = []
    sources = {}
    for market in ("KOSPI", "KOSDAQ"):
        response = responses[market]
        digest = sha256(response.raw_bytes)
        securities.extend(normalize_listings(response.rows, market, base_date, digest))
        sources[market] = {
            "source_sha256": digest,
            "retrieval_mode": "cache" if cached[market] is not None else "api",
            "row_count": len(response.rows),
        }

    links, verified, status_counts = map_companies(securities, companies)
    for market in ("KOSPI", "KOSDAQ"):
        save_original(
            data_dir, f"krx/listings/{base_date}/{market}",
            responses[market].raw_bytes, "json",
        )
    folder = data_dir / "curated" / "listings" / base_date
    write_csv(folder / "securities.csv", SECURITY_COLUMNS, securities)
    write_csv(folder / "company_links.csv", LINK_COLUMNS, links)
    write_csv(folder / "verified_companies.csv", VERIFIED_COLUMNS, verified)
    report = {
        "base_date": base_date,
        "source": "KRX OPEN API: stk_isu_base_info / ksq_isu_base_info",
        "source_credit": "한국거래소 통계정보",
        "dart_company_count": len(companies),
        "market_sources": sources,
        "match_status_counts": status_counts,
        "verified_company_count": len(verified),
        "processed_at_utc": datetime.now(timezone.utc).isoformat(),
        "notes": "검증 목록은 종목코드·기업명 일치 건만 포함. 제외 사유는 company_links.csv 확인.",
    }
    write_json(data_dir / "manifests" / "listings" / base_date / "summary.json", report)
    return report


def run(argv: list[str] | None = None) -> int:
    """KRX 상장기업 마스터 실행"""

    parser = argparse.ArgumentParser(description="KRX 상장기업 종목·DART 기업 매핑")
    parser.add_argument("--as-of", required=True, help="KRX 기준일 YYYYMMDD")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="데이터 저장 경로")
    parser.add_argument("--refresh", action="store_true", help="KRX API 새로 조회")
    args = parser.parse_args(argv)
    load_dotenv()
    try:
        report = collect(
            args.data_dir, args.as_of, refresh=args.refresh,
            api_key=(os.getenv("KRX_API_KEY") or "").strip(),
        )
    except (KrxAPIError, ValueError, OSError, csv.Error) as exc:
        print(f"KRX 상장종목 처리 중단: {exc}", file=sys.stderr)
        return 1
    for market, source in report["market_sources"].items():
        print(f"{market}: {source['row_count']}행, {source['retrieval_mode']}")
    counts = report["match_status_counts"]
    print(
        f"DART 매핑: 검증 {counts['matched']}건, 기업명 검토 {counts['review_name']}건, "
        f"DART 미연결 {counts['unmatched_dart']}건, "
        f"KRX 종목코드 충돌 {counts['duplicate_krx_code']}건, "
        f"DART 종목코드 중복 {counts['ambiguous_dart_code']}건"
    )
    return 0


def main() -> None:
    """CLI 진입점"""

    sys.exit(run())


if __name__ == "__main__":
    main()
