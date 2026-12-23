"""POSTGRES PASS 지표만 사용한 기업 재무분석 CLI."""
from __future__ import annotations
import argparse
import os
import sys
from pathlib import Path
from dotenv import load_dotenv
from dart_agent.agent.financial_analysis import analyze_financials, format_analysis
from dart_agent.agent.financial_query import QueryError
from dart_agent.agent.postgres_financial import PostgresFinancialRepository


def main() -> int:
    parser = argparse.ArgumentParser(description="PASS 재무데이터 기반 기업 비교분석")
    parser.add_argument("companies", nargs="+", help="기업명 1~2개")
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--basis", choices=("CFS", "OFS"), default="CFS")
    parser.add_argument("--as-of", default="20261221")
    args = parser.parse_args()
    load_dotenv(Path.cwd() / ".env")
    url = os.environ.get("DART_DATABASE_URL", "").strip()
    if not url:
        print("DART_DATABASE_URL 환경변수를 설정하세요.", file=sys.stderr)
        return 1
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=8) as conn:
            conn.read_only = True
            report = analyze_financials(PostgresFinancialRepository(conn), args.companies,
                                        year=args.year, basis=args.basis, as_of=args.as_of)
        print(format_analysis(report))
        return 0
    except (QueryError, psycopg.Error, ValueError) as exc:
        print(f"분석 실패: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
