"""공공데이터 상장종목 정규화"""

from __future__ import annotations

from collections import Counter
import re
from typing import Any

from dart_agent.processing.listings import (
    LINK_COLUMNS, SECURITY_COLUMNS, VERIFIED_COLUMNS, normalize_listings,
)


PUBLIC_EXTRA_COLUMNS = ("source_bas_dt", "source_corp_nm", "corporate_registration_no", "source_stock_code")
PUBLIC_SECURITY_COLUMNS = (*SECURITY_COLUMNS, *PUBLIC_EXTRA_COLUMNS)
PUBLIC_LINK_COLUMNS = (*LINK_COLUMNS, *PUBLIC_EXTRA_COLUMNS)
PUBLIC_VERIFIED_COLUMNS = (*VERIFIED_COLUMNS, *PUBLIC_EXTRA_COLUMNS)

MARKET_NAMES = {
    "KOSPI": "KOSPI", "코스피": "KOSPI", "유가증권": "KOSPI", "유가증권시장": "KOSPI",
    "KOSDAQ": "KOSDAQ", "코스닥": "KOSDAQ", "코스닥시장": "KOSDAQ",
}


def normalize_public_stock_code(source_code: str) -> str:
    """공공데이터 단축코드의 주식 접두어 정규화"""

    code = source_code.strip().upper()
    if re.fullmatch(r"A[0-9A-Z]{6}", code):
        return code[1:]
    if re.fullmatch(r"[0-9A-Z]{6}", code):
        return code
    raise ValueError(f"상장종목 단축코드 형식 오류: {source_code!r}")


def normalize_public_rows(
    rows: list[dict[str, Any]], base_date: str, digest: str,
) -> tuple[list[dict[str, str]], dict[str, int]]:
    """시장 분류·기존 종목 매핑 스키마 변환"""

    normalized: list[dict[str, str]] = []
    skipped: Counter[str] = Counter()
    for index, raw in enumerate(rows, start=1):
        row_date = str(raw.get("basDt") or "").strip()
        if row_date != base_date:
            raise ValueError(f"{index}행 기준일 불일치: {row_date!r}")
        raw_market = str(raw.get("mrktCtg") or "").strip()
        market = MARKET_NAMES.get(raw_market)
        if market is None:
            skipped[raw_market or "시장 미기재"] += 1
            continue
        source_code = str(raw.get("srtnCd") or "")
        code = normalize_public_stock_code(source_code)
        item_name = str(raw.get("itmsNm") or "").strip()
        corp_name = str(raw.get("corpNm") or "").strip()
        adapted = {
            "ISU_CD": str(raw.get("isinCd") or "").strip(),
            "ISU_SRT_CD": code,
            "ISU_NM": item_name,
            "ISU_ABBRV": corp_name or item_name,
            "ISU_ENG_NM": "",
            "LIST_DD": "",
            "MKT_TP_NM": market,
            "SECUGRP_NM": "",
            "SECT_TP_NM": "",
            "KIND_STKCERT_TP_NM": "",
            "PARVAL": "",
            "LIST_SHRS": "",
        }
        converted = normalize_listings([adapted], market, base_date, digest)[0]
        converted.update({
            "source_bas_dt": row_date,
            "source_corp_nm": corp_name,
            "corporate_registration_no": str(raw.get("crno") or "").strip(),
            "source_stock_code": source_code,
        })
        normalized.append(converted)
    return normalized, dict(sorted(skipped.items()))
