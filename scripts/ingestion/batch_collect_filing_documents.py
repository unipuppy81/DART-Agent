"""PASS 사업보고서 원문 소량 일괄 수집. 기본 동작은 미리보기(다운로드 없음).

--execute를 명시하면 최대 50종목까지 수집하며, 기존 정상 색인은 재사용한다.
기존 DB는 읽기 전용이고 실제 ZIP·색인만 data/ 아래에 기록한다.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from dart_agent.clients.opendart import DartAPIError, DartClient, DartLimitError
from dart_agent.disclosures.filing_rag import (
    FilingRagError, get_document_archive, load_manifests, save_index,
)


MAX_PER_RUN = 50


def select_filings(rows: list[dict], *, start_after: str = "") -> tuple[list[dict[str, str]], int]:
    """다른 기준의 접수번호가 섞인 기업은 안전하게 제외한다."""
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        stock = str(row.get("stock_code", ""))
        if not re.fullmatch(r"[0-9A-Z]{6}", stock) or stock <= start_after:
            continue
        grouped[str(row.get("corp_code", ""))].append(row)
    selected = []
    ambiguous = 0
    for corp, entries in grouped.items():
        unique = {(str(row.get("stock_code", "")), str(row.get("rcept_no", "")),
                   str(row.get("corp_name", ""))) for row in entries}
        if (len(unique) != 1 or not re.fullmatch(r"\d{8}", corp)
                or not re.fullmatch(r"\d{14}", next(iter(unique))[1])):
            ambiguous += 1
            continue
        stock, receipt, name = next(iter(unique))
        if not name.strip():
            ambiguous += 1
            continue
        selected.append({"corp_code": corp, "corp_name": name, "stock_code": stock, "rcept_no": receipt})
    # 재실행 시 같은 종목 순서로 처리할 수 있도록 안정적 정렬.
    selected.sort(key=lambda row: (row["stock_code"], row["corp_code"]))
    return selected, ambiguous


def _valid_index(data_dir: Path, existing: dict | None, filing: dict[str, str], year: int) -> bool:
    """manifest만 존재하는 손상 색인을 '기존 완료'로 오인하지 않는다."""
    if not existing or any(existing.get(k) != filing[k] for k in ("corp_code", "stock_code", "rcept_no")):
        return False
    if existing.get("year") != year or existing.get("status") != "indexed":
        return False
    receipt, source_sha, index_sha = existing.get("rcept_no"), existing.get("source_sha256"), existing.get("index_sha256")
    if not all(isinstance(x, str) and re.fullmatch(r"[a-f0-9]{64}", x) for x in (source_sha, index_sha)):
        return False
    raw = data_dir / "raw" / "disclosure_documents" / receipt / (source_sha + ".zip")
    index = data_dir / "curated" / "disclosure_chunks" / receipt / (source_sha + ".jsonl")
    try:
        for path, expected in ((raw, source_sha), (index, index_sha)):
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            if digest.hexdigest() != expected:
                return False
    except OSError:
        return False
    return True


def fetch_pass_filings(connection, *, as_of: str, year: int) -> list[dict]:
    from psycopg.rows import dict_row
    with connection.cursor(row_factory=dict_row) as cur:
        cur.execute("""
            SELECT DISTINCT corp_code, corp_name, stock_code, rcept_no
            FROM dart.financial_queryable_metrics
            WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = '11011'
              AND quality_status = 'pass'
            ORDER BY stock_code, corp_code, rcept_no
        """, (datetime.strptime(as_of, "%Y%m%d").date(), year))
        return [dict(row) for row in cur.fetchall()]


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PASS 종목 사업보고서 원문 소량 일괄 수집")
    parser.add_argument("--limit", type=int, default=10, help="한 번에 최대 50개 (기본 10개)")
    parser.add_argument("--start-after", default="", help="이 종목코드 이후부터 처리 (예: 005930)")
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--as-of", default="20261221")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--execute", action="store_true", help="실제로 OpenDART API에서 수집 (미지정 시 미리보기만)")
    parser.add_argument("--delay", type=float, default=1.5, help="API 요청 사이 대기 초 (0.5~10, 기본 1.5)")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= MAX_PER_RUN or not .5 <= args.delay <= 10:
        parser.error("--limit는 1~50, --delay는 0.5~10초여야 합니다.")
    if not 2015 <= args.year <= 2100 or not re.fullmatch(r"\d{8}", args.as_of):
        parser.error("사업연도/기준일 형식이 올바르지 않습니다.")
    if args.start_after and not re.fullmatch(r"[0-9A-Z]{6}", args.start_after):
        parser.error("--start-after는 영숫자 6자리 종목코드여야 합니다.")
    try:
        dt = datetime.strptime(args.as_of, "%Y%m%d")
        if dt.strftime("%Y%m%d") != args.as_of:
            raise ValueError()
    except ValueError:
        parser.error("기준일이 유효하지 않습니다.")
    load_dotenv(Path.cwd() / ".env")
    url = os.getenv("DART_DATABASE_URL", "").strip()
    if not url:
        print("DART_DATABASE_URL 환경변수가 없습니다.", file=sys.stderr)
        return 2
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=8) as conn:
            conn.read_only = True
            entries, ambiguous = select_filings(fetch_pass_filings(conn, as_of=args.as_of, year=args.year),
                                                start_after=args.start_after)
    except (psycopg.Error, OSError, ValueError):
        print("PASS 종목 목록 조회에 실패했습니다. DB 연결을 확인하세요.", file=sys.stderr)
        return 1
    manifests = {m["rcept_no"]: m for m in load_manifests(args.data_dir)}
    pending = []
    skipped = 0
    for filing in entries:
        if _valid_index(args.data_dir, manifests.get(filing["rcept_no"]), filing, args.year):
            skipped += 1
            continue
        pending.append(filing)
        if len(pending) == args.limit:
            break
    print(f"PASS 대상 {len(entries)}개 / 접수번호 불명확 {ambiguous}개 / 이미 색인되어 건너뜀 {skipped}개")
    print(f"이번 처리 대상 {len(pending)}개, 한도 {args.limit}개")
    for filing in pending:
        print(f"  {filing['stock_code']} {filing['corp_name']} / {filing['rcept_no']}")
    if not args.execute:
        print("미리보기 완료. 실제 수집은 --execute를 추가해야 합니다.")
        return 0
    if not pending:
        print("추가 수집 대상이 없습니다.")
        return 0
    key = (os.getenv("OPENDART_API_KEY") or os.getenv("DART_API_KEY") or "").strip()
    if not key:
        print("OPENDART_API_KEY가 없습니다.", file=sys.stderr)
        return 2
    errors = 0
    try:
        with DartClient(key) as client:
            for index, filing in enumerate(pending):
                if index:
                    time.sleep(args.delay)
                try:
                    raw = get_document_archive(client, filing["rcept_no"])
                    result = save_index(args.data_dir, raw, year=args.year, **filing)
                    print(f"  완료 {filing['stock_code']} / {result['chunk_count']}개 문단")
                except DartLimitError:
                    print("API 사용량 한도에 도달해 즉시 중단합니다. 이후 다시 실행하세요.", file=sys.stderr)
                    return 1
                except (FilingRagError, DartAPIError, OSError) as exc:
                    errors += 1
                    print(f"  실패 {filing['stock_code']}: {type(exc).__name__}", file=sys.stderr)
    except (DartAPIError, OSError, ValueError):
        print("원문 수집 중단: 네트워크 또는 인증 정보를 확인하세요.", file=sys.stderr)
        return 1
    print(f"수집 종료: 성공 {len(pending) - errors}개 / 실패 {errors}개")
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    sys.exit(run())
