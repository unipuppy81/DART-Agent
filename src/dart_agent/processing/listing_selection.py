"""종목유형 후보 분석·기업 단위 수집대상 선정"""

from __future__ import annotations

from collections import Counter, defaultdict
import re
from typing import Any


TYPE_DETAIL_COLUMNS = (
    "base_date", "market", "stock_code", "corp_code", "corp_name", "security_name",
    "previous_review_reason", "detected_type", "type_confidence", "evidence",
    "policy_decision", "review_status",
)
SECURITY_DECISION_COLUMNS = (
    "base_date", "market", "stock_code", "corp_code", "corp_name", "security_name",
    "isin", "match_status", "detected_type", "type_confidence", "evidence",
    "policy_decision", "company_status", "selected_as_primary", "source_sha256",
)
COMPANY_MASTER_COLUMNS = (
    "base_date", "corp_code", "corp_name", "market", "primary_stock_code", "primary_isin",
    "company_status", "share_type", "type_confidence", "policy_decision",
    "linked_securities", "all_stock_codes", "excluded_stock_codes", "source_sha256",
)
QUEUE_COLUMNS = (
    "base_date", "corp_code", "corp_name", "market", "stock_code", "company_status",
    "source_sha256",
)

PREFERRED_SUFFIX = re.compile(r"(?:\d+우[A-D]?|우[A-D]?|우선주)$", re.IGNORECASE)
# '아인스팩씨엔에스', '메리츠금융지주'처럼 이름에 글자만 든 일반 회사는 제외
SPAC_TOKEN = re.compile(r"기업인수목적|스팩(?=\s|$)|스팩\s*\d+\s*호|\d+\s*호\s*스팩|\bSPAC\b", re.IGNORECASE)
REIT_TOKEN = re.compile(r"부동산투자회사|리츠(?=\s|$)|\bREIT(?:S)?\b", re.IGNORECASE)
NAME_ONLY_CANDIDATES = {"SPAC_CANDIDATE", "REIT_CANDIDATE"}
ETF_ETN_TOKEN = re.compile(r"\bETF\b|\bETN\b|상장지수펀드|상장지수증권", re.IGNORECASE)
VALID_MARKETS = {"KOSPI", "KOSDAQ"}
VALID_MATCH_STATUSES = {
    "matched", "review_name", "unmatched_dart", "ambiguous_dart_code", "duplicate_krx_code",
}
VALID_SHARE_TYPES = {"COMMON", "PREFERRED", "UNKNOWN"}


def _names(row: dict[str, str]) -> str:
    """종목 이름 텍스트 병합"""

    return " ".join((row.get("isu_nm", ""), row.get("isu_abbrv", ""))).upper()


