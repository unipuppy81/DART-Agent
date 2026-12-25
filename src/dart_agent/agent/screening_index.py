"""전체 상장사 순위·조건 검색용 연도별 지표 색인."""
from __future__ import annotations

import csv
import os
import re
import sqlite3
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from dart_agent.agent.financial_query import DB_METRICS, QueryError
from dart_agent.agent.free_cash_flow import _CAPEX
from dart_agent.agent.yearly_comparison import _BALANCE, _amounts, _balanced, _row_hash, _source_rows

INDEX_NAME = "metrics.sqlite"
YEARS_BACK = 3
WORKERS = 6
# DB에 없어 같은 원본에서 읽는 항목
_RAW_IDS = {
    "eps": (("IS", "CIS"), "ifrs-full_BasicEarningsLossPerShare"),
    "eps_continuing": (("IS", "CIS"), "ifrs-full_BasicEarningsLossPerShareFromContinuingOperations"),
    "current_assets": (("BS",), "ifrs-full_CurrentAssets"),
    "current_liabilities": (("BS",), "ifrs-full_CurrentLiabilities"),
    "capex": (("CF",), _CAPEX),
}
_PARTS = re.compile(r"(?:유형자산|토지|건물|구축물|기계장치|차량운반구|비품|공구|시설장치|건설중인\s*자산).*(?:취득|증가)")
_NOT_PARTS = re.compile(r"처분|감소|무형|투자부동산|보조금|환급|사용권|미지급|선급|취득세")
# 비율: 분자, 분모. 분모가 0 이하이면 계산하지 않음
RATIOS = {
    "operating_margin": ("operating_profit", "revenue"),
    "net_margin": ("net_income", "revenue"),
    "debt_ratio": ("total_liabilities", "total_equity"),
    "current_ratio": ("current_assets", "current_liabilities"),
    "roe": ("net_income", "total_equity"),
    "roa": ("net_income", "total_assets"),
}
_SCHEMA = """
CREATE TABLE companies (
    corp_code TEXT, basis TEXT, corp_name TEXT, stock_code TEXT, market TEXT,
    rcept_no TEXT, source_sha256 TEXT, failed_cfs INTEGER, PRIMARY KEY (corp_code, basis));
CREATE TABLE metrics (
    corp_code TEXT, basis TEXT, metric TEXT, year INTEGER, value TEXT,
    PRIMARY KEY (corp_code, basis, metric, year));
CREATE TABLE info (year INTEGER, as_of TEXT);
"""


