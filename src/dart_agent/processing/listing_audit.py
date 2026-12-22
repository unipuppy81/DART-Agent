"""상장종목 기업명·종목유형 검토"""

from __future__ import annotations

from collections import Counter
import re
from typing import Any


NAME_REVIEW_COLUMNS = (
    "base_date", "market", "stock_code", "corp_code", "dart_corp_name",
    "source_corp_name", "security_name", "security_abbreviation",
    "match_status", "name_review_hint", "review_status",
)
TYPE_REVIEW_COLUMNS = (
    "base_date", "market", "stock_code", "corp_code", "corp_name",
    "security_name", "security_type", "special_type_candidate",
    "type_review_reason", "review_status",
)
CANDIDATE_COLUMNS = (
    "base_date", "market", "stock_code", "corp_code", "corp_name",
    "isin", "security_type", "collection_status", "classification_source",
    "source_sha256",
)

VALID_MATCH_STATUSES = {
    "matched", "review_name", "unmatched_dart",
    "ambiguous_dart_code", "duplicate_krx_code",
}
VALID_SECURITY_TYPES = {"COMMON", "PREFERRED", "UNKNOWN"}


def _compact(value: str) -> str:
    """이름 비교용 공백·법인표기 정리"""

    value = value.upper().replace("주식회사", "").replace("㈜", "").replace("(주)", "")
    return re.sub(r"[^가-힣A-Z0-9]", "", value)


def _name_hint(row: dict[str, str]) -> str:
    """불일치 기업명 검토 힌트"""

    source = _compact(row.get("source_corp_nm", ""))
    dart = _compact(row.get("corp_name", ""))
    item = _compact(row.get("isu_nm", ""))
    if source and source == dart:
        return "발행법인명 일치·종목명 차이"
    if dart and item and (item.startswith(dart) or dart.startswith(item)):
        return "종목명 접두·접미 차이"
    if not source:
        return "원천 발행법인명 부재"
    return "법인명 직접 확인 필요"


def _type_reasons(row: dict[str, str]) -> list[str]:
    """확정되지 않은 종목유형 후보 식별"""

    name = re.sub(r"\s+", "", f"{row.get('isu_nm', '')} {row.get('isu_abbrv', '')}".upper())
    security_type = row.get("security_type", "UNKNOWN").upper()
    special = row.get("special_type_candidate", "").upper()
    reasons: list[str] = []

    if security_type == "PREFERRED":
        reasons.append("우선주 확정")
    elif re.search(r"(?:\d+우[A-D]?|우[A-D]?|우선주)$", _compact(row.get("isu_nm", ""))):
        reasons.append("우선주 명칭 후보")

    if special == "REIT" or "REIT_CANDIDATE" in special or re.search(r"리츠|REIT", name):
        reasons.append("리츠 후보")
    if "SPAC_CANDIDATE" in special or re.search(r"스팩|SPAC|기업인수목적", name):
        reasons.append("스팩 후보")
    if special and special not in {"REIT", "REIT_CANDIDATE", "SPAC_CANDIDATE"}:
        reasons.append("미분류 특수종목")
    return reasons


