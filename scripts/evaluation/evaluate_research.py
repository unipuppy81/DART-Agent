"""여러 단계 질의를 모델이 순서를 정하는 방식과 고정 순서 방식으로 비교. DB는 읽기만 함.

- agent: 모델이 도구를 차례로 선택
- fixed: 검색은 같고 이후 순서를 코드가 정함
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from evaluate_financial_companies import load_app

from dart_agent.agent.conversation_memory import load_aliases, reject_unknown_company, replace_aliases
from dart_agent.agent.financial_query import QueryError, _select_companies
from dart_agent.agent.interpreter.engine import _reject_early
from dart_agent.agent.llm_financial import LLMServiceError
from dart_agent.agent.local_llm_financial import _request_json
from dart_agent.agent.research.agent import research
from dart_agent.agent.research.pipeline import explain_changes

AS_OF = "20261221"
OUT = Path("data/reports/research")
def fixed(repository, question: str, request) -> dict:
    """앱이 쓰는 고정 순서."""
    roster = repository.list_companies(datetime.strptime(AS_OF, "%Y%m%d").date())
    asked = replace_aliases(question, roster, load_aliases(Path("configs/company_aliases.json")))
    reject_unknown_company(question, roster, load_aliases(Path("configs/company_aliases.json")))
    _reject_early(asked)
    try:
        named = _select_companies(asked, roster)
    except QueryError as exc:
        if "찾지 못했습니다" not in str(exc):
            raise
        named = ()
    return explain_changes(repository, asked, roster, named)


def run(cases: list[dict], mode: str) -> list[dict]:
    import psycopg
    from dotenv import load_dotenv

    load_app()
    app = sys.modules["financial_app"]
    load_dotenv(Path.cwd() / ".env")
    results = []
    for case in cases:
        calls = []

        def request(*args, **kwargs):
            calls.append(1)
            return _request_json(*args, **kwargs)

        body, status = {}, "ok"
        started = time.perf_counter()
        try:
            with psycopg.connect(os.environ["DART_DATABASE_URL"], connect_timeout=8) as connection:
                connection.read_only = True
                repository = app.PassOnlyFinancialRepository(connection)
                body = (fixed(repository, case["question"], request) if mode == "fixed"
                        else research(repository, case["question"], request=request))
        except QueryError as exc:
            status, body = "refused", {"answer": str(exc)}
        except (LLMServiceError, Exception) as exc:
            status, body = "error", {"answer": f"{type(exc).__name__}: {exc}"}
        results.append({"id": case["id"], "status": status, "seconds": round(time.perf_counter() - started, 1),
                        "calls": len(calls), "answer": body.get("answer", ""),
                        "companies": [c["corp_name"] for c in body.get("companies") or []],
                        "reasons": body.get("reasons") or []})
        print(f"{case['id']} {status} {results[-1]['seconds']}초 모델 {len(calls)}회", flush=True)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="여러 단계 질의 평가")
    parser.add_argument("--mode", choices=("agent", "fixed"), required=True)
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/research_cases.json"))
    parser.add_argument("--label", help="결과 파일 이름. 없으면 방식 이름")
    args = parser.parse_args(argv)
    results = run(json.loads(args.cases.read_text(encoding="utf-8")), args.mode)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{args.label or args.mode}.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