@dataclass
class Entry:
    """한 회사의 연도별 지표."""

    corp_code: str
    corp_name: str
    stock_code: str
    market: str
    basis: str
    rcept_no: str
    source_sha256: str
    values: dict[str, dict[int, Decimal]] = field(default_factory=dict)
    # 연결 자료가 있으나 검증을 통과하지 못한 회사의 별도 자료
    failed_cfs: bool = False

    @property
    def financial(self) -> bool:
        """매출액 항목을 쓰지 않는 은행·보험·증권사."""
        return "revenue" not in self.values

    def get(self, metric: str, year: int) -> Decimal | None:
        """저장된 값 또는 저장된 값으로 계산한 비율."""
        if metric in RATIOS:
            top, bottom = (self.get(code, year) for code in RATIOS[metric])
            if top is None or bottom is None or bottom <= 0:
                return None
            return (top / bottom * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if metric == "free_cash_flow":
            # 예금과 대출이 영업현금흐름에 섞여 뜻이 다름
            if self.financial:
                return None
            cash, capex = self.get("operating_cash_flow", year), self.get("capex", year)
            return None if cash is None or capex is None else cash - capex
        return self.values.get(metric, {}).get(year)


def _raw_values(rows: list[dict[str, Any]], metric: str) -> list[Decimal | None]:
    """연도별 값. 한 연도의 값이 여러 개면 사용하지 않음."""
    statements, account_id = _RAW_IDS[metric]
    found = [_amounts(r) for r in rows if r.get("sj_div") in statements and r.get("account_id") == account_id
             and (r.get("account_detail") or "-").strip() in ("", "-") and r.get("currency") == "KRW"]
    result: list[Decimal | None] = []
    for column in range(YEARS_BACK):
        values = {abs(v[column]) if metric == "capex" else v[column] for v in found if v[column] is not None}
        result.append(values.pop() if len(values) == 1 else None)
    return result


def _eps(rows: list[dict[str, Any]]) -> list[Decimal | None]:
    """기본주당순이익. 중단영업손익이 없는 해는 계속영업 값으로 보충."""
    stopped = [_amounts(r) for r in rows if r.get("sj_div") in ("IS", "CIS")
               and "DiscontinuedOperations" in str(r.get("account_id"))]
    return [part if whole is None and not any(row[i] for row in stopped) else whole
            for i, (whole, part) in enumerate(zip(_raw_values(rows, "eps"), _raw_values(rows, "eps_continuing")))]


def _capex(rows: list[dict[str, Any]]) -> list[Decimal | None]:
    """유형자산 취득액. 표준 행 밖의 취득이 더 크면 과소라 사용하지 않음."""
    values = _raw_values(rows, "capex")
    others = [_amounts(r) for r in rows if r.get("sj_div") == "CF" and r.get("account_id") != _CAPEX
              and _PARTS.search(str(r.get("account_nm"))) and not _NOT_PARTS.search(str(r.get("account_nm")))]
    return [None if v is not None and sum(abs(o[i] or 0) for o in others) > v else v for i, v in enumerate(values)]


def read_company(rows: list[dict[str, Any]], facts: Iterable[dict[str, Any]], year: int) -> dict[str, dict[int, str]]:
    """검증된 당기 금액과 같은 원본 행만 사용한 연도별 값."""
    hashed = {_row_hash(r): r for r in rows}
    columns: dict[str, list[Decimal | None]] = {}
    usable: list[bool] | None = None
    for fact in facts:
        row = hashed.get(str(fact["row_sha256"]).strip())
        values = _amounts(row) if row else [None] * YEARS_BACK
        if values[0] != Decimal(fact["amount"]):
            continue
        if fact["metric_code"] in _BALANCE:
            usable = usable or _balanced(rows)
            values = [v if i == 0 or usable[i] else None for i, v in enumerate(values)]
        columns[fact["metric_code"]] = values
    for metric in ("current_assets", "current_liabilities"):
        columns[metric] = _raw_values(rows, metric)
    columns["eps"], columns["capex"] = _eps(rows), _capex(rows)
    # 합계가 없는 해에 안내할 계속영업 값
    columns["eps_continuing"] = [part if whole is None else None
                                 for whole, part in zip(columns["eps"], _raw_values(rows, "eps_continuing"))]
    return {metric: {year - i: str(v) for i, v in enumerate(values) if v is not None}
            for metric, values in columns.items() if any(v is not None for v in values)}


def read_markets(path: Path) -> dict[str, str]:
    """기업별 상장시장."""
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        return {row["corp_code"]: row["market"] for row in csv.DictReader(handle)}


def _has_cfs(data_dir: Path, corp_code: str, year: int) -> bool:
    """수집된 연결 재무제표에 행이 있는지 확인."""
    path = Path(data_dir) / "curated" / "full_financials" / str(year) / "11011" / corp_code / "CFS.csv"
    if not path.is_file():
        return False
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return next(csv.DictReader(handle), None) is not None


def build_index(data_dir: Path, facts: list[dict[str, Any]], markets: dict[str, str], *,
                year: int, as_of: str) -> tuple[int, int]:
    """검증을 통과한 지표로 색인을 새로 만들고 교체. (회사·기준 수, 값 수) 반환."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for fact in facts:
        if fact["metric_code"] in DB_METRICS:
            groups.setdefault((str(fact["corp_code"]), str(fact["fs_div"])), []).append(fact)

    def load(key: tuple[str, str]) -> dict[str, dict[int, str]]:
        digest = str(groups[key][0]["source_sha256"]).strip()
        return read_company(_source_rows(data_dir, key[0], key[1], year, digest), groups[key], year)

    with ThreadPoolExecutor(WORKERS) as pool:
        loaded = dict(zip(groups, pool.map(load, groups)))
    folder = Path(data_dir) / "curated" / "screening"
    folder.mkdir(parents=True, exist_ok=True)
    target, temporary = folder / INDEX_NAME, folder / f"{INDEX_NAME}.tmp"
    temporary.unlink(missing_ok=True)
    db = sqlite3.connect(temporary)
    companies = count = 0
    try:
        db.executescript(_SCHEMA)
        for (corp_code, basis), values in loaded.items():
            if not values:
                continue
            first = groups[corp_code, basis][0]
            db.execute("INSERT INTO companies VALUES (?,?,?,?,?,?,?,?)", (
                corp_code, basis, first["corp_name"], first["stock_code"], markets.get(corp_code, ""),
                first["rcept_no"], str(first["source_sha256"]).strip(),
                basis == "OFS" and (corp_code, "CFS") not in groups and _has_cfs(data_dir, corp_code, year)))
            rows = [(corp_code, basis, metric, y, v) for metric, series in values.items() for y, v in series.items()]
            db.executemany("INSERT INTO metrics VALUES (?,?,?,?,?)", rows)
            companies, count = companies + 1, count + len(rows)
        db.execute("INSERT INTO info VALUES (?,?)", (year, as_of))
        db.commit()
    finally:
        db.close()
    os.replace(temporary, target)
    return companies, count


_CACHE: dict[Path, tuple[int, dict[tuple[str, str], Entry]]] = {}


def load_index(data_dir: Path) -> dict[tuple[str, str], Entry]:
    """색인 전체. 파일이 바뀌면 다시 읽음."""
    path = Path(data_dir) / "curated" / "screening" / INDEX_NAME
    if not path.is_file():
        raise QueryError("전체 상장사 지표 색인이 없습니다. scripts/processing/build_screening_index.py를 실행하세요.")
    stamp = path.stat().st_mtime_ns
    if path in _CACHE and _CACHE[path][0] == stamp:
        return _CACHE[path][1]
    db = sqlite3.connect(path)
    try:
        entries = {(r[0], r[1]): Entry(r[0], r[2], r[3], r[4], r[1], r[5], r[6], failed_cfs=bool(r[7]))
                   for r in db.execute("SELECT * FROM companies")}
        for corp_code, basis, metric, year, value in db.execute("SELECT * FROM metrics"):
            entries[corp_code, basis].values.setdefault(metric, {})[year] = Decimal(value)
    except (sqlite3.Error, IndexError) as exc:
        raise QueryError("전체 상장사 지표 색인을 읽지 못했습니다. scripts/processing/build_screening_index.py를 다시 실행하세요.") from exc
    finally:
        db.close()
    _CACHE[path] = (stamp, entries)
    return entries


def select_entries(index: dict[tuple[str, str], Entry], passed: dict[tuple[str, str], str],
                   basis: str = "") -> list[Entry]:
    """DB에서 지금도 통과 상태인 자료만, 연결 우선으로 회사마다 하나씩 선택.

    연결이 검증을 통과하지 못한 회사는 별도로 바꾸지 않음.
    """
    chosen: dict[str, Entry] = {}
    for code in ((basis,) if basis else ("CFS", "OFS")):
        for key, entry in index.items():
            if entry.failed_cfs and not basis:
                continue
            if key[1] == code and entry.corp_code not in chosen and passed.get(key) == entry.source_sha256:
                chosen[entry.corp_code] = entry
    return list(chosen.values())

