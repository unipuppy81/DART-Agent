"""종목유형 분석 및 기업 단위 선정 테스트"""

import pytest

from dart_agent.processing.listing_selection import (
    classify_listing, select_listing_companies,
)


def _row(code="005930", corp="00126380", name="삼성전자", **overrides):
    row = {
        "base_date": "20261221", "market": "KOSPI", "stock_code": code,
        "corp_code": corp, "corp_name": name, "isu_nm": name, "isu_abbrv": name,
        "isu_cd": "KR7" + code + "000", "match_status": "matched",
        "security_type": "UNKNOWN", "special_type_candidate": "",
        "share_kind": "", "security_group": "", "classification_source": "UNCLASSIFIED",
        "source_sha256": "a" * 64,
    }
    row.update(overrides)
    return row


def _candidate(row, reason="기존 검토 후보"):
    return {
        "market": row["market"], "stock_code": row["stock_code"],
        "type_review_reason": reason,
    }


def test_preferred_7_char_and_common_dedup():
    """우선주와 보통주의 동일 법인 재무수집 중복 방지"""

    common = _row()
    preferred = _row("005935", isu_nm="삼성전자우", isu_abbrv="삼성전자우")
    details, decisions, master, queue, summary = select_listing_companies(
        [preferred, common], [_candidate(preferred)], "20261221", include_provisional=True,
    )
    assert details[0]["detected_type"] == "PREFERRED"
    assert details[0]["review_status"] == "REVIEW_REQUIRED"
    assert len(master) == 1
    assert master[0]["primary_stock_code"] == "005930"
    assert master[0]["linked_securities"] == "2"
    assert len(queue) == 1
    assert sum(d["selected_as_primary"] == "true" for d in decisions) == 1
    assert summary["unique_mapped_companies"] == 1


def test_name_and_special_hold():
    """기업명 검토·스팩·리츠 후보 자동 수집 차단"""

    name = _row("204610", "00000001", "티쓰리", match_status="review_name")
    spac = _row("0098T0", "00000002", "교보19호스팩", isu_nm="교보19호스팩")
    reit = _row("123456", "00000003", "가나다리츠", isu_nm="가나다리츠")
    _, _, master, queue, report = select_listing_companies(
        [name, spac, reit], [_candidate(spac), _candidate(reit)], "20261221",
        include_provisional=True,
    )
    assert not queue
    assert {r["company_status"] for r in master} == {"HOLD_NAME", "HOLD_SPECIAL"}
    assert report["type_candidate_counts"] == {"REIT": 1, "SPAC": 1}


def test_explicit_classified_common_and_preferred():
    """공식 주식종류 필드가 있는 경우에만 확정"""

    common = _row(security_type="COMMON", share_kind="보통주", classification_source="KRX_KIND_STKCERT_TP_NM")
    preferred = _row("005935", security_type="PREFERRED", share_kind="우선주", classification_source="KRX_KIND_STKCERT_TP_NM")
    assert classify_listing(common)[:2] == ("COMMON", "CONFIRMED")
    assert classify_listing(preferred)[:2] == ("PREFERRED", "CONFIRMED")
    _, _, master, queue, _ = select_listing_companies(
        [common, preferred], [_candidate(preferred)], "20261221",
    )
    assert master[0]["company_status"] == "READY_CONFIRMED"
    assert len(queue) == 1


def test_two_unknown_primaries_are_held():
    """동일 기업 복수 미확정 종목 대표값 임의 선정 금지"""

    left = _row("005930")
    right = _row("005931")
    _, _, masters, queue, _ = select_listing_companies(
        [left, right], [], "20261221", include_provisional=True,
    )
    assert masters[0]["company_status"] == "HOLD_MULTIPLE_PRIMARY"
    assert masters[0]["primary_stock_code"] == ""
    assert not queue


def test_provisional_queue_explicit_opt_in_only():
    """유형 미확정은 기본 수집 대기열 제외"""

    row = _row()
    _, _, master, queue, _ = select_listing_companies([row], [], "20261221")
    assert master[0]["company_status"] == "READY_PROVISIONAL"
    assert queue == []
    _, _, _, queue, _ = select_listing_companies([row], [], "20261221", include_provisional=True)
    assert len(queue) == 1


def test_previous_candidates_count_and_new_flags():
    """기존 유형 후보의 누락·신규 유형 식별"""

    spac = _row("0098T0", "00000002", "교보19호스팩")
    reit = _row("123456", "00000003", "가나다리츠")
    _, _, _, _, report = select_listing_companies(
        [spac, reit], [_candidate(spac)], "20261221",
    )
    assert report["source_review_candidates"] == 1
    assert report["new_type_candidate_codes"] == ["KOSPI:123456"]


def test_95_candidates_are_all_classified():
    """유형 검토 95건을 전체 빠짐없이 보고"""

    rows = []
    for i in range(95):
        code = f"{100000 + i:06d}"
        if i < 30:
            name = f"예시{i}우"
        elif i < 65:
            name = f"예시{i}스팩"
        else:
            name = f"예시{i}리츠"
        rows.append(_row(code, f"{30000000 + i:08d}", name))
    details, decisions, master, queue, report = select_listing_companies(
        rows, [_candidate(row) for row in rows], "20261221", include_provisional=True,
    )
    assert len(details) == 95
    assert len(decisions) == 95
    assert len(master) == 95
    assert len(queue) == 0
    assert report["type_candidate_counts"] == {"PREFERRED": 30, "REIT": 30, "SPAC": 35}
    assert report["review_required_count"] == 95


def test_wrong_date_or_missing_candidate_rejected():
    """입력 누락·기준일 불일치 시 생성 차단"""

    row = _row()
    with pytest.raises(ValueError, match="기준일"):
        select_listing_companies([row], [], "20261220")
    with pytest.raises(ValueError, match="없는 유형 후보"):
        select_listing_companies([row], [{"market": "KOSPI", "stock_code": "111111"}], "20261221")


def test_unmapped_row_not_in_company_master():
    """미연결 종목은 기업 마스터에서 제외"""

    row = _row(corp="", match_status="unmatched_dart")
    _, decisions, master, queue, _ = select_listing_companies([row], [], "20261221")
    assert not master and not queue
    assert decisions[0]["policy_decision"] == "HOLD_UNMAPPED"


def test_confirmed_reit_excluded_from_main_collection():
    """공식 리츠 분류가 있으면 일반기업 수집에서 제외"""

    reit = _row("123456", "00000003", "가나다리츠", security_group="부동산투자회사")
    _, decisions, master, queue, _ = select_listing_companies(
        [reit], [_candidate(reit)], "20261221", include_provisional=True,
    )
    assert master[0]["company_status"] == "EXCLUDE_SPECIAL"
    assert decisions[0]["policy_decision"] == "EXCLUDE_SPECIAL"
    assert queue == []