def classify_listing(row: dict[str, str]) -> tuple[str, str, str, str]:
    """종목유형과 근거 수준 구분"""

    share_type = (row.get("security_type") or "UNKNOWN").upper()
    source = (row.get("classification_source") or "").upper()
    special = (row.get("special_type_candidate") or "").upper()
    share_kind = row.get("share_kind", "")
    security_group = row.get("security_group", "")
    names = _names(row)
    if special in NAME_ONLY_CANDIDATES:
        # 이름만 보고 붙인 후보 표시는 아래에서 다시 판단
        special = ""

    if share_type not in VALID_SHARE_TYPES:
        raise ValueError(f"잘못된 주식종류: {share_type!r}")
    if share_type == "PREFERRED" and ("우선" in share_kind or "KRX_KIND_STKCERT" in source):
        return "PREFERRED", "CONFIRMED", "KRX 주식종류", "EXCLUDE_SECURITY"
    # 보통주는 종목코드가 0으로 끝남
    common_code = row.get("stock_code", "").endswith("0")
    if share_type == "PREFERRED" or not common_code and any(PREFERRED_SUFFIX.search(name.strip()) for name in (row.get("isu_nm", ""), row.get("isu_abbrv", "")) if name):
        return "PREFERRED", "CANDIDATE", "종목명 우선주 표기", "HOLD_TYPE"

    if "부동산투자회사" in security_group or (special == "REIT" and "KRX_SECUGRP" in source):
        return "REIT", "CONFIRMED", "KRX 증권구분", "EXCLUDE_SPECIAL"
    if "SPAC" in special or SPAC_TOKEN.search(names):
        return "SPAC", "CANDIDATE", "종목명 또는 기존 분류 후보", "HOLD_TYPE"
    if "REIT" in special or REIT_TOKEN.search(names):
        return "REIT", "CANDIDATE", "종목명 또는 기존 분류 후보", "HOLD_TYPE"
    if "ETF" in security_group.upper() or "ETN" in security_group.upper():
        return "ETF_ETN", "CONFIRMED", "KRX 증권구분", "EXCLUDE_SPECIAL"
    if ETF_ETN_TOKEN.search(names):
        return "ETF_ETN", "CANDIDATE", "종목명 ETF·ETN 표기", "HOLD_TYPE"
    if special:
        return "OTHER_SPECIAL", "CANDIDATE", "기존 특수종목 표시", "HOLD_TYPE"
    if share_type == "COMMON" and ("보통" in share_kind or "KRX_KIND_STKCERT" in source):
        return "COMMON", "CONFIRMED", "KRX 주식종류", "ELIGIBLE"
    return "UNKNOWN", "UNKNOWN", "주식종류 공식 근거 없음", "PROVISIONAL"


def _validate_rows(rows: list[dict[str, str]], base_date: str) -> None:
    """원본 종목 매핑 입력 검사"""

    if not rows:
        raise ValueError("종목 매핑 행이 없습니다.")
    unique: set[tuple[str, str]] = set()
    for row in rows:
        if row.get("base_date") != base_date:
            raise ValueError(f"기준일 불일치: {row.get('stock_code', '')}")
        if row.get("market") not in VALID_MARKETS:
            raise ValueError(f"지원하지 않는 시장: {row.get('market', '')}")
        if row.get("match_status") not in VALID_MATCH_STATUSES:
            raise ValueError(f"매핑 상태 오류: {row.get('match_status', '')}")
        pair = (row.get("market", ""), row.get("stock_code", ""))
        if pair in unique:
            raise ValueError(f"동일 시장·종목코드 중복: {pair}")
        unique.add(pair)
        corp_code = row.get("corp_code", "")
        if corp_code and not re.fullmatch(r"[0-9]{8}", corp_code):
            raise ValueError(f"기업 고유번호 형식 오류: {corp_code}")


