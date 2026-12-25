"""질문 자동 분기 정확도 평가. 답변은 만들지 않고 방식만 확인."""
from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime
from pathlib import Path

from dart_agent.agent.company_discovery import _reject_advice, parse_theme
from dart_agent.agent.financial_query import QueryError, reject_unsupported_scope
from dart_agent.agent.llm_financial import UNSUPPORTED, reject_ambiguous_metric_question
from dart_agent.agent.postgres_financial import PostgresFinancialRepository
from dart_agent.agent.quarterly import detect_quarter
from dart_agent.agent.question_router import names_company, reject_advice, route_question, spell_results
from dart_agent.agent.company_overview import plan_overview
from dart_agent.agent.conversation_memory import reject_misspelled_company
from dart_agent.agent.event_search import plan_events
from dart_agent.agent.screening import company_ratios, plan_screen
from dart_agent.storage.postgres_events import Coverage


# 분기만 확인하므로 자료 기간은 고정
COVERAGE = Coverage(date(2025, 1, 1), date(2026, 12, 25))


def decide(question: str, roster: list) -> str:
    try:
        if plan_events(question, roster, COVERAGE) is not None:
            reject_advice(question)
            return "event"
        if plan_screen(question, roster) is not None:
            reject_advice(question)
            return "screen"
        if plan_overview(question, roster) is None and parse_theme(question, roster) is not None:
            _reject_advice(question, 2025)
            return "discovery"
        reject_advice(question)
        reject_misspelled_company(question, roster)
        question = spell_results(question, roster)
        if detect_quarter(question) is None and UNSUPPORTED.search(question):
            return "refuse"
        if not names_company(question, roster):
            return "refuse"
        if plan_overview(question, roster):
            return "overview"
        if company_ratios(question):
            return "financial"
        route = route_question(question, roster)
        if route == "financial":
            reject_unsupported_scope(question)
            reject_ambiguous_metric_question(question)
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
