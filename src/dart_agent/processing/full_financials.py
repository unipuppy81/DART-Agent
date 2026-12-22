"""전체 재무제표 정규화·품질 검사"""

from __future__ import annotations

import json
import re
from typing import Any

from dart_agent.core.hashing import sha256
from dart_agent.processing.amounts import normalize_amount


FULL_AMOUNT_FIELDS = (
    "thstrm_amount",
    "thstrm_add_amount",
    "frmtrm_amount",
    "frmtrm_q_amount",
    "frmtrm_add_amount",
    "bfefrmtrm_amount",
)
FULL_FINANCIAL_COLUMNS = (
    "corp_code", "corp_name", "stock_code", "bsns_year", "reprt_code",
    "rcept_no", "fs_div", "sj_div", "sj_nm", "account_id", "account_nm",
    "account_detail", "thstrm_nm", "frmtrm_nm", "frmtrm_q_nm", "bfefrmtrm_nm",
    "ord", "currency",
    *(f"{name}_raw" for name in FULL_AMOUNT_FIELDS),
    *FULL_AMOUNT_FIELDS,
    "source_sha256", "row_sha256", "quality_flags",
)
STATEMENT_TYPES = {"BS", "IS", "CIS", "CF", "SCE"}


def normalize_full_financials(
    raw_rows: list[dict[str, Any]],
    company: dict[str, str],
    year: int,
    report_code: str,
    financial_basis: str,
    source_sha256: str,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """전체 재무제표 STAGING·CURATED 분리"""

    if financial_basis not in ("CFS", "OFS"):
        raise ValueError("재무기준은 CFS 또는 OFS여야 합니다.")

    staging: list[dict[str, str]] = []
    curated: list[dict[str, str]] = []
    seen_rows: set[str] = set()
    seen_without_ord: set[str] = set()

    for source in raw_rows:
        if not isinstance(source, dict):
            raise ValueError("전체 재무제표 목록에 JSON 객체가 아닌 행이 있습니다.")

        canonical = json.dumps(source, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        row_hash = sha256(canonical.encode("utf-8"))
        without_ord = {key: value for key, value in source.items() if key != "ord"}
        dedup_hash = sha256(
            json.dumps(without_ord, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )

        flags: list[str] = []
        if row_hash in seen_rows:
            flags.append("duplicate_row")
        elif dedup_hash in seen_without_ord:
            flags.append("duplicate_except_ord")
        seen_rows.add(row_hash)
        seen_without_ord.add(dedup_hash)

        if str(source.get("corp_code", "")) != company["corp_code"]:
            flags.append("company_mismatch")
        if str(source.get("bsns_year", "")) != str(year):
            flags.append("year_mismatch")
        if str(source.get("reprt_code", "")) != report_code:
            flags.append("report_mismatch")
        if source.get("fs_div") not in (None, financial_basis):
            flags.append("financial_basis_mismatch")
        if str(source.get("sj_div", "")) not in STATEMENT_TYPES:
            flags.append("invalid_statement_type")
        if not re.fullmatch(r"[0-9]{14}", str(source.get("rcept_no", ""))):
            flags.append("invalid_receipt_number")
        if not str(source.get("account_nm") or "").strip():
            flags.append("missing_account_name")
        if not str(source.get("currency") or "").strip():
            flags.append("missing_currency")

        record = {
            "corp_code": company["corp_code"],
            "corp_name": company["corp_name"],
            "stock_code": company["stock_code"],
            "bsns_year": str(year),
            "reprt_code": report_code,
            "rcept_no": str(source.get("rcept_no") or "").strip(),
            "fs_div": financial_basis,
            "source_sha256": source_sha256,
            "row_sha256": row_hash,
        }
        for field in (
            "sj_div", "sj_nm", "account_id", "account_nm", "account_detail",
            "thstrm_nm", "frmtrm_nm", "frmtrm_q_nm", "bfefrmtrm_nm", "ord", "currency",
        ):
            value = source.get(field)
            record[field] = "" if value is None else str(value).strip()

        any_amount = False
        for field in FULL_AMOUNT_FIELDS:
            raw_value = source.get(field)
            record[f"{field}_raw"] = "" if raw_value is None else str(raw_value)
            normalized, valid = normalize_amount(raw_value)
            record[field] = normalized
            if not valid:
                flags.append(f"invalid_{field}")
            if normalized != "":
                any_amount = True

        # 선택적 누적·분기 금액 필드의 부재는 결측 오류로 보지 않음
        if not any_amount:
            flags.append("missing_all_amounts")

        record["quality_flags"] = ",".join(flags)
        staging.append(record)
        if not flags:
            curated.append(record.copy())

    return staging, curated