def select_listing_companies(
    rows: list[dict[str, str]],
    previous_type_candidates: list[dict[str, str]],
    base_date: str,
    *,
    include_provisional: bool = False,
    policy_version: str = "2026-12-22.v1",
    confirmed_names: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]], list[dict[str, str]], dict[str, Any]]:
    """종목 1개씩 검토하고 기업당 대표 종목 1개 선정

    confirmed_names는 표기는 달라도 같은 회사로 확인한 (고유번호, 종목코드).
    """

    _validate_rows(rows, base_date)
    keyed_rows = {(r["market"], r["stock_code"]): r for r in rows}
    classified = {key: classify_listing(row) for key, row in keyed_rows.items()}
    previous_keys: set[tuple[str, str]] = set()
    details: list[dict[str, str]] = []
    for candidate in previous_type_candidates:
        key = (candidate.get("market", ""), candidate.get("stock_code", ""))
        if key in previous_keys:
            raise ValueError(f"기존 유형 후보 중복: {key}")
        previous_keys.add(key)
        if key not in keyed_rows:
            raise ValueError(f"원본에 없는 유형 후보: {key}")
        row = keyed_rows[key]
        kind, confidence, evidence, decision = classified[key]
        details.append({
            "base_date": base_date, "market": row["market"], "stock_code": row["stock_code"],
            "corp_code": row.get("corp_code", ""), "corp_name": row.get("corp_name", ""),
            "security_name": row.get("isu_nm", ""),
            "previous_review_reason": candidate.get("type_review_reason", ""),
            "detected_type": kind, "type_confidence": confidence,
            "evidence": evidence, "policy_decision": decision,
            "review_status": "CONFIRMED" if confidence == "CONFIRMED" else "REVIEW_REQUIRED",
        })

    # 분류 규칙 변경으로 새로 생긴 후보는 별도 보고
    new_flags = [
        (row["market"], row["stock_code"])
        for row in rows
        if classified[(row["market"], row["stock_code"])][0] != "UNKNOWN"
        and (row["market"], row["stock_code"]) not in previous_keys
        and classified[(row["market"], row["stock_code"])][0] != "COMMON"
    ]
    by_company: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        if row.get("corp_code") and row.get("match_status") in {"matched", "review_name"}:
            by_company[row["corp_code"]].append(row)

    masters: list[dict[str, str]] = []
    company_statuses: dict[str, str] = {}
    selected_pairs: set[tuple[str, str]] = set()
    for corp_code, securities in sorted(by_company.items()):
        securities.sort(key=lambda r: (r["market"], r["stock_code"]))
        primary_options = [
            r for r in securities
            if (r["match_status"] == "matched" or (corp_code, r["stock_code"]) in confirmed_names)
            and classified[(r["market"], r["stock_code"])][0] in {"COMMON", "UNKNOWN"}
        ]
        confirmed = [
            r for r in primary_options
            if classified[(r["market"], r["stock_code"])][0] == "COMMON"
        ]
        if len(confirmed) == 1:
            chosen = confirmed[0]
        elif len(confirmed) > 1:
            chosen = None
        elif len(primary_options) == 1:
            chosen = primary_options[0]
        else:
            chosen = None

        if len(confirmed) > 1 or (not confirmed and len(primary_options) > 1):
            status = "HOLD_MULTIPLE_PRIMARY"
        elif chosen is not None:
            kind, confidence, evidence, decision = classified[(chosen["market"], chosen["stock_code"])]
            status = "READY_CONFIRMED" if kind == "COMMON" and confidence == "CONFIRMED" else "READY_PROVISIONAL"
        elif any(r["match_status"] == "review_name" for r in securities):
            status = "HOLD_NAME"
        elif all(classified[(r["market"], r["stock_code"])][0] == "PREFERRED" for r in securities):
            status = "EXCLUDE_PREFERRED_ONLY"
        elif all(
            classified[(r["market"], r["stock_code"])][3] == "EXCLUDE_SPECIAL"
            for r in securities
        ):
            status = "EXCLUDE_SPECIAL"
        else:
            status = "HOLD_SPECIAL"

        company_statuses[corp_code] = status
        chosen_row = chosen if status.startswith("READY_") else None
        if chosen_row:
            selected_pairs.add((chosen_row["market"], chosen_row["stock_code"]))
            kind, confidence, _, decision = classified[(chosen_row["market"], chosen_row["stock_code"])]
        else:
            kind, confidence, decision = "", "", "HOLD" if status.startswith("HOLD_") else "EXCLUDE"
        masters.append({
            "base_date": base_date, "corp_code": corp_code,
            "corp_name": (chosen_row or securities[0]).get("corp_name", ""),
            "market": chosen_row["market"] if chosen_row else "",
            "primary_stock_code": chosen_row["stock_code"] if chosen_row else "",
            "primary_isin": chosen_row.get("isu_cd", "") if chosen_row else "",
            "company_status": status, "share_type": kind, "type_confidence": confidence,
            "policy_decision": decision,
            "linked_securities": str(len(securities)),
            "all_stock_codes": ",".join(r["stock_code"] for r in securities),
            "excluded_stock_codes": ",".join(
                r["stock_code"] for r in securities if chosen_row is None or r is not chosen_row
            ),
            "source_sha256": ",".join(sorted({r.get("source_sha256", "") for r in securities if r.get("source_sha256")})),
        })

    decisions: list[dict[str, str]] = []
    for row in rows:
        key = (row["market"], row["stock_code"])
        kind, confidence, evidence, decision = classified[key]
        is_primary = key in selected_pairs
        if row.get("match_status") not in {"matched", "review_name"}:
            final_decision = "HOLD_UNMAPPED"
        elif is_primary:
            final_decision = "SELECTED_PRIMARY"
        elif decision == "EXCLUDE_SECURITY":
            final_decision = "EXCLUDE_SECURITY"
        elif decision == "EXCLUDE_SPECIAL":
            final_decision = "EXCLUDE_SPECIAL"
        elif row.get("match_status") == "review_name":
            final_decision = "HOLD_NAME"
        else:
            final_decision = "HOLD_OR_SECONDARY"
        decisions.append({
            "base_date": base_date, "market": row["market"], "stock_code": row["stock_code"],
            "corp_code": row.get("corp_code", ""), "corp_name": row.get("corp_name", ""),
            "security_name": row.get("isu_nm", ""), "isin": row.get("isu_cd", ""),
            "match_status": row.get("match_status", ""), "detected_type": kind,
            "type_confidence": confidence, "evidence": evidence,
            "policy_decision": final_decision,
            "company_status": company_statuses.get(row.get("corp_code", ""), "HOLD_UNMAPPED"),
            "selected_as_primary": "true" if is_primary else "false",
            "source_sha256": row.get("source_sha256", ""),
        })

    queue = [
        {"base_date": row["base_date"], "corp_code": row["corp_code"],
         "corp_name": row["corp_name"], "market": row["market"],
         "stock_code": row["primary_stock_code"], "company_status": row["company_status"],
         "source_sha256": row["source_sha256"]}
        for row in masters
        if row["company_status"] == "READY_CONFIRMED"
        or (include_provisional and row["company_status"] == "READY_PROVISIONAL")
    ]
    status_counts = Counter(row["company_status"] for row in masters)
    type_counts = Counter(row["detected_type"] for row in details)
    confidence_counts = Counter(row["type_confidence"] for row in details)
    report = {
        "base_date": base_date,
        "policy_version": policy_version,
        "source_securities": len(rows),
        "source_review_candidates": len(previous_type_candidates),
        "type_candidate_counts": dict(sorted(type_counts.items())),
        "type_candidate_confidence_counts": dict(sorted(confidence_counts.items())),
        "all_security_type_counts": dict(sorted(Counter(r["detected_type"] for r in decisions).items())),
        "security_decision_counts": dict(sorted(Counter(r["policy_decision"] for r in decisions).items())),
        "source_match_status_counts": dict(sorted(Counter(r["match_status"] for r in decisions).items())),
        "new_type_candidates_outside_previous_review": len(new_flags),
        "new_type_candidate_codes": [f"{m}:{c}" for m, c in sorted(new_flags)],
        "unique_mapped_companies": len(masters),
        "multi_security_company_count": sum(1 for r in masters if int(r["linked_securities"]) > 1),
        "company_status_counts": dict(sorted(status_counts.items())),
        "queue_count": len(queue),
        "queue_includes_provisional": include_provisional,
        "review_required_count": sum(1 for r in details if r["review_status"] == "REVIEW_REQUIRED"),
        "notes": "명칭·유형 후보는 공식 주식종류 자료로 별도 확인. 잠정 수집 대상은 확정 기업이 아님.",
    }
    details.sort(key=lambda r: (r["market"], r["stock_code"]))
    decisions.sort(key=lambda r: (r["market"], r["stock_code"]))
    masters.sort(key=lambda r: r["corp_code"])
    queue.sort(key=lambda r: r["corp_code"])
    return details, decisions, masters, queue, report
