"""KRX 종목 정규화·DART 기업 매핑"""

from __future__ import annotations

from collections import Counter, defaultdict
import re
from typing import Any


SECURITY_COLUMNS = (
    "base_date", "market", "stock_code", "isu_cd", "isu_nm", "isu_abbrv",
    "isu_eng_nm", "list_dd", "mkt_tp_nm", "security_group", "section_type",
    "share_kind", "parval", "list_shrs", "security_type", "special_type_candidate",
    "classification_source", "source_sha256",
)
LINK_COLUMNS = (
    *SECURITY_COLUMNS, "corp_code", "corp_name", "match_status", "name_match",
)
VERIFIED_COLUMNS = LINK_COLUMNS


def _normalized_name(value: str) -> str:
    """기업명 비교용 표기 정리"""

    value = value.upper().replace("주식회사", "").replace("㈜", "").replace("(주)", "")
    return re.sub(r"[^0-9A-Z가-힣]", "", value)


def classify_security(row: dict[str, str]) -> tuple[str, str, str]:
    """주식종류·특수종목 후보 분류"""

    kind = row["share_kind"].replace(" ", "")
    group = row["security_group"].replace(" ", "")
    name = f"{row['isu_nm']} {row['isu_abbrv']}".upper()
    if "우선" in kind:
        security_type = "PREFERRED"
        source = "KRX_KIND_STKCERT_TP_NM"
    elif "보통" in kind:
        security_type = "COMMON"
        source = "KRX_KIND_STKCERT_TP_NM"
    else:
        security_type = "UNKNOWN"
        source = "UNCLASSIFIED"

    special = ""
    if "부동산투자회사" in group:
        special = "REIT"
        source += "+KRX_SECUGRP_NM"
    elif re.search(r"스팩|SPAC|기업인수목적", name):
        special = "SPAC_CANDIDATE"
        source += "+NAME_HINT"
    elif re.search(r"리츠|REIT", name):
        special = "REIT_CANDIDATE"
        source += "+NAME_HINT"
    return security_type, special, source


def normalize_listings(
    raw_rows: list[dict[str, Any]], market: str, base_date: str, digest: str,
) -> list[dict[str, str]]:
    """KRX 종목코드 검증·정규화"""

    if market not in ("KOSPI", "KOSDAQ"):
        raise ValueError("지원하지 않는 시장입니다.")
    normalized: list[dict[str, str]] = []
    for index, raw in enumerate(raw_rows, start=1):
        stock_code = str(raw.get("ISU_SRT_CD") or "").strip()
        if not re.fullmatch(r"[0-9A-Z]{6}", stock_code):
            raise ValueError(f"{market} {index}행 종목코드 형식 오류: {stock_code!r}")
        isu_nm = str(raw.get("ISU_NM") or "").strip()
        isu_abbrv = str(raw.get("ISU_ABBRV") or "").strip()
        if not isu_nm and not isu_abbrv:
            raise ValueError(f"{market} {index}행 종목명 누락")
        row = {
            "base_date": base_date, "market": market, "stock_code": stock_code,
            "isu_cd": str(raw.get("ISU_CD") or "").strip(),
            "isu_nm": isu_nm, "isu_abbrv": isu_abbrv,
            "isu_eng_nm": str(raw.get("ISU_ENG_NM") or "").strip(),
            "list_dd": str(raw.get("LIST_DD") or "").strip(),
            "mkt_tp_nm": str(raw.get("MKT_TP_NM") or "").strip(),
            "security_group": str(raw.get("SECUGRP_NM") or "").strip(),
            "section_type": str(raw.get("SECT_TP_NM") or "").strip(),
            "share_kind": str(raw.get("KIND_STKCERT_TP_NM") or "").strip(),
            "parval": str(raw.get("PARVAL") or "").strip(),
            "list_shrs": str(raw.get("LIST_SHRS") or "").strip(),
            "source_sha256": digest,
        }
        row["security_type"], row["special_type_candidate"], row["classification_source"] = (
            classify_security(row)
        )
        normalized.append(row)
    return sorted(normalized, key=lambda row: (row["market"], row["stock_code"], row["isu_cd"]))


def map_companies(
    securities: list[dict[str, str]], companies: list[dict[str, str]],
) -> tuple[list[dict[str, str]], list[dict[str, str]], dict[str, int]]:
    """종목코드 일치·충돌·누락 검사"""

    by_stock: dict[str, list[dict[str, str]]] = defaultdict(list)
    for company in companies:
        if company.get("stock_code"):
            by_stock[company["stock_code"]].append(company)
    security_code_count = Counter(row["stock_code"] for row in securities)
    links: list[dict[str, str]] = []
    for item in securities:
        code = item["stock_code"]
        matches = by_stock.get(code, [])
        if security_code_count[code] > 1:
            status = "duplicate_krx_code"
        elif len(matches) > 1:
            status = "ambiguous_dart_code"
        elif not matches:
            status = "unmatched_dart"
        else:
            dart_name = _normalized_name(matches[0].get("corp_name", ""))
            krx_names = {_normalized_name(item["isu_nm"]), _normalized_name(item["isu_abbrv"])}
            status = "matched" if dart_name and dart_name in krx_names else "review_name"
        candidate = matches[0] if len(matches) == 1 else {}
        links.append({
            **item,
            "corp_code": candidate.get("corp_code", "") if status in ("matched", "review_name") else "",
            "corp_name": candidate.get("corp_name", "") if status in ("matched", "review_name") else "",
            "match_status": status,
            "name_match": "true" if status == "matched" else "false",
        })
    verified = [row for row in links if row["match_status"] == "matched"]
    stats = dict(sorted(Counter(row["match_status"] for row in links).items()))
    for status in ("matched", "review_name", "unmatched_dart", "ambiguous_dart_code", "duplicate_krx_code"):
        stats.setdefault(status, 0)
    stats["total"] = len(links)
    stats["verified"] = len(verified)
    return links, verified, stats
