"""PASS 사업보고서 접수번호를 DB에서 확정한 후 OpenDART 원문 ZIP을 제한적으로 수집·색인."""
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

from dart_agent.clients.opendart import DartAPIError, DartClient, DartLimitError
from dart_agent.disclosures.filing_rag import FilingRagError, get_document_archive, load_manifests, save_index


def eligible_filings(connection, stock_codes: list[str], *, year: int = 2025,
                     as_of: date = date(2026, 12, 21)) -> list[dict[str, str]]:
    """기존 PASS 조회 뷰의 2025 사업보고서 접수번호만 허용한다."""
    from psycopg.rows import dict_row
    with connection.cursor(row_factory=dict_row) as cur:
        cur.execute("""
            SELECT DISTINCT corp_code, corp_name, stock_code, rcept_no
            FROM dart.financial_queryable_metrics
            WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = '11011'
              AND quality_status = 'pass' AND stock_code = ANY(%s::text[])
            ORDER BY stock_code, rcept_no
        """, (as_of, year, stock_codes))
        rows = [dict(row) for row in cur.fetchall()]
    per_stock: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        per_stock.setdefault(str(row["stock_code"]), []).append(row)
    result: list[dict[str, str]] = []
    for code in dict.fromkeys(stock_codes):
        candidates = per_stock.get(code, [])
        identity = {(str(r["corp_code"]), str(r["rcept_no"])) for r in candidates}
        if len(identity) != 1:
            raise FilingRagError(f"{code}: PASS 사업보고서 접수번호 {len(identity)}개. 1개로 확정되지 않아 건너뜁니다.")
        result.append({key: str(candidates[0][key]) for key in ("corp_code", "corp_name", "stock_code", "rcept_no")})
    return result


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenDART 사업보고서 원문 ZIP 수집·안전 문단 색인")
    parser.add_argument("--stock-codes", nargs="+", required=True, help="예: 005930 000660")
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--as-of", default="20261221")
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--refresh", action="store_true", help="원본 ZIP을 재다운로드해 해시 버전으로 보존")
    parser.add_argument("--dry-run", action="store_true", help="공식 API 호출 없이 PASS 대상 접수번호만 확인")
    args = parser.parse_args(argv)
    if len(args.stock_codes) > 3 or any(not re.fullmatch(r"[0-9A-Z]{6}", c) for c in args.stock_codes):
        parser.error("한 번에 최대 3개 종목코드(영숫자 6자리)만 허용합니다.")
    if not 2015 <= args.year <= 2100:
        parser.error("사업연도 범위가 올바르지 않습니다.")
    try:
        as_of = date.fromisoformat(f"{args.as_of[:4]}-{args.as_of[4:6]}-{args.as_of[6:8]}")
        if as_of.strftime("%Y%m%d") != args.as_of:
            raise ValueError()
    except ValueError:
        parser.error("기준일은 YYYYMMDD 형식이어야 합니다.")
    load_dotenv(dotenv_path=Path.cwd() / ".env")
    url = os.getenv("DART_DATABASE_URL", "").strip()
    if not url:
        print("DART_DATABASE_URL이 필요합니다 (기존 단일 PowerShell 터미널 환경변수).", file=sys.stderr)
        return 2
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=8) as conn:
            conn.read_only = True
            filings = eligible_filings(conn, args.stock_codes, year=args.year, as_of=as_of)
    except (FilingRagError, psycopg.Error, OSError) as exc:
        # DB 오류에는 접속 문자열이 들어갈 수 있어 원문을 표시하지 않는다.
        if isinstance(exc, FilingRagError):
            print(f"대상 선정 실패: {exc}", file=sys.stderr)
        else:
            print("PASS 접수번호 조회 실패. DB 연결과 조회 뷰를 확인하세요.", file=sys.stderr)
        return 1
    for filing in filings:
        print(f"대상: {filing['corp_name']}({filing['stock_code']}) / 접수 {filing['rcept_no']}")
    if args.dry_run:
        print("대상 확인만 완료: 원문 다운로드·파일 저장 없음")
        return 0
    key = (os.getenv("OPENDART_API_KEY") or os.getenv("DART_API_KEY") or "").strip()
    if not key:
        print("OPENDART_API_KEY가 없습니다. 기존 .env 또는 환경변수를 확인하세요.", file=sys.stderr)
        return 2
    data_dir = Path(args.data_dir)
    existing = {m["rcept_no"]: m for m in load_manifests(data_dir)}
    errors = 0
    try:
        with DartClient(key) as client:
            for filing in filings:
                receipt = filing["rcept_no"]
                try:
                    if receipt in existing and not args.refresh:
                        print(f"{filing['stock_code']}: 기존 색인 유지 ({existing[receipt]['chunk_count']}개 청크). 재수집: --refresh")
                        continue
                    archive = get_document_archive(client, receipt)
                    manifest = save_index(data_dir, archive, rcept_no=receipt,
                                          corp_code=filing["corp_code"], corp_name=filing["corp_name"],
                                          stock_code=filing["stock_code"], year=args.year)
                    print(f"{filing['stock_code']}: 색인 완료 / XML·HTML {manifest['parsed_files']}개 / "
                          f"근거 청크 {manifest['chunk_count']:,}개 / 원본 SHA256 {manifest['source_sha256'][:12]}…")
                except DartLimitError:
                    raise
                except (FilingRagError, DartAPIError, OSError) as exc:
                    print(f"{filing['stock_code']}: 원문 수집·색인 실패: {exc}", file=sys.stderr)
                    errors += 1
    except DartLimitError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (DartAPIError, ValueError, OSError) as exc:
        print(f"수집 종료: {exc}", file=sys.stderr)
        return 1
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(run())
