"""주제별 대표 회사가 빠지지 않는지 평가."""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path

from dart_agent.agent.company_discovery import answer_company_discovery
from dart_agent.agent.postgres_financial import PostgresFinancialRepository


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="회사 찾기 재현율 평가")
    parser.add_argument("--split", choices=("dev", "holdout"), default="dev")
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/company_discovery_cases.json"))
    parser.add_argument("--as-of", default="20261221")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    import psycopg
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    themes = json.loads(args.cases.read_text(encoding="utf-8"))[args.split]
    shown_hits = found_hits = total = 0
    with psycopg.connect(os.environ["DART_DATABASE_URL"], connect_timeout=8) as connection:
        connection.read_only = True
        repository = PostgresFinancialRepository(connection)
        roster = repository.list_companies(datetime.strptime(args.as_of, "%Y%m%d").date())
        for theme, expected in themes.items():
            started = time.perf_counter()
            result = answer_company_discovery(repository, f"{theme} 관련 회사", theme, roster, as_of=args.as_of)
            seconds = time.perf_counter() - started
            shown = {c["corp_name"] for c in result["companies"]}
            found = {item.corp_name for item in result["found"]}
            total += len(expected)
            shown_hits += len(shown & set(expected))
            found_hits += len(found & set(expected))
            print(f"{theme} {seconds:.1f}초 표시 {len(shown & set(expected))}/{len(expected)} "
                  f"빠짐 {[n for n in expected if n not in shown]}", flush=True)
            if args.verbose:
                for item in result["found"]:
                    print(f"   {item.relation:8} {item.corp_name} | {item.evidence[:80]}")
    print(f"대표 회사 표시 {shown_hits}/{total} ({shown_hits / total:.1%}), 찾음 {found_hits}/{total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
