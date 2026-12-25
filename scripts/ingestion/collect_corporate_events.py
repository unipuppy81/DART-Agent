"""증자·감자·사채·자기주식 사건 공시 수집. 기본은 미리보기."""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime
from pathlib import Path

from dotenv import load_dotenv

from dart_agent.clients.opendart import DartAPIError, DartClient
from dart_agent.ingestion.batch_full_financials import load_collection_queue
from dart_agent.ingestion.corporate_events import MARKETS, Collector, collect, quarters


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenDART 주요사항보고서 사건 수집")
    parser.add_argument("--as-of", default="20261221", help="상장기업 목록 기준일")
    parser.add_argument("--start", default="20250101")
    parser.add_argument("--end", default=f"{date.today():%Y%m%d}")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--delay", type=float, default=0.7, help="요청 간격 초 (0.5 이상)")
    parser.add_argument("--max-calls", type=int, default=8000, help="이번 실행의 최대 호출 수")
    parser.add_argument("--workers", type=int, default=3, help="동시에 받는 줄 수 (1~4)")
    parser.add_argument("--execute", action="store_true", help="실제 수집")
    args = parser.parse_args(argv)
    if args.delay < 0.5 or not 1 <= args.max_calls <= 15000 or not 1 <= args.workers <= 4:
        parser.error("delay는 0.5 이상, max-calls는 1~15000, workers는 1~4여야 합니다.")
    start, end = (datetime.strptime(text, "%Y%m%d").date() for text in (args.start, args.end))
    companies = {row["corp_code"] for row in load_collection_queue(args.data_dir, args.as_of)}
    if not args.execute:
        print(f"미리보기: 상장사 {len(companies)}곳, 목록 구간 {len(quarters(start, end)) * len(MARKETS)}개. 받으려면 --execute")
        return 0
    load_dotenv(Path.cwd() / ".env")
    key = (os.getenv("OPENDART_API_KEY") or os.getenv("DART_API_KEY") or "").strip()
    clients = [DartClient(key) for _ in range(args.workers)]
    try:
        stats = collect([Collector(c, args.data_dir, delay=args.delay, max_calls=args.max_calls // args.workers) for c in clients],
                        companies, start, end, lambda done, total: print(f"{done}/{total} (줄 하나 기준)", flush=True))
    except DartAPIError as exc:
        print(f"수집 중단: {exc}", file=sys.stderr)
        return 1
    finally:
        for client in clients:
            client.close()
    print("수집 완료", dict(stats))
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
