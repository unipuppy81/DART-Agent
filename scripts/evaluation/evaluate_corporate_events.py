"""증자·감자·사채·자기주식 사건 답변 평가. 모델 없이 웹 API 경로로 채점."""
from __future__ import annotations

import argparse
import json
import re
import socket
from collections import Counter
from pathlib import Path

from evaluate_answers import load_app

MODEL_PORT = 11434
AMOUNT = re.compile(r"(?:([\d,]+)조)?\s*(?:([\d,]+(?:\.\d+)?)억)?\s*(?:([\d,]+(?:\.\d+)?)만)?\s*(?:([\d,]+)\s*)?원")
RANKED = re.compile(r"^\s*\d+\.\s+(.+?)\s*\(\w{6}\)", re.M)
EMPTY = re.compile(r"(?:공시|회사|곳|내역|결과)(?:가|이|는|은)?\s*없")
UNITS = (10**12, 10**8, 10**4, 1)


def block_model() -> None:
    """모델 서버 연결을 막아 규칙만으로 답하는지 확인."""
    connect = socket.socket.connect

    def guarded(self, address):
        if isinstance(address, tuple) and address[1] == MODEL_PORT:
            raise ConnectionRefusedError("평가 중에는 모델을 쓰지 않습니다.")
        return connect(self, address)
    socket.socket.connect = guarded


def amounts(text: str) -> list[float]:
    """글에 나온 원 단위 금액."""
    found = []
    for parts in AMOUNT.findall(text):
        if any(parts):
            found.append(sum(float(p.replace(",", "")) * u for p, u in zip(parts, UNITS) if p))
    return found


def close(shown: float, truth: float) -> bool:
    """억 단위 표기의 올림·버림 차이를 허용."""
    tolerance = 1e8 if truth >= 1e8 else max(1e4, truth * 0.01)
    return abs(shown - truth) <= tolerance


def count(text: str, pattern: str) -> int | None:
    match = re.search(pattern, text)
    return int(match.group(1).replace(",", "")) if match else None


def event_errors(expected: dict, facts: dict[str, dict], text: str) -> list[str]:
    """사건 하나의 저장값과 화면 표기를 함께 확인."""
    number = expected["rcept_no"]
    fact = facts.get(number)
    if fact is None:
        return [f"사건 {number} 없음"]
    errors = []
    if fact["corp_code"] != expected["corp_code"]:
        errors.append(f"{number} 회사 {fact['corp_code']}")
    if "date" in expected and fact["date"] != expected["date"]:
        errors.append(f"{number} 날짜 {fact['date']} (정답 {expected['date']})")
    for field in ("amount", "shares", "price", "percent"):
        if field not in expected:
            continue
        truth = expected[field]
        if fact.get(field) is None or abs(float(fact[field]) - truth) > 0.005:
            errors.append(f"{number} {field} {fact.get(field)} (정답 {truth})")
        elif field == "amount":
            if not any(close(value, truth) for value in amounts(text)):
                errors.append(f"{number} 답에 금액 {truth:,} 없음")
        elif (f"{truth:,}" if field != "percent" else f"{truth:g}") not in text:
            errors.append(f"{number} 답에 {field} {truth} 없음")
    return errors


def grade(expect: dict, status: int, body: dict) -> list[str]:
    """어긋난 점 목록. 비어 있으면 정답."""
    text = body.get("answer") or str(body.get("detail") or "")
    fact_list = [f for f in body.get("facts") or [] if f.get("event")]
    if status not in (200, 400):
        return [f"응답 {status}"]
    if expect.get("refuse"):
        errors = ["거부하지 않고 사건을 답함"] if fact_list else []
        if status == 200 and not fact_list and body.get("route") != "event":
            errors.append(f"다른 경로로 답함: {body.get('route')}")
        if EMPTY.search(text):
            errors.append("거부가 아니라 없다고 답함")
        return errors
    if expect.get("none"):
        if fact_list:
            return ["없는 사건을 답함"]
        return [] if EMPTY.search(text) else ["없다고 답하지 않음"]
    if status != 200 or body.get("route") != "event":
        return [f"응답 {status}, 경로 {body.get('route')}"]

    errors = []
    facts = {f["rcept_no"]: f for f in fact_list}
    names = RANKED.findall(text)
    shown = set(names) | {c["corp_name"] for c in body.get("companies") or []}
    for item in expect.get("events", []):
        errors += event_errors(item, facts, text)
    for key, pattern in (("event_count", r"공시 ([\d,]+)건"), ("company_count", r"회사 ([\d,]+)곳")):
        if key in expect and (found := count(text, pattern)) != expect[key]:
            errors.append(f"{key} {found} (정답 {expect[key]})")
    if "total" in expect:
        sums = amounts(" ".join(re.findall(r"합계 [^\n]*?원", text)))
        if not any(close(value, expect["total"]) for value in [*sums, sum(sums)]):
            errors.append(f"합계 {sums} (정답 {expect['total']:,})")
    if "top" in expect and names[:len(expect["top"])] != expect["top"]:
        errors.append(f"순위 {names[:len(expect['top'])]} (정답 {expect['top']})")
    if missing := [n for n in expect.get("must_include", []) if n not in shown]:
        errors.append(f"빠진 회사 {missing}")
    if extra := [n for n in expect.get("must_exclude", []) if n in shown]:
        errors.append(f"잘못 넣은 회사 {extra}")
    return errors


def ask(client, case: dict) -> tuple[int, dict]:
    """이어 묻기는 한 세션으로 묻고 마지막 답을 돌려줌."""
    session = None
    status, body = 0, {}
    for question in case.get("turns") or [case["question"]]:
        response = client.post("/api/v1/financial-chat", json={
            "question": question, "mode": "auto", "session_id": session})
        status = response.status_code
        try:
            body = response.json()
        except ValueError:
            body = {}
        session = body.get("session_id") or session
    return status, body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="증자·감자·사채·자기주식 사건 답변 평가")
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/corporate_event_cases.json"))
    parser.add_argument("--kind", help="이 종류의 문항만 실행")
    parser.add_argument("--verbose", action="store_true", help="맞은 문항의 답도 출력")
    args = parser.parse_args(argv)
    cases = [c for c in json.loads(args.cases.read_text(encoding="utf-8"))
             if args.kind in (None, c["kind"])]
    if not cases:
        parser.error("해당하는 문항이 없습니다.")
    block_model()
    from fastapi.testclient import TestClient
    client = TestClient(load_app(), raise_server_exceptions=False)
    total, passed = Counter(), Counter()
    for case in cases:
        status, body = ask(client, case)
        errors = grade(case["expect"], status, body)
        total[case["kind"]] += 1
        passed[case["kind"]] += not errors
        if errors or args.verbose:
            question = " → ".join(case.get("turns") or [case["question"]])
            text = body.get("answer") or str(body.get("detail") or "")
            print(f"[{'틀림' if errors else '맞음'}] {case['id']} {question}")
            for error in errors:
                print(f"  - {error}")
            print("  답: " + " / ".join(text.split("\n"))[:300])
    for kind in total:
        print(f"{kind}: {passed[kind]}/{total[kind]} ({passed[kind] / total[kind]:.0%})")
    print(f"전체: {passed.total()}/{total.total()} ({passed.total() / total.total():.1%})")
    return 0 if passed.total() == total.total() else 1


if __name__ == "__main__":
    raise SystemExit(main())
