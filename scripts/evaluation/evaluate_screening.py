"""전체 상장사 순위·조건 검색 평가. 정답은 색인을 쓰지 않고 DB와 정제 CSV로 따로 계산."""
from __future__ import annotations

import argparse
import csv
import json
import re
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from dart_agent.agent.financial_query import QueryError
from dart_agent.agent.postgres_financial import PostgresFinancialRepository
from dart_agent.agent.question_router import reject_advice
from dart_agent.agent.screening import answer_screen, plan_screen

RAW = {"ifrs-full_BasicEarningsLossPerShare": "eps", "ifrs-full_CurrentAssets": "ca",
       "ifrs-full_CurrentLiabilities": "cl",
       "ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": "capex"}
COLUMNS = ("thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")
RATIO = {"operating_margin": ("operating_profit", "revenue"), "net_margin": ("net_income", "revenue"),
         "debt_ratio": ("total_liabilities", "total_equity"), "current_ratio": ("ca", "cl"),
         "roe": ("net_income", "total_equity"), "roa": ("net_income", "total_assets")}
PARTS = re.compile(r"(?:유형자산|토지|건물|구축물|기계장치|차량운반구|비품|공구|시설장치|건설중인\s*자산).*(?:취득|증가)")
NOT_PARTS = re.compile(r"처분|감소|무형|투자부동산|보조금|환급|사용권|미지급|선급|취득세")
OPS = {">": lambda a, b: a > b, ">=": lambda a, b: a >= b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b}


def load_truth(connection: Any, data_dir: Path, as_of: str) -> dict[tuple[str, str], dict[str, Any]]:
    """회사·재무기준별 연도 값. 2025년 금액은 DB, 이전 연도는 정제 CSV의 같은 행."""
    codes: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for code, basis, metric, amount, digest in connection.execute(
            "SELECT corp_code, fs_div, metric_code, amount, row_sha256 FROM dart.financial_queryable_metrics "
            "WHERE as_of_date = %s AND bsns_year = 2025 AND reprt_code = '11011' AND quality_status = 'pass'",
            (datetime.strptime(as_of, "%Y%m%d").date(),)):
        codes[code, basis][digest.strip()] = metric
        result.setdefault((code, basis), {})[metric, 2025] = Decimal(amount)

    def read(key: tuple[str, str]) -> None:
        path = data_dir / "curated" / "full_financials" / "2025" / "11011" / key[0] / f"{key[1]}.csv"
        values = result[key]
        with path.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
            for row in rows:
                metric = codes[key].get(row["row_sha256"]) or (
                    RAW.get(row["account_id"]) if (row["account_detail"] or "-") == "-" else None)
                if not metric:
                    continue
                for offset, column in enumerate(COLUMNS):
                    if row[column]:
                        number = Decimal(row[column])
                        values.setdefault((metric, 2025 - offset), abs(number) if metric == "capex" else number)
        fill_gaps(rows, values)

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(read, result))
    short = json.loads(Path("configs/fiscal_periods.json").read_text(encoding="utf-8"))["short_years"]
    for (code, basis), values in result.items():
        values["short"] = {int(y) for y in short.get(code, {}).get("years", {})}
        cfs = data_dir / "curated" / "full_financials" / "2025" / "11011" / code / "CFS.csv"
        values["failed_cfs"] = basis == "OFS" and (code, "CFS") not in result and cfs.is_file() \
            and len(cfs.read_text(encoding="utf-8-sig").splitlines()) > 1
    # 자산 = 부채 + 자본이 맞지 않는 이전 연도는 사용하지 않음
    for values in result.values():
        for year in (2024, 2023):
            parts = [values.get((m, year)) for m in ("total_assets", "total_liabilities", "total_equity")]
            if None in parts or abs(parts[0] - parts[1] - parts[2]) > 1:
                for metric in ("total_assets", "total_liabilities", "total_equity"):
                    values.pop((metric, year), None)
    return result


def fill_gaps(rows: list[dict[str, str]], values: dict[Any, Any]) -> None:
    """계속영업 EPS 보충과 과소한 유형자산 취득액 제외."""
    for offset, column in enumerate(COLUMNS):
        year = 2025 - offset
        income = [r for r in rows if r["sj_div"] in ("IS", "CIS") and Decimal(r[column] or 0)]
        going = {Decimal(r[column]) for r in income if (r["account_detail"] or "-") == "-"
                 and r["account_id"] == "ifrs-full_BasicEarningsLossPerShareFromContinuingOperations"}
        if ("eps", year) not in values and len(going) == 1 \
                and not any("DiscontinuedOperations" in r["account_id"] for r in income):
            values["eps", year] = going.pop()
        other = sum(abs(Decimal(r[column] or 0)) for r in rows if r["sj_div"] == "CF"
                    and RAW.get(r["account_id"]) != "capex" and PARTS.search(r["account_nm"])
                    and not NOT_PARTS.search(r["account_nm"]))
        if ("capex", year) in values and other > values["capex", year]:
            del values["capex", year]


def financial(entry: dict[str, Any]) -> bool:
    """매출액 항목이 없는 금융회사."""
    return ("revenue", 2025) not in entry


