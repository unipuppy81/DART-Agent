"""잉여현금흐름: 영업활동현금흐름(DB) - 유형자산 취득(OpenDART 원본)."""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

METRIC = "free_cash_flow"
NAME = "잉여현금흐름"
FORMULA = "잉여현금흐름 = 영업활동현금흐름 - 유형자산 취득액"
_CAPEX = "ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"
_FCF = re.compile(r"잉여\s*현금(?:\s*흐름)?|free\s*cash\s*flow|(?<![A-Za-z])FCF(?![A-Za-z])", re.I)


def mentions_fcf(question: str) -> bool:
    return bool(_FCF.search(question))


def read_capex(data_dir: Path, corp_code: str, basis: str, year: int, source_sha256: str,
               column: str = "thstrm_amount") -> Decimal | None:
    """영업활동현금흐름과 같은 원본의 유형자산 취득액. 값이 하나로 정해질 때만 사용."""
    path = (Path(data_dir) / "raw" / "full_financials" / str(year) / "11011" / corp_code / basis /
            f"{source_sha256}.json")
    try:
        content = path.read_bytes()
    except OSError:
        return None
    if hashlib.sha256(content).hexdigest() != source_sha256:
        return None
    values = set()
    for row in json.loads(content).get("list") or []:
        if row.get("sj_div") == "CF" and row.get("account_id") == _CAPEX and row.get("currency") == "KRW":
            try:
                # 지출을 음수로 적는 회사가 있어 부호를 통일
                values.add(abs(Decimal(str(row.get(column, "")).replace(",", ""))))
            except InvalidOperation:
                continue
    return values.pop() if len(values) == 1 else None


def add_fcf(money: dict[str, dict[str, Any]], *, data_dir: Path, year: int) -> None:
    """회사별 지표에 잉여현금흐름을 추가. 계산할 수 없으면 생략."""
    for corp_code, entry in money.items():
        cash = entry["facts"].get("operating_cash_flow")
        if not cash:
            continue
        capex = read_capex(data_dir, corp_code, entry["basis"], year, cash["source_sha256"])
        if capex is None:
            continue
        fact = {**cash, "metric_code": METRIC, "value": str(Decimal(cash["value"]) - capex), "capex": str(capex)}
        if "values" in cash:
            fact["values"] = _past_values(cash["values"], data_dir, corp_code, entry["basis"], year,
                                          cash["source_sha256"])
        entry["facts"][METRIC] = fact


def _past_values(cash: dict[str, str], data_dir: Path, corp_code: str, basis: str, year: int,
                 digest: str) -> dict[str, str]:
    """연도별 영업활동현금흐름에서 같은 열의 취득액을 뺌."""
    values = {}
    for offset, column in enumerate(("thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")):
        capex = read_capex(data_dir, corp_code, basis, year, digest, column)
        if str(year - offset) in cash and capex is not None:
            values[str(year - offset)] = str(Decimal(cash[str(year - offset)]) - capex)
    return values
