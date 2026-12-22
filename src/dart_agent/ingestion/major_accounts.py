"""기업·재무정보 수집 CLI"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from dart_agent.clients.opendart import DartAPIError, DartClient, DartLimitError, DartResponse
from dart_agent.ingestion.companies import _load_companies
from dart_agent.processing.major_accounts import FINANCIAL_COLUMNS, normalize_financials
from dart_agent.storage.files import save_original, find_cached_original, write_csv, write_json


def _parse_arguments() -> argparse.Namespace:
    """실행 인자 검사"""

    parser = argparse.ArgumentParser(description="OpenDART 연간 재무정보 수집 및 정제")
    parser.add_argument("--year", required=True, type=int, help="사업연도, 예: 2025")
    parser.add_argument(
        "--stock-codes", required=True, nargs="+", help="수집할 종목코드 6자리, 예: 005930 000660"
    )
    parser.add_argument("--data-dir", default="data", help="원본 및 정제 데이터 저장 위치")
    parser.add_argument(
        "--refresh", action="store_true", help="저장된 응답을 재사용하지 않고 OpenDART에 새로 요청"
    )
    args = parser.parse_args()
    if not 2015 <= args.year <= 2100:
        parser.error("사업연도는 2015년부터 2100년 사이여야 합니다.")
    invalid = [code for code in args.stock_codes if not (len(code) == 6 and code.isascii() and code.isdigit())]
    if invalid:
        parser.error("종목코드는 0을 포함한 숫자 6자리로 입력해야 합니다.")
    return args


def _load_financial_response(
    client: DartClient, data_dir: Path, corp_code: str, year: int, refresh: bool
) -> tuple[DartResponse, str, str]:
    """재무정보 캐시 조회·API 요청"""

    category = f"financials/{year}/11011/{corp_code}"
    original = None if refresh else find_cached_original(data_dir, category, "json")
    mode = "cache" if original is not None else "api"
    if original is None:
        response = client.get_annual_financials(corp_code, year)
    else:
        payload = json.loads(original)
        if not isinstance(payload, dict) or payload.get("status") not in ("000", "013"):
            raise ValueError(f"캐시된 재무정보 응답이 올바르지 않습니다: {corp_code}")
        response = DartResponse(payload=payload, raw_bytes=original)
    _, digest = save_original(data_dir, category, response.raw_bytes, "json")
    return response, digest, mode


def _save_financials(
    data_dir: Path, company: dict[str, str], year: int, response: DartResponse,
    digest: str, mode: str,
) -> dict[str, Any]:
    """재무정보 저장·품질 통계 생성"""

    corp_code = company["corp_code"]
    status = str(response.payload.get("status"))
    raw_rows = response.payload.get("list", []) if status == "000" else []
    staging, curated = normalize_financials(raw_rows, company, year, digest)
    base = Path(str(year)) / "11011" / corp_code
    write_csv(data_dir / "staging" / "financials" / base.with_suffix(".csv"), FINANCIAL_COLUMNS, staging)
    write_csv(data_dir / "curated" / "financials" / base.with_suffix(".csv"), FINANCIAL_COLUMNS, curated)
    flag_counts = Counter(flag for row in staging for flag in row["quality_flags"].split(",") if flag)
    missing_counts = Counter(
        field for row in staging for field in row["missing_amount_fields"].split(",") if field
    )
    manifest: dict[str, Any] = {
        "corp_code": corp_code,
        "corp_name": company["corp_name"],
        "stock_code": company["stock_code"],
        "bsns_year": year,
        "reprt_code": "11011",
        "status": "ok" if status == "000" else "no_data",
        "source_sha256": digest,
        "source": "OpenDART fnlttSinglAcnt.json",
        "retrieval_mode": mode,
        "raw_count": len(raw_rows),
        "staging_count": len(staging),
        "curated_count": len(curated),
        "quality_flags": dict(sorted(flag_counts.items())),
        "missing_amount_fields": dict(sorted(missing_counts.items())),
        "processed_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    write_json(data_dir / "manifests" / "financials" / base.with_suffix(".json"), manifest)
    return manifest


def run() -> int:
    """수집 실행·종료 코드 반환"""

    args = _parse_arguments()
    load_dotenv()
    api_key = (os.getenv("OPENDART_API_KEY") or os.getenv("DART_API_KEY") or "").strip()
    if not api_key:
        print("환경 변수 OPENDART_API_KEY가 없습니다. .env 파일을 확인하세요.", file=sys.stderr)
        return 2
    data_dir = Path(args.data_dir)
    try:
        with DartClient(api_key) as client:
            companies = _load_companies(client, data_dir, args.refresh)
            by_stock_code: dict[str, list[dict[str, str]]] = {}
            for company in companies:
                if company["stock_code"]:
                    by_stock_code.setdefault(company["stock_code"], []).append(company)
            print(f"기업 고유번호 정리 완료: {len(companies):,}개 법인")
            unsuccessful = 0
            for stock_code in dict.fromkeys(args.stock_codes):
                candidates = by_stock_code.get(stock_code, [])
                if len(candidates) != 1:
                    print(
                        f"종목코드 {stock_code}: 기업 식별 결과가 {len(candidates)}개입니다. 확인이 필요합니다.",
                        file=sys.stderr,
                    )
                    unsuccessful += 1
                    continue
                company = candidates[0]
                corp_code = company["corp_code"]
                try:
                    response, digest, mode = _load_financial_response(
                        client, data_dir, corp_code, args.year, args.refresh
                    )
                    result = _save_financials(data_dir, company, args.year, response, digest, mode)
                    print(
                        f"{company['corp_name']}({stock_code}): {result['status']}, "
                        f"원본 {result['raw_count']}행, 정제 {result['curated_count']}행, {mode}"
                    )
                except DartLimitError:
                    raise
                except (DartAPIError, ValueError, OSError) as exc:
                    print(f"{stock_code} 수집 실패: {exc}", file=sys.stderr)
                    unsuccessful += 1
            if unsuccessful:
                print(f"완료되지 않은 종목: {unsuccessful}개", file=sys.stderr)
                return 1
            return 0
    except (DartAPIError, OSError, ValueError) as exc:
        print(f"수집 중단: {exc}", file=sys.stderr)
        return 1


def main() -> None:
    """CLI 진입점"""

    sys.exit(run())


if __name__ == "__main__":
    main()