def value(entry: dict[str, Any], metric: str, year: int) -> Decimal | None:
    if metric in RATIO:
        top, bottom = (entry.get((m, year)) for m in RATIO[metric])
        return None if top is None or bottom is None or bottom <= 0 else round(top / bottom * 100, 2)
    if metric == "free_cash_flow":
        if financial(entry):
            return None
        cash, capex = entry.get(("operating_cash_flow", year)), entry.get(("capex", year))
        return None if cash is None or capex is None else cash - capex
    return entry.get((metric, year))


def growth(entry: dict[str, Any], metric: str, year: int) -> Decimal | None:
    before, after = value(entry, metric, year - 1), value(entry, metric, year)
    if before is None or after is None or {year - 1, year} & entry["short"]:
        return None
    if metric in RATIO:
        return after - before
    return None if before <= 0 or after < 0 else (after - before) / before * 100


def passes(entry: dict[str, Any], condition: list[Any], year: int) -> bool:
    metric, kind, op, number = condition
    compare = OPS[op]
    if kind == "value":
        found = value(entry, metric, year)
        return found is not None and compare(found, Decimal(str(number)))
    if kind == "growth" and number:
        rate = growth(entry, metric, year)
        before, after = value(entry, metric, year - 1), value(entry, metric, year)
        if rate is None and before and after and before > 0 > after and not {year - 1, year} & entry["short"]:
            rate = (after / before - 1) * 100
        return rate is not None and compare(rate, Decimal(str(number)))
    span = 2 if kind in ("growth", "turn") else number
    series = [value(entry, metric, y) for y in range(year - span + 1, year + 1)]
    if None in series or set(range(year - span + 1, year + 1)) & entry["short"]:
        return False
    if kind == "turn":
        return series[0] < 0 < series[1] if op == ">" else series[1] < 0 < series[0]
    if kind == "streak_sign":
        return all(compare(v, 0) for v in series)
    return all(compare(b, a) for a, b in zip(series, series[1:]))


def expected(case: dict[str, Any], truth: dict[tuple[str, str], dict[str, Any]],
             markets: dict[str, str]) -> tuple[list[str], int]:
    """정답 회사 순서와 조건에 맞는 회사 수."""
    chosen: dict[str, dict[str, Any]] = {}
    for basis in ((case["basis"],) if case["basis"] else ("CFS", "OFS")):
        for (code, own), entry in truth.items():
            if own == basis and (case["basis"] or not entry["failed_cfs"]):
                chosen.setdefault(code, entry)
    year, sort = case["year"], case["sort"]
    by_growth, ratio = case["by_growth"], case["by_growth"] or sort in RATIO
    own_revenue = any(c[0] == "revenue" and c[1] == "value" for c in case["conditions"])
    ranked = []
    for code, entry in chosen.items():
        if case["market"] and markets[code] != case["market"]:
            continue
        if not all(passes(entry, c, year) for c in case["conditions"]):
            continue
        if ratio and case.get("explicit_sort", True) and not own_revenue:
            span = (year - 1, year) if by_growth else (year,)
            size, floor = ("total_assets", 10**11) if financial(entry) else ("revenue", 10**10)
            if any((value(entry, size, y) or 0) < floor for y in span):
                continue
        key = growth(entry, sort, year) if by_growth else value(entry, sort, year)
        if key is not None:
            ranked.append((0, -key if case["descending"] else key, code))
        elif financial(entry) and not case.get("explicit_sort", True):
            ranked.append((1, -(value(entry, "total_assets", year) or 0), code))
    ranked.sort()
    return [code for _, _, code in ranked[:case["limit"]]], len(ranked)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="순위·조건 검색 평가")
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/screening_cases.json"))
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--as-of", default="20261221")
    args = parser.parse_args(argv)
    import psycopg
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    with (args.data_dir / "curated" / "listings" / args.as_of / "company_master.csv").open(encoding="utf-8-sig") as handle:
        markets = {row["corp_code"]: row["market"] for row in csv.DictReader(handle)}
    with psycopg.connect(os.environ["DART_DATABASE_URL"], connect_timeout=8) as connection:
        connection.read_only = True
        repository = PostgresFinancialRepository(connection)
        roster = repository.list_companies(datetime.strptime(args.as_of, "%Y%m%d").date())
        truth = load_truth(connection, args.data_dir, args.as_of)
        for split, cases in json.loads(args.cases.read_text(encoding="utf-8")).items():
            hits = 0
            for case in cases:
                try:
                    plan = plan_screen(case["question"], roster)
                    if plan is None or plan.theme:
                        raise QueryError("순위·조건 질문으로 읽지 않음")
                    reject_advice(case["question"])
                    result = answer_screen(repository, case["question"], plan.screen, roster, as_of=args.as_of,
                                           data_dir=args.data_dir)
                    got = [c["corp_code"] for c in result["companies"]], result["matched"]
                except QueryError as exc:
                    got = str(exc).split("\n")[0]
                want = "거부" if case.get("refuse") else expected(case, truth, markets)
                good = isinstance(got, str) if case.get("refuse") else got == want
                hits += good
                if not good:
                    shown = got if isinstance(got, str) else result["answer"].split("\n\n")[0]
                    count = want if isinstance(want, str) else f"{want[1]}곳"
                    print(f"틀림 [{split}] {case['question']} | 정답 {count} | 답 {shown}")
            print(f"{split}: {hits}/{len(cases)} ({hits / len(cases):.1%})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
