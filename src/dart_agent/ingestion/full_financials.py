"""전체 재무제표 수집 CLI"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from dart_agent.clients.opendart import DartAPIError, DartClient, DartLimitError, DartResponse
from dart_agent.ingestion.companies import _load_companies
from dart_agent.processing.full_financials import FULL_FINANCIAL_COLUMNS, normalize_full_financials
from dart_agent.storage.files import find_cached_original, save_original, write_csv, write_json


def _parse_arguments() -> argparse.Namespace:
    """전체 재무제표 수집 인자"""

    parser = argparse.ArgumentParser(description="OpenDART 전체 재무제표 수집·정제")
    parser.add_argument("--year", required=True, type=int, help="사업연도, 예: 2025")
    parser.add_argument("--stock-codes", required=True, nargs="+", help="종목코드, 예: 005930 000660")
    parser.add_argument("--report-code", choices=("11011", "11012", "11013", "11014"),
                        default="11011", help="11011 사업보고서(기본값)")
    parser.add_argument("--fs-div", nargs="+", choices=("CFS", "OFS"), default=["CFS", "OFS"],
                        help="연결(CFS)·별도(OFS), 기본값 모두")
    parser.add_argument("--data-dir", default="data", help="데이터 저장 경로")
    parser.add_argument("--refresh", action="store_true", help="API 새로 조회")
    args = parser.parse_args()
    if not 2015 <= args.year <= 2100:
        parser.error("사업연도는 2015년부터 2100년 사이여야 합니다.")
    if any(not re.fullmatch(r"[0-9A-Z]{6}", code) for code in args.stock_codes):
        parser.error("종목코드는 영문 대문자·숫자 6자리여야 합니다.")
    return args


def _load_full_response(
    client: DartClient, data_dir: Path, corp_code: str, year: int,
    report_code: str, financial_basis: str, refresh: bool,
) -> tuple[DartResponse, str, str]:
    """전체 재무제표 원본 캐시·API 조회"""

    category = f"full_financials/{year}/{report_code}/{corp_code}/{financial_basis}"
    content = None if refresh else find_cached_original(data_dir, category, "json")
    mode = "cache" if content is not None else "api"
    if content is None:
        response = client.get_full_financials(corp_code, year, report_code, financial_basis)
    else:
        try:
            payload = json.loads(content)
        except (ValueError, UnicodeDecodeError):
            raise ValueError(f"원본 캐시 JSON 오류: {corp_code} {financial_basis}") from None
        if not isinstance(payload, dict) or payload.get("status") not in ("000", "013"):
            raise ValueError(f"원본 캐시 응답 오류: {corp_code} {financial_basis}")
        if payload["status"] == "000" and not isinstance(payload.get("list"), list):
            raise ValueError(f"원본 캐시 목록 오류: {corp_code} {financial_basis}")
        response = DartResponse(payload=payload, raw_bytes=content)
    _, digest = save_original(data_dir, category, response.raw_bytes, "json")
    return response, digest, mode


def _save_full_financials(
    data_dir: Path, company: dict[str, str], year: int, report_code: str,
    financial_basis: str, response: DartResponse, digest: str, mode: str,
) -> dict[str, Any]:
    """전체 재무제표 저장·검사 통계"""

    status = str(response.payload.get("status"))
    raw_rows = response.payload.get("list", []) if status == "000" else []
    staging, curated = normalize_full_financials(
        raw_rows, company, year, report_code, financial_basis, digest
    )
    base = Path(str(year)) / report_code / company["corp_code"] / financial_basis
    write_csv(data_dir / "staging" / "full_financials" / base.with_suffix(".csv"),
              FULL_FINANCIAL_COLUMNS, staging)
    write_csv(data_dir / "curated" / "full_financials" / base.with_suffix(".csv"),
              FULL_FINANCIAL_COLUMNS, curated)
    quality_counts = Counter(
        flag for row in staging for flag in row["quality_flags"].split(",") if flag
    )
    statement_counts = Counter(row["sj_div"] for row in curated)
    manifest: dict[str, Any] = {
        "corp_code": company["corp_code"],
        "corp_name": company["corp_name"],
        "stock_code": company["stock_code"],
        "bsns_year": year,
        "reprt_code": report_code,
        "fs_div": financial_basis,
        "status": "ok" if status == "000" else "no_data",
        "source": "OpenDART fnlttSinglAcntAll.json",
        "source_sha256": digest,
        "retrieval_mode": mode,
        "raw_count": len(raw_rows),
        "staging_count": len(staging),
        "curated_count": len(curated),
        "quality_flags": dict(sorted(quality_counts.items())),
        "statement_counts": dict(sorted(statement_counts.items())),
        "processed_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    write_json(data_dir / "manifests" / "full_financials" / base.with_suffix(".json"),
               manifest)
    return manifest


def run() -> int:
    """전체 재무제표 수집 실행"""

    args = _parse_arguments()
    load_dotenv()
    api_key = (os.getenv("OPENDART_API_KEY") or os.getenv("DART_API_KEY") or "").strip()
    if not api_key:
        print("OPENDART_API_KEY가 없습니다. .env 파일을 확인하세요.", file=sys.stderr)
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

            failures = 0
            for stock_code in dict.fromkeys(args.stock_codes):
                candidates = by_stock_code.get(stock_code, [])
                if len(candidates) != 1:
                    print(f"종목코드 {stock_code}: 기업 식별 {len(candidates)}건, 확인 필요", file=sys.stderr)
                    failures += 1
                    continue
                company = candidates[0]
                for basis in dict.fromkeys(args.fs_div):
                    try:
                        response, digest, mode = _load_full_response(
                            client, data_dir, company["corp_code"], args.year,
                            args.report_code, basis, args.refresh,
                        )
                        result = _save_full_financials(
                            data_dir, company, args.year, args.report_code,
                            basis, response, digest, mode,
                        )
                        counts = result["statement_counts"]
                        details = ", ".join(f"{kind} {count}" for kind, count in counts.items()) or "없음"
                        print(
                            f"{company['corp_name']}({stock_code}) {basis}: {result['status']}, "
                            f"원본 {result['raw_count']}행, 정제 {result['curated_count']}행, "
                            f"{mode}, [{details}]"
                        )
                    except DartLimitError:
                        raise
                    except (DartAPIError, ValueError, OSError) as exc:
                        print(f"{stock_code} {basis} 수집 실패: {exc}", file=sys.stderr)
                        failures += 1
            if failures:
                print(f"완료되지 않은 요청: {failures}개", file=sys.stderr)
                return 1
            return 0
    except (DartAPIError, ValueError, OSError) as exc:
        print(f"수집 중단: {exc}", file=sys.stderr)
        return 1


def main() -> None:
    """CLI 실행"""

    sys.exit(run())


if __name__ == "__main__":
    main()