def audit_listings(
    rows: list[dict[str, str]], base_date: str,
) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]], dict[str, Any]]:
    """기업명 검토·종목유형 후보·재무수집 후보 분리"""

    if not rows:
        raise ValueError("검토할 상장종목 데이터가 없습니다.")
    name_reviews: list[dict[str, str]] = []
    type_reviews: list[dict[str, str]] = []
    candidates: list[dict[str, str]] = []
    status_counts: Counter[str] = Counter()
    type_counts: Counter[str] = Counter()
    excluded_counts: Counter[str] = Counter()
    confirmed_common = 0

    corp_counts = Counter(
        row.get("corp_code", "") for row in rows
        if row.get("corp_code") and row.get("match_status") in {"matched", "review_name"}
    )
    for row in rows:
        if row.get("base_date") != base_date:
            raise ValueError(f"기준일 불일치: {row.get('stock_code', '')}")
        status = row.get("match_status", "")
        if status not in VALID_MATCH_STATUSES:
            raise ValueError(f"매핑 상태 오류: {status!r}")
        security_type = (row.get("security_type") or "UNKNOWN").upper()
        if security_type not in VALID_SECURITY_TYPES:
            raise ValueError(f"종목유형 오류: {security_type!r}")
        status_counts[status] += 1
        type_counts[security_type] += 1

        if status == "review_name":
            name_reviews.append({
                "base_date": base_date,
                "market": row.get("market", ""),
                "stock_code": row.get("stock_code", ""),
                "corp_code": row.get("corp_code", ""),
                "dart_corp_name": row.get("corp_name", ""),
                "source_corp_name": row.get("source_corp_nm", ""),
                "security_name": row.get("isu_nm", ""),
                "security_abbreviation": row.get("isu_abbrv", ""),
                "match_status": status,
                "name_review_hint": _name_hint(row),
                "review_status": "PENDING",
            })

        type_reasons = _type_reasons(row)
        if type_reasons:
            type_reviews.append({
                "base_date": base_date,
                "market": row.get("market", ""),
                "stock_code": row.get("stock_code", ""),
                "corp_code": row.get("corp_code", ""),
                "corp_name": row.get("corp_name", ""),
                "security_name": row.get("isu_nm", ""),
                "security_type": security_type,
                "special_type_candidate": row.get("special_type_candidate", ""),
                "type_review_reason": ", ".join(type_reasons),
                "review_status": "PENDING" if security_type != "PREFERRED" else "EXCLUDE_PREFERRED",
            })

        if status != "matched":
            excluded_counts[status] += 1
            continue
        if corp_counts[row.get("corp_code", "")] != 1 or not row.get("corp_code"):
            excluded_counts["duplicate_or_missing_corp_code"] += 1
            continue
        if type_reasons:
            excluded_counts["security_type_review"] += 1
            continue

        collection_status = "CONFIRMED_COMMON" if security_type == "COMMON" else "PROVISIONAL"
        if collection_status == "CONFIRMED_COMMON":
            confirmed_common += 1
        candidates.append({
            "base_date": base_date,
            "market": row.get("market", ""),
            "stock_code": row.get("stock_code", ""),
            "corp_code": row.get("corp_code", ""),
            "corp_name": row.get("corp_name", ""),
            "isin": row.get("isu_cd", ""),
            "security_type": security_type,
            "collection_status": collection_status,
            "classification_source": row.get("classification_source", ""),
            "source_sha256": row.get("source_sha256", ""),
        })

    key = lambda row: (row["market"], row["stock_code"])
    name_reviews.sort(key=key)
    type_reviews.sort(key=key)
    candidates.sort(key=key)
    report: dict[str, Any] = {
        "base_date": base_date,
        "total_securities": len(rows),
        "match_status_counts": dict(sorted(status_counts.items())),
        "security_type_counts": dict(sorted(type_counts.items())),
        "name_review_count": len(name_reviews),
        "type_review_count": len(type_reviews),
        "collection_candidate_count": len(candidates),
        "confirmed_common_count": confirmed_common,
        "provisional_count": len(candidates) - confirmed_common,
        "excluded_or_held_counts": dict(sorted(excluded_counts.items())),
        "policy": {
            "name_mismatch": "PENDING: 종목코드 일치만으로 이름 불일치 자동 승인 금지",
            "preferred": "확정 우선주 제외, 명칭 후보는 보류",
            "spac_and_reit": "명칭 후보는 별도 검토 전 재무수집 후보에서 보류",
            "unknown_share_type": "일반 종목의 유형 미확정은 PROVISIONAL만 부여",
            "final_company_master": "별도 종목유형 근거 확인 전 최종 확정 불가",
        },
    }
    return name_reviews, type_reviews, candidates, report
