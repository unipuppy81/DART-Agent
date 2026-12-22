"""상장종목 검토 규칙 테스트"""

import pytest

from dart_agent.processing.listing_audit import audit_listings


def _row(code="005930", name="삼성전자", status="matched", security_type="UNKNOWN", **kwargs):
    row = {
        "base_date": "20261221", "market": "KOSPI", "stock_code": code,
        "corp_code": code.zfill(8), "corp_name": name,
        "source_corp_nm": name, "isu_nm": name, "isu_abbrv": name,
        "match_status": status, "security_type": security_type,
        "special_type_candidate": "", "isu_cd": "KR7005930003",
        "classification_source": "UNCLASSIFIED", "source_sha256": "a" * 64,
    }
    row.update(kwargs)
    return row


def test_matching_unknown_type_is_provisional():
    """종목유형 미확정 자동 승인 차단"""

    names, types, candidates, report = audit_listings([_row()], "20261221")
    assert not names and not types
    assert candidates[0]["collection_status"] == "PROVISIONAL"
    assert report["confirmed_common_count"] == 0


def test_mismatched_name_goes_to_review():
    """기업명 불일치 검토 분리"""

    rows = [_row(status="review_name", source_corp_nm="삼성전자홀딩스", isu_nm="삼성전자")]
    names, types, candidates, report = audit_listings(rows, "20261221")
    assert len(names) == 1 and not types and not candidates
    assert names[0]["review_status"] == "PENDING"
    assert report["excluded_or_held_counts"]["review_name"] == 1


def test_spac_and_reit_are_held():
    """스팩·리츠 명칭 후보 수집 보류"""

    rows = [
        _row("0068Y0", "비엔케이제3호스팩"),
        _row("100002", "예시리츠"),
    ]
    _, types, candidates, report = audit_listings(rows, "20261221")
    assert len(types) == 2
    assert not candidates
    assert report["excluded_or_held_counts"]["security_type_review"] == 2


def test_preferred_name_and_explicit_preferred():
    """명칭 우선주 후보·주식종류 우선주 구분"""

    rows = [
        _row("005935", "삼성전자", isu_nm="삼성전자우"),
        _row("999999", "일반기업", security_type="PREFERRED"),
        _row("123456", "우진", security_type="UNKNOWN"),
    ]
    _, types, candidates, report = audit_listings(rows, "20261221")
    assert len(types) == 2
    assert len(candidates) == 1 and candidates[0]["corp_name"] == "우진"
    assert report["provisional_count"] == 1


def test_confirmed_common_and_duplicate_corp():
    """확정 보통주와 복수 종목 식별"""

    rows = [
        _row("005930", "삼성전자", security_type="COMMON"),
        _row("0068Y0", "다른기업", corp_code="005930".zfill(8)),
    ]
    _, _, candidates, report = audit_listings(rows, "20261221")
    assert not candidates
    assert report["excluded_or_held_counts"]["duplicate_or_missing_corp_code"] == 2


def test_reject_wrong_date_or_unknown_status():
    """기준일·매핑 상태 유효성"""

    with pytest.raises(ValueError, match="기준일"):
        audit_listings([_row(base_date="20261220")], "20261221")
    with pytest.raises(ValueError, match="매핑 상태"):
        audit_listings([_row(status="unrecognized")], "20261221")
