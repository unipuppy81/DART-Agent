"""수집한 사건 원본을 검사해 PostgreSQL에 적재. 기본은 미리보기."""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from dart_agent.events.kinds import BY_CODE
from dart_agent.events.records import read_events
from dart_agent.ingestion.batch_full_financials import load_collection_queue
from dart_agent.ingestion.corporate_events import FOLDER, plan
from dart_agent.storage.postgres_events import Coverage, replace_events


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="사건 기록 적재")
    parser.add_argument("--as-of", default="20261221", help="상장기업 목록 기준일")
    parser.add_argument("--start", default="20250101")
    parser.add_argument("--end", required=True, help="수집을 마친 날")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--execute", action="store_true", help="실제 DB 반영")
    args = parser.parse_args(argv)
    start, end = (datetime.strptime(text, "%Y%m%d").date() for text in (args.start, args.end))
    companies = {row["corp_code"] for row in load_collection_queue(args.data_dir, args.as_of)}
    root = args.data_dir / FOLDER
    lists = [json.loads(p.read_text(encoding="utf-8"))["list"] for p in (root / "lists").glob("*.json")]
    wanted = plan([row for rows in lists for row in rows], companies)
    # 목록에 있는데 상세를 받지 못한 회사가 있으면 '없다'고 잘못 답할 수 있어 중단
    absent = [key for key, rows in wanted.items() if not _is_current(root, key, max(r["rcept_no"] for r in rows))]
    events = [e for e in read_events(args.data_dir) if e.corp_code in companies and e.happened_on <= end]
    print(f"사건 {len(events)}건, 회사 {len({e.corp_code for e in events})}곳, 상세 누락 {len(absent)}건")
    for code, count in Counter(e.kind for e in events).most_common():
        print(f"  {BY_CODE[code].name} {count}건")
    print("  확인 필요", dict(Counter(issue for e in events for issue in e.issues)))
    if absent:
        print(f"수집이 끝나지 않았습니다. 예: {absent[:3]}", file=sys.stderr)
        return 1
    if not args.execute:
        print("미리보기입니다. DB에 넣으려면 --execute")
        return 0
    load_dotenv(Path.cwd() / ".env")
    import psycopg
    schema = Path(__file__).resolve().parents[2] / "infrastructure" / "postgres" / "002_corporate_events.sql"
    with psycopg.connect(os.environ["DART_DATABASE_URL"], autocommit=True) as connection:
        connection.execute(schema.read_text(encoding="utf-8"))
        replace_events(connection, events, Coverage(start, end), len(companies))
    print("적재 완료")
    return 0


def _is_current(root: Path, key: tuple[str, str], latest: str) -> bool:
    path = root / "details" / key[0] / f"{key[1]}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))["latest_listed"] >= latest
    except OSError:
        return False


if __name__ == "__main__":
    raise SystemExit(main())
