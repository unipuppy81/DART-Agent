"""재무계정 검증·표준화"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any

from dart_agent.financial.account_mapping import (
    MAPPING_VERSION, METRIC_RULES, OPERATING_EXPENSE_NAMES, OPERATING_REVENUE_NAMES,
    is_financial_statement, is_total_row, match_metric, normalize_account_name,
)


STANDARD_COLUMNS = (
    "corp_code", "corp_name", "stock_code", "bsns_year", "reprt_code", "rcept_no",
    "fs_div", "metric_code", "metric_name", "amount", "currency", "period_basis",
    "sj_div", "account_id", "account_nm", "account_detail", "source_sha256",
    "row_sha256", "mapping_version", "mapping_method",
)

ANNUAL_REPORT = "11011"
SUPPORTED_REPORTS = (ANNUAL_REPORT, "11014")


def statement_periods(report_code: str, sj_div: str) -> tuple[tuple[str, str], ...]:
    """보고서·재무제표 종류별 (기간 기준, 당기 금액 열)"""

    if report_code == ANNUAL_REPORT:
        return (("annual", "thstrm_amount"),)
    if sj_div == "BS":
        return (("period_end", "thstrm_amount"),)
    if sj_div == "CF":
        # 분기 현금흐름표는 누적 금액만 제공
        return (("cumulative", "thstrm_amount"),)
    return (("quarter", "thstrm_amount"), ("cumulative", "thstrm_add_amount"))


def _amount(row: dict[str, str], column: str) -> Decimal | None:
    """당기 금액 숫자 변환"""

    value = row.get(column, "").strip()
    if not value:
        return None
    try:
        amount = Decimal(value.replace(",", ""))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


# 영업수익 - 영업비용과 영업이익의 허용 차이 (원 단위 반올림)
_ROUNDING_WON = 1000


def _operating_revenue(rows: list[dict[str, str]], report_code: str) -> list[dict[str, str]]:
    """영업비용을 뺀 값이 영업이익과 맞는 영업수익 행"""

    operating = next(rule for rule in METRIC_RULES if rule.code == "operating_profit")
    income = [row for row in rows if is_total_row(row, ("IS", "CIS"))]
    named = [(normalize_account_name(row.get("account_nm") or ""), row) for row in income]
    revenue = [row for name, row in named if name in OPERATING_REVENUE_NAMES]
    expense = [row for name, row in named if name in OPERATING_EXPENSE_NAMES]
    profit = [row for row in income if match_metric(row, operating)]
    if not (revenue and expense and profit):
        return []
    for _, column in statement_periods(report_code, "IS"):
        sides = [{_amount(row, column) for row in group} for group in (revenue, expense, profit)]
        if report_code != ANNUAL_REPORT and all(side == {None} for side in sides):
            continue
        if any(len(side) != 1 or None in side for side in sides):
            return []
        sales, cost, result = (side.pop() for side in sides)
        # 비용을 음수로 적는 회사가 있어 부호를 통일
        if abs(sales - abs(cost) - result) > _ROUNDING_WON:
            return []
    return revenue


def standardize_annual_financials(
    rows: list[dict[str, str]],
    *,
    company: dict[str, str],
    year: int,
    report_code: str,
    financial_basis: str,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """사업·3분기보고서의 핵심지표 추출"""

    if report_code not in SUPPORTED_REPORTS:
        raise ValueError("현재 표준화는 사업보고서(11011)·3분기보고서(11014)만 지원")
    if financial_basis not in ("CFS", "OFS"):
        raise ValueError("재무기준은 CFS 또는 OFS만 지원")

    output: list[dict[str, str]] = []
    missing: list[str] = []
    not_applicable: list[str] = []
    ambiguous: dict[str, str] = {}
    rejected = Counter()
    repeated: dict[str, int] = {}
    fallback_metrics: list[str] = []
    missing_periods: list[str] = []

    valid: list[dict[str, str]] = []
    for row in rows:
        if (row.get("corp_code") != company["corp_code"]
                or row.get("bsns_year") != str(year)
                or row.get("reprt_code") != report_code
                or row.get("fs_div") != financial_basis):
            rejected["scope_mismatch"] += 1
            continue
        if row.get("quality_flags", "").strip():
            rejected["quality_flags"] += 1
            continue
        if row.get("currency", "").strip() != "KRW":
            rejected["currency_mismatch"] += 1
            continue
        if not row.get("rcept_no", "").strip() or not row.get("source_sha256", "").strip():
            rejected["missing_lineage"] += 1
            continue
        valid.append(row)

    for rule in METRIC_RULES:
        candidates = [(row, method) for row in valid
                      if (method := match_metric(row, rule)) is not None]
        if not candidates and rule.code == "revenue":
            candidates = [(row, "operating_revenue") for row in _operating_revenue(valid, report_code)]
            if not candidates and is_financial_statement(valid):
                not_applicable.append(rule.code)
                continue
        if not candidates:
            missing.append(rule.code)
            continue
        if len(candidates) > 1:
            repeated[rule.code] = len(candidates)

        values: list[tuple[str, Decimal]] = []
        absent: list[str] = []
        problem = ""
        for period_basis, column in statement_periods(report_code, rule.statement_types[0]):
            if report_code != ANNUAL_REPORT and not any(
                    row.get(column, "").strip() for row, _ in candidates):
                absent.append(f"{rule.code}:{period_basis}")
                continue
            amounts = [_amount(row, column) for row, _ in candidates]
            if any(amount is None for amount in amounts):
                problem = "invalid_amount"
                break
            if len(set(amounts)) != 1:
                problem = "conflicting_amounts"
                break
            values.append((period_basis, amounts[0]))
        if problem:
            ambiguous[rule.code] = problem
            continue
        if not values:
            missing.append(rule.code)
            continue
        if len({row.get("rcept_no") for row, _ in candidates}) != 1:
            ambiguous[rule.code] = "conflicting_receipts"
            continue

        # 검증된 계정ID를 우선하고 IS·CIS 표기를 보조 기준으로 사용
        chosen, method = sorted(candidates, key=lambda pair: (
            0 if pair[1] == "account_id" else 1,
            rule.account_ids.index(pair[0]["account_id"]) if pair[1] == "account_id" else len(rule.account_ids),
            0 if pair[0]["sj_div"] == "IS" else 1,
            pair[0].get("row_sha256", ""),
        ))[0]
        if method == "account_name_fallback":
            fallback_metrics.append(rule.code)
        missing_periods.extend(absent)
        output.extend({
            "corp_code": company["corp_code"],
            "corp_name": company["corp_name"],
            "stock_code": company["stock_code"],
            "bsns_year": str(year),
            "reprt_code": report_code,
            "rcept_no": chosen["rcept_no"],
            "fs_div": financial_basis,
            "metric_code": rule.code,
            "metric_name": rule.name,
            "amount": format(amount, "f"),
            "currency": chosen["currency"],
            "period_basis": period_basis,
            "sj_div": chosen["sj_div"],
            "account_id": chosen.get("account_id", ""),
            "account_nm": chosen["account_nm"],
            "account_detail": chosen.get("account_detail", ""),
            "source_sha256": chosen["source_sha256"],
            "row_sha256": chosen.get("row_sha256", ""),
            "mapping_version": MAPPING_VERSION,
            "mapping_method": method,
        } for period_basis, amount in values)

    manifest = {
        "corp_code": company["corp_code"],
        "corp_name": company["corp_name"],
        "stock_code": company["stock_code"],
        "bsns_year": year,
        "reprt_code": report_code,
        "fs_div": financial_basis,
        "mapping_version": MAPPING_VERSION,
        "source_row_count": len(rows),
        "standardized_count": len(output),
        "missing_metrics": missing,
        "not_applicable_metrics": not_applicable,
        "ambiguous_metrics": ambiguous,
        "rejected_rows": dict(sorted(rejected.items())),
        "repeated_metric_rows": repeated,
        "name_fallback_metrics": fallback_metrics,
    }
    if report_code != ANNUAL_REPORT:
        manifest["missing_periods"] = missing_periods
    return output, manifest
