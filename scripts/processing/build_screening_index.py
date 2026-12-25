"""전체 상장사 순위·조건 검색 색인 생성."""
from __future__ import annotations

import argparse
import os
from datetime import datetime
from pathlib import Path

from dart_agent.agent.postgres_financial import PostgresFinancialRepository
from dart_agent.agent.screening_index import build_index, read_markets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="순위·조건 검색 색인 생성")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--as-of", default="20261221")
    parser.add_argument("--year", type=int, default=2025)
    args = parser.parse_args(argv)
    import psycopg
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    with psycopg.connect(os.environ["DART_DATABASE_URL"], connect_timeout=8) as connection:
        connection.read_only = True
        facts = PostgresFinancialRepository(connection).passed_metrics(
            datetime.strptime(args.as_of, "%Y%m%d").date(), args.year)
    markets = read_markets(args.data_dir / "curated" / "listings" / args.as_of / "company_master.csv")
    companies, values = build_index(args.data_dir, facts, markets, year=args.year, as_of=args.as_of)
    print(f"색인 완료: 회사·재무기준 {companies:,}개, 값 {values:,}개")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
