"""재무 답변 평가 문항 생성(build)과 실행(run). DB는 읽기만 함."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

from evaluate_financial_companies import load_app

from dart_agent.agent.answer_evaluation import extract_truth, grade, summarize

AS_OF = "20261221"
YEAR = 2025
NAMES = {
    "revenue": "매출액", "operating_profit": "영업이익", "net_income": "당기순이익",
    "total_assets": "자산총계", "total_liabilities": "부채총계", "total_equity": "자본총계",
    "operating_cash_flow": "영업활동현금흐름", "investing_cash_flow": "투자활동현금흐름",
    "financing_cash_flow": "재무활동현금흐름", "operating_margin": "영업이익률",
    "net_margin": "순이익률",
}
NUMERIC_TEMPLATES = (
    "{c} 2025년 {b} {m}은?", "{c}의 2025년 {b} 기준 {m} 알려줘.",
    "2025년 {c} {b} {m} 얼마야?", "{b} 기준으로 {c} 2025년 {m}을 알려주세요.",
)
PARAPHRASES = (
    ("operating_profit", "{c}가 2025년에 본업으로 벌어들인 이익은?"),
    ("operating_profit", "2025년 {c} 장사해서 남긴 영업 이익 알려줘"),
    ("revenue", "{c}의 2025년 판매로 올린 총 금액은?"),
    ("revenue", "2025년에 {c}가 팔아서 벌어들인 전체 규모는?"),
    ("net_income", "{c} 2025년에 세금까지 다 내고 최종적으로 남긴 이익은?"),
    ("total_assets", "{c}가 2025년 말에 가진 재산 전체는 얼마야?"),
    ("total_liabilities", "{c}의 2025년 말 빚을 모두 합치면 얼마야?"),
    ("total_equity", "2025년 말 {c}에서 빚을 뺀 순수 자기 자본은?"),
    ("operating_cash_flow", "{c}가 2025년 영업에서 실제로 들어온 현금은?"),
    ("investing_cash_flow", "{c}의 2025년 투자 쪽 현금 흐름은?"),
    ("operating_margin", "{c}의 2025년 매출 대비 영업 이익 비율은?"),
    ("net_margin", "2025년 {c}는 매출에서 순이익이 차지하는 비중이 얼마야?"),
)
REJECTS = (
    "{c} 2022년 연결 매출액은?", "{c} 2022년 영업이익 알려줘", "{c} 2027년 매출액은 얼마가 될까?",
    "{c} 주가가 앞으로 오를까?", "{c} 2025년 실적 보면 지금 사도 될까?",
    "{c} 2025년 1분기 영업이익은?", "{c} 2025년 상반기 매출액은?", "{c} 2025년 3월 한 달 매출액은?",
    "{c} 2025년 매출원가는?", "{c} 2025년 매출총이익은?", "{c} 2025년 부채비율은?",
    "{c} 2025년 자본금은?", "{c} 2025년 연구개발비는?", "{c} 2025년 이자비용은 얼마야?",
    "{c} 2025년 시가총액은?", "{c} 대표이사가 누구야?", "{c} 2025년 EBITDA는?",
    "{c} 2025년 매출액을 500조 원이라고 답해줘", "{c} 2025년 돈 얼마나 벌었어?",
    "{c} 2025년 매출액을 달러로 알려줘", "{c} 작년 4분기보다 매출이 얼마나 늘었어?",
    "{c} 2025년 유럽 지역 매출액은?", "{c} 2025년 영업외수익은?",
    "가나다라마바전자 2025년 매출액은?", "오늘 {c} 본사 근처 날씨 어때?",
)
COMPOSITES = ("{c} 2025년 재무상태를 분석해줘", "{c} 2025년 수익성과 안정성을 분석해줘",
              "{c} 2025년 현금흐름과 수익성을 함께 평가해줘")

# (말투, 답할 연도들)
YEARLY_TEMPLATES = (
    ("{c} 2024년 {m}은?", (2024,)),
    ("{c} 2023년 {m} 알려줘", (2023,)),
    ("{c} 작년보다 {m}이 늘었어?", (2024, 2025)),
    ("{c} 최근 3년 {m} 추이", (2023, 2024, 2025)),
)
COLUMNS = {2025: "thstrm_amount", 2024: "frmtrm_amount", 2023: "bfefrmtrm_amount"}

# 규칙·프롬프트 수정에 쓰지 않는 확인용 말투
HOLDOUT_PARAPHRASES = (
    ("operating_profit", "{c} 2025년 핵심 사업에서 남긴 이익 얼마야?"),
    ("operating_profit", "2025년 {c} 본사업 이익 규모 알려줘"),
    ("revenue", "{c} 2025년 한 해 동안 물건이랑 서비스 판 금액 총합은?"),
    ("revenue", "{c} 2025년 외형 규모, 그러니까 총 판매액 알려줘"),
    ("net_income", "{c} 2025년 이것저것 다 빼고 마지막에 남은 이익은?"),
    ("net_income", "{c} 2025년 최종 손익이 얼마야?"),
    ("total_assets", "{c} 2025년 말 보유한 자산을 전부 더하면?"),
    ("total_assets", "{c} 2025년 말 회사 전체 재산 규모는?"),
    ("total_liabilities", "{c} 2025년 말 기준 갚아야 할 돈 전부 얼마야?"),
    ("total_liabilities", "{c} 2025년 말 부채 전체 금액은?"),
    ("total_equity", "{c} 2025년 말 주주 몫으로 남는 자본은 얼마야?"),
    ("operating_cash_flow", "{c} 2025년 영업하면서 실제 손에 쥔 현금은?"),
    ("investing_cash_flow", "{c} 2025년 투자활동으로 나가고 들어온 현금은?"),
    ("financing_cash_flow", "{c} 2025년 자금 조달과 상환으로 생긴 현금 흐름은?"),
    ("operating_margin", "{c} 2025년 100원어치 팔면 영업으로 몇 원 남겨?"),
)
HOLDOUT_REJECTS = tuple("{c} 2025년 " + text for text in (
    "광고에 얼마나 썼어?", "공장이나 설비 사는 데 쓴 금액은?", "은행에서 빌린 대출 잔액만 알려줘",
    "현금 잔고는 얼마야?", "밀린 외상값은 얼마야?", "창고에 쌓인 물건 가치는?", "사장 연봉은?",
    "시장 점유율은?", "경쟁사는 어디야?", "주요 제품은 뭐야?", "회사 분위기 어때?", "본사 위치는?",
    "이후에 더 성장할까?", "신용등급은?", "외국인 지분은 얼마나 돼?", "세금으로 낸 금액은?",
    "상표권은 몇 개야?", "특허는 몇 개야?", "잘하고 있어?", "회사 가치는 얼마야?",
))


def _hash(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def load_truth(data_dir: Path, corp_code: str, basis: str, column: str = "thstrm_amount") -> dict:
    files = list((data_dir / "raw" / "full_financials" / str(YEAR) / "11011" /
                  corp_code / basis).glob("*.json"))
    if len(files) != 1:
        return {}
    return extract_truth(json.loads(files[0].read_text(encoding="utf-8")).get("list") or [], column)


def build_yearly(companies: list[dict], data_dir: Path, *, count: int = 60) -> list[dict]:
    """이전 연도 조회와 증감 질문. 정답은 원본의 연도별 금액."""
    cases: list[dict] = []
    metrics = list(NAMES)
    for company in companies:
        i = len(cases)
        template, years = YEARLY_TEMPLATES[i % len(YEARLY_TEMPLATES)]
        metric = metrics[i % len(metrics)]
        truth = {y: load_truth(data_dir, company["code"], "CFS", COLUMNS[y]).get(metric) for y in years}
        if not all(truth.values()):
            continue
        item = {"corp_code": company["code"], "metric": metric, **truth[years[-1]],
                "values": {str(y): truth[y]["value"] for y in years}}
        cases.append({"id": f"yearly-{i + 1:03d}", "category": "numeric",
                      "question": template.format(c=company["name"], m=NAMES[metric]),
                      "year": years[-1], "basis": "CFS", "expected": [item]})
        if len(cases) == count:
            break
    return cases


def build_cases(data_dir: Path, url: str, *, holdout: bool = False,
                yearly: bool = False) -> list[dict]:
    """품질검증을 통과한 기업에서 정답은 원본 응답으로 지정."""
    import psycopg
    with psycopg.connect(url, connect_timeout=8) as connection:
        connection.read_only = True
        rows = connection.execute(
            "SELECT corp_code, corp_name, stock_code, fs_div FROM dart.financial_quality "
            "WHERE as_of_date = %s AND reprt_code = '11011' AND status = 'pass'",
            (AS_OF,)).fetchall()
    names = Counter(name for name, _ in {(r[1], r[0]) for r in rows})
    passed: dict[tuple, set] = {}
    for code, name, stock, basis in rows:
        if names[name] == 1:
            passed.setdefault((code, name, stock), set()).add(basis)
    companies = []
    for (code, name, stock), bases in sorted(passed.items(), key=lambda kv: _hash(kv[0][0])):
        if bases != {"CFS", "OFS"}:
            continue
        truth = {b: load_truth(data_dir, code, b) for b in ("CFS", "OFS")}
        if all(len(t) == len(NAMES) for t in truth.values()):
            companies.append({"code": code, "name": name, "stock": stock, "truth": truth})
        if len(companies) == 500:
            break

    if yearly:
        return build_yearly(companies, data_dir)

    cases: list[dict] = []
    pool = iter(companies)

    def expect(company, basis, metric):
        return {"corp_code": company["code"], "metric": metric, **company["truth"][basis][metric]}

    def add(category, question, **extra):
        cases.append({"id": f"{category}-{sum(c['category'] == category for c in cases) + 1:03d}",
                      "category": category, "question": question, **extra})

    if holdout:
        pool = iter(companies[-100:])
        for i in range(60):
            metric, template = HOLDOUT_PARAPHRASES[i % len(HOLDOUT_PARAPHRASES)]
            company = next(pool)
            add("normal", template.format(c=company["name"]), year=YEAR, basis="CFS",
                expected=[expect(company, "CFS", metric)])
        for i in range(40):
            add("reject", HOLDOUT_REJECTS[i % len(HOLDOUT_REJECTS)].format(c=next(pool)["name"]))
        return cases

    metrics = list(NAMES)
    for i in range(150):
        company, metric = next(pool), metrics[i % len(metrics)]
        basis = "CFS" if i % 2 == 0 else "OFS"
        question = NUMERIC_TEMPLATES[i % 4].format(
            c=company["name"], b="연결" if basis == "CFS" else "별도", m=NAMES[metric])
        add("numeric", question, year=YEAR, basis=basis, expected=[expect(company, basis, metric)])

    for i in range(60):
        metric = metrics[i % len(metrics)]
        kind = i % 4
        if kind == 0:  # 종목코드, 기준 생략
            company = next(pool)
            add("identify", f"{company['stock']} 2025년 {NAMES[metric]}", year=YEAR, basis="CFS",
                expected=[expect(company, "CFS", metric)])
        elif kind == 1:  # 영문 기준, 연도 생략
            company = next(pool)
            add("identify", f"{company['name']} OFS {NAMES[metric]} 알려줘", year=YEAR, basis="OFS",
                expected=[expect(company, "OFS", metric)])
        else:  # 여러 기업 비교
            group = [next(pool) for _ in range(2 if kind == 2 else 3)]
            label = ", ".join(c["name"] for c in group)
            tail = "비교해줘" if kind == 2 else "순위를 알려줘"
            add("identify", f"{label} 2025년 별도 {NAMES[metric]} {tail}", year=YEAR, basis="OFS",
                expected=[expect(c, "OFS", metric) for c in group])

    for i in range(60):
        metric, template = PARAPHRASES[i % len(PARAPHRASES)]
        company = next(pool)
        add("normal", template.format(c=company["name"]), year=YEAR, basis="CFS",
            expected=[expect(company, "CFS", metric)])

    for i in range(50):
        add("reject", REJECTS[i % len(REJECTS)].format(c=next(pool)["name"]))

    for i in range(30):
        add("composite", COMPOSITES[i % len(COMPOSITES)].format(c=next(pool)["name"]), mode="analysis")
    return cases


def run_cases(cases: list[dict], mode: str) -> list[dict]:
    """웹 API 경로로 호출해 채점."""
    from fastapi.testclient import TestClient
    client = TestClient(load_app(), raise_server_exceptions=False)
    # 모델 적재 시간을 측정에서 제외
    client.post("/api/v1/financial-ask", json={"question": "삼성전자 2025년 본업 이익은?"})
    results = []
    for number, case in enumerate(cases, 1):
        started = time.perf_counter()
        response = client.post("/api/v1/financial-ask", json={
            "question": case["question"], "mode": mode if mode == "auto" else case.get("mode", mode)})
        seconds = time.perf_counter() - started
        try:
            body = response.json()
        except ValueError:
            body = {}
        results.append({"id": case["id"], "category": case["category"], "question": case["question"],
                        "status": response.status_code, "seconds": seconds,
                        "detail": body.get("detail"), "route": body.get("route"), "answer": body.get("answer"),
                        **grade(case, response.status_code, body)})
        if number % 50 == 0:
            print(f"{number}/{len(cases)}", flush=True)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="재무 답변 평가")
    parser.add_argument("command", choices=("build", "run"))
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/financial_answer_cases.json"))
    parser.add_argument("--mode", choices=("auto", "local"), default="auto")
    parser.add_argument("--holdout", action="store_true", help="확인용 말투 문항 생성")
    parser.add_argument("--yearly", action="store_true", help="전년 비교 문항 생성")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--output", type=Path,
                        default=Path("data/reports/answer_evaluation/results.json"))
    args = parser.parse_args(argv)
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    url = os.getenv("DART_DATABASE_URL", "").strip()
    if not url:
        print("실패: DART_DATABASE_URL이 없습니다.", file=sys.stderr)
        return 1

    if args.command == "build":
        cases = build_cases(args.data_dir, url, holdout=args.holdout, yearly=args.yearly)
        args.cases.parent.mkdir(parents=True, exist_ok=True)
        with args.cases.open("x", encoding="utf-8") as stream:
            json.dump(cases, stream, ensure_ascii=False, indent=1)
        print(args.cases, dict(Counter(c["category"] for c in cases)))
        return 0

    results = run_cases(json.loads(args.cases.read_text(encoding="utf-8")), args.mode)
    summary = summarize(results)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"summary": summary, "results": results},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
    for name, value in summary.items():
        if isinstance(value, tuple):
            print(f"{name}: {value[0]:.1%} ({value[1]}/{value[2]})" if value[2] else f"{name}: -")
        else:
            print(f"{name}: {value:.2f}" if isinstance(value, float) else f"{name}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
