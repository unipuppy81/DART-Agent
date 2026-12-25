"""매출액 항목이 없는 금융회사와 영업수익 표기 회사의 채팅 답변 평가. DB는 읽기만 함.

채점 규칙
- 값: 응답 facts에 회사·지표·연도가 맞는 값이 있으면 그 값만 본다. 없으면 answer 글에서 찾는다.
- facts 비교: 금액은 원 단위 일치, 비율은 0.01%p 이내.
- 글 비교: 해당 회사 구간에서 지표 이름이 있는 줄을 본다. 그런 줄이 없으면 구간 전체를 본다.
  금액은 표시한 가장 작은 단위 안의 반올림·버림을 허용하되 정답과 1% 넘게 다르면 틀림.
  비율은 소수 한 자리 이상으로 적어야 하고, 표시한 마지막 자리 안의 차이를 허용.
  손실·적자·유출이라고 쓴 줄은 부호를 생략해도 맞음.
- 해당 없음: 그 지표의 값을 내지 않고 '해당 없음'을 밝혀야 맞음. '조회 불가'나 거부는 틀림.
- 순위·찾기: 응답 companies의 회사명을 보고, 비어 있으면 answer 글에서 찾는다.
- 한 문항의 조건을 모두 만족해야 맞음.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

RATIOS = {"operating_margin", "net_margin", "debt_ratio", "roe", "roa"}
LABELS = {
    "revenue": ("매출액", "매출", "영업수익"),
    "operating_profit": ("영업이익", "영업손실", "영업손익"),
    "net_income": ("당기순이익", "순이익", "순손실", "순손익"),
    "total_assets": ("자산총계", "총자산", "자산"),
    "total_liabilities": ("부채총계", "총부채", "부채"),
    "total_equity": ("자본총계", "총자본", "자본"),
    "operating_cash_flow": ("영업활동", "영업현금흐름"),
    "investing_cash_flow": ("투자활동", "투자현금흐름"),
    "financing_cash_flow": ("재무활동", "재무현금흐름"),
    "operating_margin": ("영업이익률",),
    "net_margin": ("순이익률",),
    "debt_ratio": ("부채비율",),
    "roe": ("ROE", "자기자본이익률"),
    "roa": ("ROA", "총자산이익률"),
}
UNITS = {"조": 10**12, "억": 10**8, "만": 10**4, "": 1}
NUMBER = r"\d[\d,]*(?:\.\d+)?"
MONEY = re.compile(rf"([-−△▲])?((?:{NUMBER}\s*[조억만]\s*)+(?:{NUMBER}\s*)?|{NUMBER}\s*)원?")
PERCENT = re.compile(rf"([-−△▲])?({NUMBER})\s*(?:%|퍼센트|프로)(?!p|포인트)")
LOSS = re.compile(r"손실|적자|유출|마이너스")


def money_values(text: str) -> list[tuple[Decimal, Decimal]]:
    """글의 금액을 (값, 가장 작은 표시 단위)로 변환."""
    found = []
    for match in MONEY.finditer(text):
        body = match.group(2)
        if not re.search(r"[조억만]", body) and not match.group().rstrip().endswith("원"):
            continue
        total, unit = Decimal(0), Decimal(1)
        for number, name in re.findall(rf"({NUMBER})\s*([조억만]?)", body):
            number = number.replace(",", "")
            total += Decimal(number) * UNITS[name]
            decimals = len(number.partition(".")[2])
            unit = Decimal(UNITS[name]) / 10**decimals
        found.append((-total if match.group(1) else total, unit))
    return found


def percent_values(text: str) -> list[tuple[Decimal, Decimal]]:
    """소수 한 자리 이상으로 적은 비율만 변환."""
    found = []
    for sign, number in PERCENT.findall(text):
        number = number.replace(",", "")
        decimals = len(number.partition(".")[2])
        if decimals:
            found.append((-Decimal(number) if sign else Decimal(number), Decimal(1) / 10**decimals))
    return found


def value_in_text(text: str, metric: str, expected: Decimal) -> bool:
    ratio = metric in RATIOS
    for line in text.splitlines():
        for value, unit in (percent_values if ratio else money_values)(line):
            if expected < 0 and value > 0 and LOSS.search(line):
                value = -value
            gap = abs(value - expected)
            close = gap <= unit if ratio else gap < unit and gap <= abs(expected) / 100
            if gap == 0 or close:
                return True
    return False


def has_label(line: str, metric: str) -> bool:
    if metric not in RATIOS:
        # 비율 이름에 든 금액 이름은 세지 않음
        for name in ("영업이익률", "순이익률", "부채비율", "자기자본이익률", "총자산이익률"):
            line = line.replace(name, "")
    if metric == "total_equity":
        line = line.replace("자본금", "")
    return any(name in line for name in LABELS[metric])


def name_positions(text: str, names: list[str]) -> list[tuple[int, str]]:
    """긴 이름부터 찾고, 앞에 글자가 붙은 이름은 다른 회사로 봄."""
    found = []
    for name in sorted(set(names), key=len, reverse=True):
        pattern = re.compile(rf"(?<![가-힣A-Za-z0-9]){re.escape(name)}")
        found += [(m.start(), name) for m in pattern.finditer(text)]
        text = pattern.sub(lambda m: "\0" * len(m.group()), text)
    return sorted(found)


def company_section(answer: str, company: str, companies: list[str]) -> str:
    """여러 회사 답변에서 회사 이름부터 다음 회사 이름 전까지."""
    if len(companies) < 2:
        return answer
    marks = name_positions(answer, companies)
    ends = [start for start, _ in marks[1:]] + [len(answer)]
    return "\n".join(answer[start:end] for (start, name), end in zip(marks, ends) if name == company)


def matching_facts(body: dict, metric: str, corp_code: str = "", year: int | None = None) -> list[dict]:
    """값이 있는 facts 중 회사·지표·연도가 맞는 것."""
    chosen = []
    for fact in body.get("facts") or []:
        fact_year = fact.get("year") or fact.get("bsns_year") or body.get("year")
        if (fact.get("metric_code") == metric and fact.get("available") and fact.get("value") is not None
                and (not corp_code or fact.get("corp_code") == corp_code)
                and (year is None or fact_year is None or int(fact_year) == year)):
            chosen.append(fact)
    return chosen


def check_value(expected: dict, companies: list[str], body: dict) -> str:
    """맞으면 빈 문자열, 틀리면 이유."""
    metric, want = expected["metric"], Decimal(expected["value"])
    label = f"{expected['company']} {expected['year']} {metric}"
    facts = matching_facts(body, metric, expected["corp_code"], expected["year"])
    if facts:
        try:
            values = [Decimal(str(fact["value"]).replace(",", "")) for fact in facts]
        except InvalidOperation:
            return f"{label}: facts 값을 숫자로 읽지 못함"
        limit = Decimal("0.01") if metric in RATIOS else Decimal(0)
        if any(abs(value - want) <= limit for value in values):
            return ""
        return f"{label}: 정답 {want}, facts {', '.join(map(str, values))}"
    section = company_section(body.get("answer") or "", expected["company"], companies)
    labeled = [line for line in section.splitlines() if has_label(line, metric)]
    if value_in_text("\n".join(labeled) if labeled else section, metric, want):
        return ""
    return f"{label}: 정답 {want}, 답변에 없음"


def check_not_applicable(metric: str, body: dict) -> str:
    if matching_facts(body, metric):
        return f"{metric}: 해당 없음인데 값을 답함"
    lines = [line for line in (body.get("answer") or "").splitlines() if has_label(line, metric)]
    read = percent_values if metric in RATIOS else money_values
    names = "|".join(name for name in LABELS[metric] if name != "영업수익")
    stated = re.compile(rf"(?:{names})(?:은|는|이|가)?\s*:?\s*([-−△▲]?\d.*)")
    if any((match := stated.search(line)) and read(match.group(1)) for line in lines):
        return f"{metric}: 해당 없음인데 값을 답함"
    if not any(re.search(r"해당\s*(?:사항\s*)?없", line) for line in lines):
        return f"{metric}: 해당 없음 표시가 없음"
    return ""


def listed_companies(body: dict, names: list[str]) -> set[str]:
    listed = {c.get("corp_name") if isinstance(c, dict) else c for c in body.get("companies") or []}
    listed.discard(None)
    return listed or {name for _, name in name_positions(body.get("answer") or "", names)}


def grade(case: dict, status: int, body: dict) -> list[str]:
    """틀린 이유 목록. 비어 있으면 맞음."""
    if status != 200:
        return [f"HTTP {status}: {str(body.get('detail') or '')[:150]}"]
    expect = case["expect"]
    errors = [check_value(value, case["companies"], body) for value in expect.get("values", [])]
    errors += [check_not_applicable(metric, body) for metric in expect.get("not_applicable", [])]
    include, exclude = expect.get("must_include", []), expect.get("must_exclude", [])
    if include or exclude:
        shown = listed_companies(body, include + exclude)
        errors += [f"빠진 회사: {name}" for name in include if name not in shown]
        errors += [f"나오면 안 되는 회사: {name}" for name in exclude if name in shown]
    return [error for error in errors if error]


def load_app():
    spec = importlib.util.spec_from_file_location("financial_app", Path("apps/api/financial_app.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.app


def run_cases(cases: list[dict]) -> list[dict]:
    """웹 API 경로로 호출해 채점."""
    from fastapi.testclient import TestClient
    client = TestClient(load_app(), raise_server_exceptions=False)
    results = []
    for case in cases:
        response = client.post("/api/v1/financial-ask", json={"question": case["question"], "mode": "auto"})
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        results.append({"case": case, "answer": body.get("answer") or str(body.get("detail") or ""),
                        "errors": grade(case, response.status_code, body)})
    return results


def report(results: list[dict], *, verbose: bool = False) -> None:
    total, passed = Counter(), Counter()
    for result in results:
        case, errors = result["case"], result["errors"]
        total[case["kind"]] += 1
        passed[case["kind"]] += not errors
        if errors or verbose:
            answer = result["answer"] if verbose else " ".join(result["answer"].split())[:200]
            print(f"{'틀림' if errors else '맞음'} [{case['id']}] {case['question']}")
            for error in errors:
                print(f"  - {error}")
            print(f"  답변: {answer}")
    print()
    for kind, count in total.items():
        print(f"{kind}: {passed[kind]}/{count} ({passed[kind] / count:.1%})")
    print(f"전체: {passed.total()}/{total.total()} ({passed.total() / total.total():.1%})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="금융회사·영업수익 회사 답변 평가")
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/financial_company_cases.json"))
    parser.add_argument("--kind", action="append", help="채점할 종류 (여러 번 지정 가능)")
    parser.add_argument("--verbose", action="store_true", help="맞은 문항과 답변 전체도 출력")
    args = parser.parse_args(argv)
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    kinds = list(dict.fromkeys(case["kind"] for case in cases))
    if args.kind and (unknown := set(args.kind) - set(kinds)):
        parser.error(f"없는 종류: {', '.join(sorted(unknown))} (가능: {', '.join(kinds)})")
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    if not os.getenv("DART_DATABASE_URL", "").strip():
        print("실패: DART_DATABASE_URL이 없습니다.", file=sys.stderr)
        return 1
    report(run_cases([case for case in cases if not args.kind or case["kind"] in args.kind]),
           verbose=args.verbose)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
