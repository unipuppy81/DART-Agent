"""이어지는 대화에서 방식과 회사를 바르게 기억하는지 평가."""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path

from evaluate_answers import load_app

from dart_agent.agent.financial_query import QueryError, _select_companies
from dart_agent.agent.postgres_financial import PostgresFinancialRepository


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="여러 턴 대화 평가")
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/conversation_cases.json"))
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    import psycopg
    from dotenv import load_dotenv
    from fastapi.testclient import TestClient
    load_dotenv(Path.cwd() / ".env")
    with psycopg.connect(os.environ["DART_DATABASE_URL"], connect_timeout=8) as connection:
        connection.read_only = True
        roster = PostgresFinancialRepository(connection).list_companies(
            datetime.strptime("20261221", "%Y%m%d").date())
    client = TestClient(load_app())
    hits = total = 0
    for case in json.loads(args.cases.read_text(encoding="utf-8")):
        session_id = None
        for question, route, expected in case["turns"]:
            response = client.post("/api/v1/financial-chat", json={
                "question": question, "mode": "auto", "session_id": session_id})
            body = response.json()
            session_id = body.get("session_id") or session_id
            got = body.get("route") if response.status_code == 200 else (
                "refuse" if response.status_code == 400 else str(response.status_code))
            resolved = body.get("resolved_question") or ""
            try:
                names = {c.corp_name for c in _select_companies(resolved, roster)} if resolved else set()
            except QueryError:
                names = set()
            ok = got == route and (expected is None or (
                len(names) == expected if isinstance(expected, int) else names == set(expected)))
            total += 1
            hits += ok
            if args.verbose or not ok:
                text = str(body.get("detail") or body.get("answer") or "").replace("\n", " ")
                print(f"{'O' if ok else 'X'} [{case['name']}] {question} → {got} | {resolved} | {text[:150]}")
    print(f"대화 이어 가기 {hits}/{total} ({hits / total:.1%})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
