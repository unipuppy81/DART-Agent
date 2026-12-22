"""공공데이터 상장기업 마스터 생성"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from dart_agent.clients.public_data import (
    PublicDataAPIError, PublicDataClient, PublicListingPage, parse_public_listing_page, validate_base_date,
)
from dart_agent.core.hashing import sha256
from dart_agent.ingestion.listings import _read_companies
from dart_agent.processing.listed_securities import (
    PUBLIC_LINK_COLUMNS, PUBLIC_SECURITY_COLUMNS, PUBLIC_VERIFIED_COLUMNS,
    normalize_public_rows,
)
from dart_agent.processing.listings import map_companies
from dart_agent.storage.files import find_cached_original, save_original, write_csv, write_json

PAGE_SIZE = 1000
MAX_PAGES = 100


def _read_pages(
    data_dir: Path, base_date: str, *, refresh: bool, api_key: str,
) -> tuple[list[PublicListingPage], list[str]]:
    """전체 페이지 수집·캐시 재사용"""

    pages: list[PublicListingPage] = []
    modes: list[str] = []
    total_count: int | None = None
    client: PublicDataClient | None = None
    try:
        for page_number in range(1, MAX_PAGES + 1):
            category = f"public_data/listings/{base_date}/page_{page_number:04d}"
            raw = None if refresh else find_cached_original(data_dir, category, "json")
            if raw is not None:
                page = parse_public_listing_page(raw, page_number)
                modes.append("cache")
            else:
                if not api_key:
                    raise ValueError("DATA_GO_KR_API_KEY가 필요합니다. 공공데이터포털 활용신청 후 설정하세요.")
                if client is None:
                    client = PublicDataClient(api_key)
                page = client.get_page(base_date, page_number, PAGE_SIZE)
                modes.append("api")
            if total_count is None:
                total_count = page.total_count
            if page.total_count != total_count:
                raise PublicDataAPIError("페이지 간 전체 건수 불일치")
            pages.append(page)
            received = sum(len(item.rows) for item in pages)
            if received == total_count:
                break
            if received > total_count or len(page.rows) != PAGE_SIZE:
                raise PublicDataAPIError("상장종목 페이지 누락 또는 전체 건수 불일치")
        else:
            raise PublicDataAPIError("상장종목 페이지 최대 수 초과")
    finally:
        if client is not None:
            client.close()
    return pages, modes


def collect(
    data_dir: Path, base_date: str, *, refresh: bool = False, api_key: str = "",
) -> dict[str, object]:
    """공공데이터 상장종목·DART 매핑"""

    validate_base_date(base_date)
    companies = _read_companies(data_dir / "curated" / "companies.csv")
    pages, modes = _read_pages(data_dir, base_date, refresh=refresh, api_key=api_key)

    securities: list[dict[str, str]] = []
    market_skips: Counter[str] = Counter()
    sources: list[dict[str, object]] = []
    for page, mode in zip(pages, modes):
        digest = sha256(page.raw_bytes)
        converted, skipped = normalize_public_rows(page.rows, base_date, digest)
        securities.extend(converted)
        market_skips.update(skipped)
        sources.append({
            "page_number": page.page_number,
            "row_count": len(page.rows),
            "source_sha256": digest,
            "retrieval_mode": mode,
        })
    by_market = Counter(row["market"] for row in securities)
    if not by_market["KOSPI"] or not by_market["KOSDAQ"]:
        raise ValueError("KOSPI·KOSDAQ 데이터가 모두 확인되지 않아 게시를 중단합니다.")

    links, verified, counts = map_companies(securities, companies)
    for page in pages:
        category = f"public_data/listings/{base_date}/page_{page.page_number:04d}"
        save_original(data_dir, category, page.raw_bytes, "json")

    folder = data_dir / "curated" / "listings" / base_date
    write_csv(folder / "securities.csv", PUBLIC_SECURITY_COLUMNS, securities)
    write_csv(folder / "company_links.csv", PUBLIC_LINK_COLUMNS, links)
    write_csv(folder / "verified_companies.csv", PUBLIC_VERIFIED_COLUMNS, verified)
    report: dict[str, object] = {
        "base_date": base_date,
        "source": "금융위원회_KRX상장종목정보_V3 (공공데이터포털)",
        "source_url": "https://www.data.go.kr/data/15094775/openapi.do",
        "total_source_rows": sum(len(page.rows) for page in pages),
        "market_row_counts": dict(sorted(by_market.items())),
        "skipped_market_counts": dict(sorted(market_skips.items())),
        "page_sources": sources,
        "dart_company_count": len(companies),
        "match_status_counts": counts,
        "verified_company_count": len(verified),
        "processed_at_utc": datetime.now(timezone.utc).isoformat(),
        "notes": "주식종류 정보 미제공으로 UNKNOWN 처리. 추정 분류는 별도 검증 필요.",
    }
    write_json(data_dir / "manifests" / "listings" / base_date / "summary.json", report)
    return report


def run(argv: list[str] | None = None) -> int:
    """상장기업 마스터 수집 실행"""

    parser = argparse.ArgumentParser(description="공공데이터포털 상장종목·DART 기업 매핑")
    parser.add_argument("--as-of", required=True, help="데이터 기준일 YYYYMMDD")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="데이터 저장 폴더")
    parser.add_argument("--refresh", action="store_true", help="API에서 원본 다시 수집")
    args = parser.parse_args(argv)
    load_dotenv()
    try:
        report = collect(
            args.data_dir, args.as_of, refresh=args.refresh,
            api_key=(os.getenv("DATA_GO_KR_API_KEY") or "").strip(),
        )
    except (PublicDataAPIError, ValueError, OSError, csv.Error) as exc:
        print(f"상장종목 처리 중단: {exc}", file=sys.stderr)
        return 1
    print(f"공공데이터포털: {report['total_source_rows']}행, {len(report['page_sources'])}페이지")
    print(f"시장별: {report['market_row_counts']}, 제외: {report['skipped_market_counts']}")
    counts = report["match_status_counts"]
    print(
        f"DART 매핑: 검증 {counts['matched']}건, 기업명 검토 {counts['review_name']}건, "
        f"미연결 {counts['unmatched_dart']}건, "
        f"종목코드 충돌 {counts['duplicate_krx_code']}건, "
        f"DART 코드 중복 {counts['ambiguous_dart_code']}건"
    )
    return 0


def main() -> None:
    """CLI 진입점"""

    sys.exit(run())


if __name__ == "__main__":
    main()
