"""종목 한눈에 보기 답변 평가. 화면에 보이는 글을 채점하고 DB는 읽기만 함.

채점 규칙
- 금액: 표시한 가장 작은 단위 안의 버림을 허용. 비율은 0.01%p, EPS는 1원 이내.
- 증감, 배당, 직원 수, 지분율, 공시 건수와 최근 접수번호: 해당 항목에 그대로 있어야 맞음.
- 이어지는 대화는 마지막 답변만 채점. 한 문항의 조건을 모두 만족해야 맞음.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

from evaluate_financial_companies import load_app, money_values

NAMES = {"revenue": "매출액", "operating_profit": "영업이익", "net_income": "당기순이익", "total_assets": "자산총계",
         "total_liabilities": "부채총계", "total_equity": "자본총계", "debt_ratio": "부채비율", "current_ratio": "유동비율",
         "roe": "자기자본이익률(ROE)", "roa": "총자산이익률(ROA)", "eps": "주당순이익(EPS)", "free_cash_flow": "잉여현금흐름"}
RATIOS = {"debt_ratio", "current_ratio", "roe", "roa"}


def sections(answer: str) -> dict[str, list[str]]:
    """제목별 줄."""
    found: dict[str, list[str]] = {"": []}
    title = ""
    for line in answer.splitlines():
        if match := re.fullmatch(r"\[(.+)\]", line):
            title = match[1]
            found[title] = []
        else:
            found[title].append(line)
    return found


def metric_lines(parts: dict[str, list[str]], metric: str, quarter: bool) -> tuple[str, str]:
    """지표가 적힌 줄과 바로 아래 증감 줄."""
    for title, lines in parts.items():
        if ("3분기" in title) != quarter:
            continue
        for index, line in enumerate(lines):
            if line.startswith(f"- {NAMES[metric]}:") or (metric == "free_cash_flow" and title.startswith(NAMES[metric])
                                                           and line.startswith("- ")):
                below = lines[index + 1] if index + 1 < len(lines) else ""
                return line, below if "전년 대비" in below else ""
    return "", ""


def shown_value(line: str, period: str) -> str:
    """그 기간의 값이 적힌 부분."""
    if period == "2026Q3":
        return line.partition(":")[2].partition("(")[0]
    if period == "2025Q3":
        return line.partition("전년 같은 분기")[2]
    match = re.search(rf"{period}년 ([^→]*)", line)
    return match[1] if match else ""


def same(metric: str, text: str, expected: Decimal) -> bool:
    if metric in RATIOS or metric == "eps":
        match = re.match(r"\s*(-?[\d,]+(?:\.\d+)?)", text)
        limit = Decimal("0.01") if metric in RATIOS else Decimal(1)
        return bool(match) and abs(Decimal(match[1].replace(",", "")) - expected) <= limit
    values = money_values(text)
    return bool(values) and abs(values[0][0] - expected) < values[0][1]


def has_number(text: str, number: str) -> bool:
    return bool(re.search(rf"(?<![\d.,]){re.escape(str(number))}(?![\d]|[.,]\d)", text))


def grade(expect: dict, status: int, body: dict) -> list[str]:
    """틀린 이유 목록. 비어 있으면 맞음."""
    route = expect.get("route")
    if route == "refuse":
        return [] if status == 400 else [f"거부해야 하는데 {body.get('route')}로 답함"]
    if status != 200:
        return [f"HTTP {status}: {str(body.get('detail') or '')[:150]}"]
    errors = []
    if route == "not_overview" and body["route"] == "overview" or route not in (None, "not_overview", body["route"]):
        errors.append(f"방식: 정답 {route}, 실제 {body['route']}")
    answer = body["answer"]
    parts = sections(answer)
    if "basis" in expect and body.get("financial_basis") != expect["basis"]:
        errors.append(f"재무기준: 정답 {expect['basis']}, 실제 {body.get('financial_basis')}")
    if body["route"] == "overview":
        for item in expect.get("values", []):
            line, _ = metric_lines(parts, item["metric"], "Q3" in item["period"])
            if not same(item["metric"], shown_value(line, item["period"]), Decimal(str(item["value"]).replace(",", ""))):
                errors.append(f"{item['metric']} {item['period']}: 정답 {item['value']}, 표시 {line!r}")
        for item in expect.get("changes", []):
            line, below = metric_lines(parts, item["metric"], "Q3" in item["period"])
            text = line if "Q3" in item["period"] else next(
                (p for p in re.split(r", (?=20\d\d년)", below.partition("전년 대비: ")[2]) if p.startswith(item["period"])), "")
            if item["text"].replace(",", "") not in re.sub(r"(?<=\d),(?=\d)", "", text):
                errors.append(f"{item['metric']} {item['period']} 증감: 정답 {item['text']}, 표시 {text!r}")
    else:
        # 수치 조회 답변은 원 단위로 표시
        for item in expect.get("values", []):
            if item["metric"] not in RATIOS and f"{Decimal(str(item['value'])):,.0f}" not in answer:
                errors.append(f"{item['metric']} {item['period']}: 정답 {item['value']}이 답변에 없음")
    tables = "\n".join(line for title, lines in parts.items()
                       if title.startswith("배당") or body["route"] != "overview" for line in lines)
    for item in expect.get("dividend", []):
        lines = [line for line in tables.splitlines() if "배당금" in line and "우선주" not in line]
        if not any(has_number(shown_value(line, str(item["year"])), item["value"]) for line in lines):
            errors.append(f"배당 {item['year']}: 정답 {item['value']}")
    for key, label in (("employees", "직원 수"), ("holder_share", "최대주주")):
        if key in expect and not any(has_number(line, expect[key]) for line in tables.splitlines() if label in re.sub(r"직 원 수", "직원 수", line)):
            errors.append(f"{label}: 정답 {expect[key]}")
    if "events" in expect:
        text = "\n".join(next((lines for title, lines in parts.items() if title.startswith("증자")), []))
        total, latest = expect["events"]["total"], expect["events"].get("latest_rcept_no")
        count = re.search(r"공시 ([\d,]+)건:", text)
        if (int(count[1].replace(",", "")) if count else 0) != total or not total and "없습니다" not in text:
            errors.append(f"공시 건수: 정답 {total}, 표시 {count[1] if count else '없음'}")
        links = re.findall(r"rcpNo=(\d{14})", text)
        if latest and links[:1] != [latest]:
            errors.append(f"최근 공시: 정답 {latest}, 표시 {links[:1]}")
    errors += [f"빠진 말: {word}" for word in expect.get("contains", []) if word not in answer]
    errors += [f"있으면 안 되는 말: {word}" for word in expect.get("absent", []) if word in answer]
    for metric in expect.get("absent_metrics", []):
        line, _ = metric_lines(parts, metric, False)
        if re.search(r"\d(?:억|조|만|원|%| )", re.sub(r"20\d\d년", "", line)):
            errors.append(f"보여주면 안 되는 값: {line!r}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="종목 한눈에 보기 평가")
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/company_overview_cases.json"))
    args = parser.parse_args(argv)
    from fastapi.testclient import TestClient
    client = TestClient(load_app(), raise_server_exceptions=False)
    total, passed, spent = Counter(), Counter(), []
    for case in json.loads(args.cases.read_text(encoding="utf-8")):
        session = None
        for question in case["turns"]:
            started = time.perf_counter()
            response = client.post("/api/v1/financial-chat",
                                   json={"question": question, "mode": "auto", "session_id": session})
            body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
            session = body.get("session_id") or session
            if body.get("route") == "overview":
                spent.append(time.perf_counter() - started)
        errors = grade(case["expect"], response.status_code, body)
        total[case["kind"]] += 1
        passed[case["kind"]] += not errors
        if errors:
            print(f"틀림 [{case['id']}] {' / '.join(case['turns'])}", *(f"  - {error}" for error in errors), sep="\n")
    print(*(f"{kind}: {passed[kind]}/{count}" for kind, count in total.items()), sep="\n")
    print(f"전체: {passed.total()}/{total.total()}")
    if spent:
        print(f"한눈에 보기 응답 시간: 중앙값 {sorted(spent)[len(spent) // 2]:.1f}초, 최대 {max(spent):.1f}초")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
