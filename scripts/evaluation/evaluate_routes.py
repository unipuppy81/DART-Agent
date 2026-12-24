"""질문 자동 분기 정확도 평가. 답변은 만들지 않고 방식만 확인."""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path

from dart_agent.agent.company_discovery import _reject_advice, parse_theme
from dart_agent.agent.financial_query import QueryError, reject_unsupported_scope
from dart_agent.agent.llm_financial import UNSUPPORTED
from dart_agent.agent.postgres_financial import PostgresFinancialRepository
from dart_agent.agent.question_router import names_company, reject_advice, route_question


def decide(question: str, roster: list) -> str:
    try:
        if parse_theme(question, roster) is not None:
            _reject_advice(question, 2025)
            return "discovery"
        reject_advice(question)
        if not names_company(question, roster) or UNSUPPORTED.search(question):
            return "refuse"
        route = route_question(question, roster)
        if route == "financial":
            reject_unsupported_scope(question)
        return route
    except QueryError:
        return "refuse"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="자동 분기 평가")
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/question_routes.json"))
    args = parser.parse_args(argv)
    import psycopg
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    with psycopg.connect(os.environ["DART_DATABASE_URL"], connect_timeout=8) as connection:
        connection.read_only = True
        roster = PostgresFinancialRepository(connection).list_companies(
            datetime.strptime("20261221", "%Y%m%d").date())
    hits = total = 0
    for expected, questions in json.loads(args.cases.read_text(encoding="utf-8")).items():
        for question in questions:
            got = decide(question, roster)
            total += 1
            hits += got == expected
            if got != expected:
                print(f"{expected} → {got}: {question}")
    print(f"분기 정확도 {hits}/{total} ({hits / total:.1%})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
