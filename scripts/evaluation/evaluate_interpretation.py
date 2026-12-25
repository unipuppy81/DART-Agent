"""처음 보는 질문으로 해석 방식 평가. 화면에 보이는 답을 채점하고 DB는 읽기만 함.

채점 결과
- 맞음: 필요한 값이 모두 있음. 거부 문항은 거부.
- 틀린 답: 값이 틀리거나 빠짐. 거부 문항에 답함.
- 잘못 거부: 답할 수 있는 질문을 거부하거나 찾지 못함.
- 다른 기능: 허용하지 않은 기능으로 갔고 필요한 값도 없음.
- 판정 필요: 글로 적은 모범 답과 비교해야 함.
- 오류: 서버나 모델 호출 실패.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

from evaluate_financial_companies import LOSS, NUMBER, load_app, money_values, percent_values

OK, WRONG, REFUSED, OTHER, JUDGE, ERROR = "맞음", "틀린 답", "잘못 거부", "다른 기능", "판정 필요", "오류"
STATUSES = (OK, WRONG, REFUSED, OTHER, JUDGE, ERROR)
CHECKS = {"amount": "value", "ratio": "value", "number": "value", "companies": "names", "text": "any", "judge": "answer"}
FEATURES = {"financial", "discovery", "filing", "analysis", "integrated", "table", "screen", "event", "overview"}


def squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def has_amount(answer: str, expected: Decimal) -> bool:
    """표시한 가장 작은 단위 안의 차이는 허용."""
    for line in answer.splitlines():
        for value, unit in money_values(line):
            if abs(value - expected) < unit:
                return True
            if expected < 0 and LOSS.search(line) and abs(value + expected) < unit:
                return True
    return False


def has_ratio(answer: str, expected: Decimal) -> bool:
    return any(abs(value - expected) <= max(unit, Decimal("0.01")) for value, unit in percent_values(answer))


def has_number(answer: str, expected: Decimal) -> bool:
    for token in re.findall(rf"-?{NUMBER}", answer):
        if Decimal(token.replace(",", "")) == expected:
            return True
    return False


def has_companies(answer: str, body: dict, check: dict) -> bool:
    listed = [c.get("corp_name", "") for c in body.get("companies") or [] if isinstance(c, dict)]
    if listed:
        places = [listed.index(name) for name in check["names"] if name in listed]
    else:
        places = [answer.find(name) for name in check["names"] if name in answer]
    if len(places) < check.get("min", len(check["names"])):
        return False
    return not check.get("ordered") or places == sorted(places)


def passes(check: dict, answer: str, body: dict) -> bool:
    kind = check["type"]
    if kind == "amount":
        return has_amount(answer, Decimal(str(check["value"]).replace(",", "")))
    if kind == "ratio":
        return has_ratio(answer, Decimal(str(check["value"])))
    if kind == "number":
        return has_number(answer, Decimal(str(check["value"]).replace(",", "")))
    if kind == "companies":
        return has_companies(answer, body, check)
    return any(squash(word) in squash(answer) for word in check["any"])


def grade(expect: dict, status: int, body: dict) -> tuple[str, list[str]]:
    """결과와 만족하지 못한 조건."""
    if status not in (200, 400):
        return ERROR, [f"HTTP {status}"]
    refused = status == 400 or body.get("answered") is False
    if expect.get("refuse"):
        return (OK, []) if refused else (WRONG, ["거부해야 하는데 답함"])
    if refused:
        return REFUSED, []
    answer = str(body.get("answer") or "")
    failed = [json.dumps(c, ensure_ascii=False) for c in expect["checks"]
              if c["type"] != "judge" and not passes(c, answer, body)]
    if failed:
        return (WRONG if body.get("route") in expect["accept"] else OTHER), failed
    if any(c["type"] == "judge" for c in expect["checks"]):
        return JUDGE, []
    return OK, []


def validate(cases: list[dict]) -> list[str]:
    """문항 형식 오류. 질문 내용은 출력하지 않음."""
    errors = []
    for case in cases:
        name, expect = case.get("id", "?"), case.get("expect") or {}
        turns = case.get("turns") or []
        if not turns or not all(isinstance(t, str) and 3 <= len(t) <= 300 for t in turns):
            errors.append(f"{name}: 질문 형식")
        if expect.get("refuse"):
            continue
        if not expect.get("checks") or not set(expect.get("accept") or []) <= FEATURES or not expect.get("accept"):
            errors.append(f"{name}: 정답 형식")
            continue
        for check in expect["checks"]:
            field = CHECKS.get(check.get("type"))
            if field is None or field not in check:
                errors.append(f"{name}: 조건 형식 {check.get('type')}")
    errors += [f"{name}: id 중복" for name, count in Counter(c.get("id") for c in cases).items() if count > 1]
    return errors


def current_asker():
    """앱의 채팅 API로 묻는 지금 방식."""
    from fastapi.testclient import TestClient
    client = TestClient(load_app(), raise_server_exceptions=False)

    def conversation():
        session = None

        def ask(question: str) -> tuple[int, dict]:
            nonlocal session
            response = client.post("/api/v1/financial-chat",
                                   json={"question": question, "mode": "auto", "session_id": session})
            try:
                body = response.json()
            except ValueError:
                body = {}
            session = body.get("session_id") or session
            return response.status_code, body
        return ask
    return conversation


def new_asker():
    """앱에 연결하지 않은 모델 해석 방식. 연결 방식과 오류 처리는 앱과 같음."""
    import os

    import psycopg
    from dotenv import load_dotenv

    from dart_agent.agent.financial_query import QueryError
    from dart_agent.agent.interpreter.engine import Session, answer
    from dart_agent.agent.llm_financial import LLMServiceError
    from dart_agent.disclosures.filing_rag import FilingRagError

    load_app()
    app = sys.modules["financial_app"]
    load_dotenv(Path.cwd() / ".env")

    def conversation():
        session = Session()

        def ask(question: str) -> tuple[int, dict]:
            try:
                with psycopg.connect(os.environ["DART_DATABASE_URL"], connect_timeout=8) as connection:
                    connection.read_only = True
                    return 200, answer(app, app.PassOnlyFinancialRepository(connection), question, session)
            except (QueryError, FilingRagError) as exc:
                return 400, {"detail": str(exc)}
            except LLMServiceError as exc:
                return 503, {"detail": str(exc)}
            except Exception as exc:
                return 500, {"detail": f"{type(exc).__name__}: {exc}"}
        return ask
    return conversation


def run(cases: list[dict], conversation) -> list[dict]:
    results = []
    for case in cases:
        ask = conversation()
        for question in case["turns"]:
            started = time.perf_counter()
            http, body = ask(question)
            seconds = time.perf_counter() - started
        status, failed = grade(case["expect"], http, body)
        results.append({"id": case["id"], "category": case["category"], "turns": case["turns"], "status": status,
                        "failed": failed, "route": body.get("route"), "seconds": round(seconds, 2),
                        "http": http, "interpreter": body.get("interpreter"), "plan": body.get("plan"), "answered": body.get("answered"),
                        "companies": [{"corp_name": c.get("corp_name")} for c in body.get("companies") or []
                                      if isinstance(c, dict)],
                        "resolved_question": body.get("resolved_question"),
                        "answer": body.get("answer") or str(body.get("detail") or "")})
    return results


def summary(results: list[dict], cases: list[dict]) -> str:
    total = Counter(r["status"] for r in results)
    refuse = {c["id"] for c in cases if c["expect"].get("refuse")}
    lines = [" / ".join(f"{name} {total[name]}" for name in STATUSES) + f" (전체 {len(results)})",
             f"거부해야 할 질문: {sum(r['status'] == OK for r in results if r['id'] in refuse)}/{len(refuse)} 거부"]
    for category in dict.fromkeys(r["category"] for r in results):
        own = Counter(r["status"] for r in results if r["category"] == category)
        lines.append(f"  {category}: " + ", ".join(f"{name} {own[name]}" for name in STATUSES if own[name]))
    seconds = sorted(r["seconds"] for r in results)
    lines.append(f"응답 시간: 중앙값 {statistics.median(seconds):.2f}초, "
                 f"95% {seconds[int(len(seconds) * 0.95) - 1]:.2f}초, 최대 {seconds[-1]:.2f}초")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="질문 해석 평가")
    parser.add_argument("--split", choices=("dev", "holdout", "holdout2", "holdout3"), default="dev")
    parser.add_argument("--interpreter", choices=("current", "new"), default="current")
    parser.add_argument("--label", help="결과 파일에 붙일 이름. 없으면 해석 방식 이름")
    parser.add_argument("--check", action="store_true", help="문항 형식만 확인")
    parser.add_argument("--regrade", action="store_true", help="저장한 답을 다시 채점")
    parser.add_argument("--verdicts", type=Path, help="사람이나 채점자가 정한 결과 {id: 결과}")
    args = parser.parse_args(argv)
    cases = json.loads(Path(f"benchmarks/interpretation_{args.split}.json").read_text(encoding="utf-8"))
    errors = validate(cases)
    if errors or args.check:
        print(*errors, sep="\n")
        print(f"문항 {len(cases)}개, 형식 오류 {len(errors)}개",
              dict(Counter(c.get("category") for c in cases)))
        return 1 if errors else 0
    path = Path("data/reports/interpretation") / f"{args.split}_{args.label or args.interpreter}.json"
    if args.regrade:
        results = json.loads(path.read_text(encoding="utf-8"))
        expects = {c["id"]: c["expect"] for c in cases}
        for r in results:
            r["status"], r["failed"] = grade(expects[r["id"]], r["http"], r)
    else:
        results = run(cases, new_asker() if args.interpreter == "new" else current_asker())
    if args.verdicts:
        verdicts = json.loads(args.verdicts.read_text(encoding="utf-8"))
        for r in results:
            if r["id"] in verdicts:
                r["status"] = verdicts[r["id"]]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    # 확인용은 문항과 틀린 내용을 출력하지 않음
    if args.split == "dev":
        for r in results:
            if r["status"] != OK:
                print(f"{r['status']} [{r['id']}] {' / '.join(r['turns'])} → {r['route']}")
                print("   ", r["answer"].replace("\n", " | ")[:300])
                for item in r["failed"]:
                    print("    조건:", item[:200])
    print(summary(results, cases))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
