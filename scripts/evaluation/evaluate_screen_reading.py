"""조건 질문을 읽는 방식과 모델 비교. 정답 회사 목록과 대조하고 DB는 읽기만 함.

- rewrite: 정해진 표현으로 바꿔 쓰고 규칙 해석기가 읽은 뒤 대조
- direct: 모델이 검색 조건을 직접 채움
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

from evaluate_financial_companies import load_app

from dart_agent.agent.financial_query import QueryError
from dart_agent.agent.local_llm_financial import _request_json
from dart_agent.agent.research import screen_direct, screen_query
from dart_agent.agent.screening import answer_screen


def small_context(url, json=None, **kwargs):
    """8GB 그래픽카드에 8B 모델이 올라가도록 문맥을 줄임."""
    import requests

    return requests.post(url, json={**json, "options": {**json["options"], "num_ctx": 4096}}, **kwargs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="조건 질문 읽기 비교")
    parser.add_argument("--method", choices=("rewrite", "direct"), required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--split", choices=("dev", "holdout"), default="dev")
    args = parser.parse_args(argv)
    import psycopg
    from dotenv import load_dotenv

    load_app()
    app = sys.modules["financial_app"]
    load_dotenv(Path.cwd() / ".env")
    cases = json.loads(Path(f"benchmarks/screen_{args.split}.json").read_text(encoding="utf-8"))

    def request(*call):
        return _request_json(*call, model=args.model, transport_post=small_context)

    results = []
    with psycopg.connect(os.environ["DART_DATABASE_URL"], connect_timeout=8) as connection:
        connection.read_only = True
        repository = app.PassOnlyFinancialRepository(connection)
        roster = repository.list_companies(date(2026, 12, 21))
        for case in cases:
            question, got, detail = case["question"], [], ""
            started = time.perf_counter()
            try:
                screen = (screen_query.read_screen(question, request)[1] if args.method == "rewrite"
                          else screen_direct.read_screen(question, request))
                answered = answer_screen(repository, question, screen, roster)
                got = [c["corp_name"] for c in answered["companies"]]
                status = "맞음" if got == case["companies"] else "틀림"
                detail = str(screen)
            except QueryError as exc:
                status, detail = "거부", str(exc).splitlines()[0]
            results.append({"id": case["id"], "status": status, "companies": got, "detail": detail,
                            "seconds": round(time.perf_counter() - started, 1)})
    out = Path("data/reports/screen_reading")
    out.mkdir(parents=True, exist_ok=True)
    name = f"{args.split}_{args.method}_{args.model.split(':')[0]}_{args.model.split(':')[1].split('-')[0]}"
    (out / f"{name}.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    total = {s: sum(r["status"] == s for r in results) for s in ("맞음", "틀림", "거부")}
    seconds = sorted(r["seconds"] for r in results)
    print(name, total, f"중앙값 {seconds[len(seconds) // 2]}초, 최대 {seconds[-1]}초")
    # 확인용은 개수만 출력
    if args.split == "dev":
        for r in results:
            if r["status"] != "맞음":
                print("  ", r["id"], r["status"], r["detail"][:160])
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
