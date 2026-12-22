"""연간 재무계정 검증·표준화"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any

from dart_agent.financial.account_mapping import METRIC_RULES, MAPPING_VERSION, match_metric


STANDARD_COLUMNS = (
    "corp_code", "corp_name", "stock_code", "bsns_year", "reprt_code", "rcept_no",
    "fs_div", "metric_code", "metric_name", "amount", "currency", "period_basis",
    "sj_div", "account_id", "account_nm", "account_detail", "source_sha256",
    "row_sha256", "mapping_version", "mapping_method",
)


def _amount(row: dict[str, str]) -> Decimal | None:
    """당기 금액 숫자 변환"""

    value = row.get("thstrm_amount", "").strip()
    if not value:
        return None
    try:
        amount = Decimal(value.replace(",", ""))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def standardize_annual_financials(
    rows: list[dict[str, str]],
    *,
    company: dict[str, str],
    year: int,
    report_code: str,
    financial_basis: str,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """사업보고서의 연간 핵심지표 추출"""

    if report_code != "11011":
        raise ValueError("현재 표준화는 사업보고서(11011)만 지원")
    if financial_basis not in ("CFS", "OFS"):
        raise ValueError("재무기준은 CFS 또는 OFS만 지원")

    output: list[dict[str, str]] = []
    missing: list[str] = []
    ambiguous: dict[str, str] = {}
    rejected = Counter()
    repeated: dict[str, int] = {}
    fallback_metrics: list[str] = []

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
        if not candidates:
            missing.append(rule.code)
            continue
        if len(candidates) > 1:
            repeated[rule.code] = len(candidates)

        amounts = [_amount(row) for row, _ in candidates]
        if any(amount is None for amount in amounts):
            ambiguous[rule.code] = "invalid_amount"
            continue
        if len(set(amounts)) != 1:
            ambiguous[rule.code] = "conflicting_amounts"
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
        output.append({
            "corp_code": company["corp_code"],
            "corp_name": company["corp_name"],
            "stock_code": company["stock_code"],
            "bsns_year": str(year),
            "reprt_code": report_code,
            "rcept_no": chosen["rcept_no"],
            "fs_div": financial_basis,
            "metric_code": rule.code,
            "metric_name": rule.name,
            "amount": format(amounts[0], "f"),
            "currency": chosen["currency"],
            "period_basis": "annual",
            "sj_div": chosen["sj_div"],
            "account_id": chosen.get("account_id", ""),
            "account_nm": chosen["account_nm"],
            "account_detail": chosen.get("account_detail", ""),
            "source_sha256": chosen["source_sha256"],
            "row_sha256": chosen.get("row_sha256", ""),
            "mapping_version": MAPPING_VERSION,
            "mapping_method": method,
        })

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
        "ambiguous_metrics": ambiguous,
        "rejected_rows": dict(sorted(rejected.items())),
        "repeated_metric_rows": repeated,
        "name_fallback_metrics": fallback_metrics,
    }
    return output, manifest
