"""주요 재무계정 정제"""

from __future__ import annotations

import json
from typing import Any

from dart_agent.core.hashing import sha256
from dart_agent.processing.amounts import normalize_amount


AMOUNT_FIELDS = (
    "thstrm_amount",
    "thstrm_add_amount",
    "frmtrm_amount",
    "frmtrm_add_amount",
    "bfefrmtrm_amount",
)

FINANCIAL_COLUMNS = (
    "corp_code", "corp_name", "stock_code", "bsns_year", "reprt_code",
    "rcept_no", "fs_div", "sj_div", "account_nm", "ord", "currency",
    *(name + "_raw" for name in AMOUNT_FIELDS),
    *AMOUNT_FIELDS,
    "source_sha256", "row_sha256", "quality_flags", "missing_amount_fields",
)

def normalize_financials(
    raw_rows: list[dict[str, Any]],
    company: dict[str, str],
    year: int,
    raw_sha256: str,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """재무 행 품질 검사·STAGING/CURATED 분리"""

    staging: list[dict[str, str]] = []
    curated: list[dict[str, str]] = []
    seen_hashes: set[str] = set()
    seen_without_ord: set[str] = set()
    for source in raw_rows:
        if not isinstance(source, dict):
            raise ValueError("재무정보 목록에 JSON 객체가 아닌 행이 있습니다.")
        canonical = json.dumps(source, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        row_hash = sha256(canonical.encode("utf-8"))
        without_ord = {key: value for key, value in source.items() if key != "ord"}
        dedup_canonical = json.dumps(without_ord, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        dedup_hash = sha256(dedup_canonical.encode("utf-8"))

        flags: list[str] = []
        if row_hash in seen_hashes:
            flags.append("duplicate_row")
        elif dedup_hash in seen_without_ord:
            flags.append("duplicate_except_ord")
        seen_hashes.add(row_hash)
        seen_without_ord.add(dedup_hash)
        if str(source.get("bsns_year", year)) != str(year):
            flags.append("year_mismatch")
        if str(source.get("reprt_code", "11011")) != "11011":
            flags.append("report_mismatch")
        if source.get("fs_div") not in ("CFS", "OFS"):
            flags.append("invalid_financial_basis")
        if not str(source.get("rcept_no", "")).strip():
            flags.append("missing_receipt_number")
        if not str(source.get("account_nm", "")).strip():
            flags.append("missing_account_name")
        if not str(source.get("sj_div", "")).strip():
            flags.append("missing_statement_type")
        if not str(source.get("currency", "")).strip():
            flags.append("missing_currency")
        record: dict[str, str] = {
            "corp_code": company["corp_code"],
            "corp_name": company["corp_name"],
            "stock_code": company["stock_code"],
            "bsns_year": str(year),
            "reprt_code": "11011",
            "rcept_no": str(source.get("rcept_no", "")).strip(),
            "fs_div": str(source.get("fs_div", "")).strip(),
            "sj_div": str(source.get("sj_div", "")).strip(),
            "account_nm": str(source.get("account_nm", "")).strip(),
            "ord": str(source.get("ord", "")).strip(),
            "currency": str(source.get("currency", "")).strip(),
            "source_sha256": raw_sha256,
            "row_sha256": row_hash,
        }
        missing_amount_fields: list[str] = []
        for field in AMOUNT_FIELDS:
            raw_value = source.get(field)
            record[field + "_raw"] = "" if raw_value is None else str(raw_value)
            normalized, valid = normalize_amount(raw_value)
            record[field] = normalized
            if not valid:
                flags.append("invalid_" + field)
            elif normalized == "":
                missing_amount_fields.append(field)
        record["quality_flags"] = ",".join(flags)
        record["missing_amount_fields"] = ",".join(missing_amount_fields)
        staging.append(record)
        if not flags:
            curated.append(record.copy())
    return staging, curated
