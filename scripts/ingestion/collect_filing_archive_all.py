"""PASS 기업 사업보고서 수집 자동화: 재실행 안전, 단일 실행 한도, 진행상태 기록.

기본은 미리보기. --execute에서만 OpenDART API를 호출한다.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv

# 파일 직접 실행과 모듈 실행 모두 지원.
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dart_agent.clients.opendart import DartAPIError, DartClient, DartLimitError
from dart_agent.disclosures.filing_rag import FilingRagError, get_document_archive, load_manifests, save_index
from scripts.ingestion.batch_collect_filing_documents import _valid_index, fetch_pass_filings, select_filings


def plan_collection(rows: list[dict], manifests: list[dict], data_dir: Path, *, year: int,
                    max_companies: int, start_after: str = "") -> dict:
    """PASS 접수번호 중복·색인 무결성을 확인하고 재시작할 수 있게 대상 확정."""
    entries, ambiguous = select_filings(rows, start_after=start_after)
    existing = {m["rcept_no"]: m for m in manifests}
    pending: list[dict] = []
    skipped = 0
    for entry in entries:
        if _valid_index(data_dir, existing.get(entry["rcept_no"]), entry, year):
            skipped += 1
        elif len(pending) < max_companies:
            pending.append(entry)
    return {"eligible": len(entries), "ambiguous": ambiguous,
            "skipped": skipped, "pending": pending,
            "remaining_estimate": max(0, len(entries) - skipped - len(pending))}


def append_event(path: Path, event: dict) -> None:
    """성공·실패·API 한도 등 감사를 append-only JSONL로 남긴다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"time_utc": datetime.now(timezone.utc).isoformat(), **event}
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def collect_pending(pending: list[dict], *, data_dir: Path, year: int, api_key: str,
                    delay: float, max_retries: int, ledger: Path,
                    client_factory: Callable[[str], object] = DartClient,
                    sleep: Callable[[float], None] = time.sleep) -> dict:
    """원본 저장은 기존 save_index의 원자적 기록을 이용. 실패 재시도는 해당 실행 내에서만."""
    stats = Counter()
    with client_factory(api_key) as client:
        for number, filing in enumerate(pending):
            if number:
                sleep(delay)
            success = False
            for attempt in range(1, max_retries + 2):
                try:
                    raw = get_document_archive(client, filing["rcept_no"])
                    record = save_index(data_dir, raw, year=year, **filing)
                    append_event(ledger, {"status": "success", "stock_code": filing["stock_code"],
                                          "rcept_no": filing["rcept_no"], "attempt": attempt,
                                          "chunk_count": record["chunk_count"]})
                    print(f"완료 {filing['stock_code']} / {record['chunk_count']:,}문단", flush=True)
                    stats["success"] += 1
                    success = True
                    break
                except DartLimitError:
                    append_event(ledger, {"status": "rate_limited", "stock_code": filing["stock_code"],
                                          "rcept_no": filing["rcept_no"], "attempt": attempt})
                    stats["rate_limited"] += 1
                    stats["stopped"] = 1
                    return dict(stats)
                except (DartAPIError, FilingRagError, OSError) as exc:
                    append_event(ledger, {"status": "retry" if attempt <= max_retries else "failed",
                                          "stock_code": filing["stock_code"], "rcept_no": filing["rcept_no"],
                                          "attempt": attempt, "error_type": type(exc).__name__})
                    if attempt <= max_retries:
                        sleep(delay * min(attempt + 1, 3))
            if not success:
                stats["failed"] += 1
                print(f"실패 {filing['stock_code']} (다음 실행에서 재시도 가능)", file=sys.stderr, flush=True)
    return dict(stats)


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PASS 사업보고서 원문 일괄수집·실패 복구")
    parser.add_argument("--execute", action="store_true", help="실제 다운로드 실행 (기본 미리보기)")
    parser.add_argument("--max-companies", type=int, default=50, help="이번 실행 최대 수집 대상 (1~500)")
    parser.add_argument("--delay", type=float, default=1.5, help="API 요청 간 간격 초 (0.5~10)")
    parser.add_argument("--retries", type=int, default=1, help="실패 시 재시도 횟수 (0~2)")
    parser.add_argument("--start-after", default="", help="지정 종목코드 이후로 한정")
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--as-of", default="20261221")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args(argv)
    if not 1 <= args.max_companies <= 500 or not 0.5 <= args.delay <= 10 or not 0 <= args.retries <= 2:
        parser.error("max-companies=1~500, delay=0.5~10, retries=0~2만 허용")
    if not 2015 <= args.year <= 2100 or not re.fullmatch(r"\d{8}", args.as_of):
        parser.error("연도 또는 기준일 형식이 잘못되었습니다.")
    try:
        dt = datetime.strptime(args.as_of, "%Y%m%d")
        if dt.strftime("%Y%m%d") != args.as_of:
            raise ValueError()
    except ValueError:
        parser.error("기준일이 유효하지 않습니다.")
    if args.start_after and not re.fullmatch(r"[0-9A-Z]{6}", args.start_after):
        parser.error("--start-after는 영숫자 6자리")
    load_dotenv(Path.cwd() / ".env")
    url = os.getenv("DART_DATABASE_URL", "").strip()
    if not url:
        print("DART_DATABASE_URL 환경변수가 없습니다.", file=sys.stderr)
        return 2
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=8) as conn:
            conn.read_only = True
            rows = fetch_pass_filings(conn, as_of=args.as_of, year=args.year)
    except (psycopg.Error, OSError, ValueError):
        print("PASS 목록 조회 실패: DB 연결을 확인하세요.", file=sys.stderr)
        return 1
    plan = plan_collection(rows, load_manifests(args.data_dir), args.data_dir,
                           year=args.year, max_companies=args.max_companies, start_after=args.start_after)
    print(f"PASS 대상 {plan['eligible']} / 불명확 {plan['ambiguous']} / 정상 색인 건너뜀 {plan['skipped']} / 이번 실행 {len(plan['pending'])} / 잔여 추정 {plan['remaining_estimate']}")
    for row in plan["pending"][:10]:
        print(f"  {row['stock_code']} {row['corp_name']} / {row['rcept_no']}")
    if len(plan["pending"]) > 10:
        print(f"  ... 추가 {len(plan['pending']) - 10}개")
    if not args.execute:
        print("미리보기 완료. 다운로드하려면 --execute를 추가하세요.")
        return 0
    if not plan["pending"]:
        print("수집할 대상이 없습니다.")
        return 0
    key = (os.getenv("OPENDART_API_KEY") or os.getenv("DART_API_KEY") or "").strip()
    if not key:
        print("OPENDART_API_KEY가 필요합니다.", file=sys.stderr)
        return 2
    ledger = args.data_dir / "operations" / "filing_collection" / f"{args.year}_{args.as_of}.jsonl"
    try:
        results = collect_pending(plan["pending"], data_dir=args.data_dir, year=args.year,
                                  api_key=key, delay=args.delay, max_retries=args.retries, ledger=ledger)
    except (DartAPIError, OSError, ValueError):
        print("수집 초기화 실패: 인증/네트워크를 확인하세요.", file=sys.stderr)
        return 1
    print(f"수집 요약: 성공 {results.get('success', 0)}, 실패 {results.get('failed', 0)}, 한도중단 {results.get('rate_limited', 0)}")
    print(f"실행 기록: {ledger}")
    return 1 if results.get("failed") or results.get("rate_limited") else 0


if __name__ == "__main__":
    sys.exit(run())
