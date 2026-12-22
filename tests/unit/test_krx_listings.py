"""KRX 종목 정규화·연결 테스트"""

import json

import pytest

from dart_agent.clients.krx import KrxAPIError, parse_krx_response, validate_base_date
from dart_agent.processing.listings import map_companies, normalize_listings


def _krx_row(code: str, name: str, kind: str = "보통주") -> dict[str, str]:
    return {
        "ISU_CD": "KR7005930003", "ISU_SRT_CD": code,
        "ISU_NM": name, "ISU_ABBRV": name, "ISU_ENG_NM": "SAMPLE",
        "LIST_DD": "1975/06/11", "MKT_TP_NM": "KOSPI",
        "SECUGRP_NM": "주권", "SECT_TP_NM": "", "KIND_STKCERT_TP_NM": kind,
        "PARVAL": "100", "LIST_SHRS": "1,000",
    }


def _dart(code: str, corp: str, name: str) -> dict[str, str]:
    return {"stock_code": code, "corp_code": corp, "corp_name": name}


def test_krx_response_and_date():
    """정상 응답·기준일 검증"""
    raw = json.dumps({"OutBlock_1": [_krx_row("005930", "삼성전자")]}).encode()
    assert len(parse_krx_response(raw, "KOSPI").rows) == 1
    assert validate_base_date("20261221") == "20261221"
    for invalid in ("20260230", "2026-12-21", "20261301"):
        with pytest.raises(ValueError):
            validate_base_date(invalid)


def test_krx_empty_or_error_response_rejected():
    """결측·오류 응답 차단"""
    for raw in (b"<html>error</html>", b'{}', b'{"OutBlock_1": []}', b'{"OutBlock_1": [3]}'):
        with pytest.raises(KrxAPIError):
            parse_krx_response(raw, "KOSPI")


def test_alphanumeric_code_and_spac_hint():
    """영문 종목코드·스팩 후보 처리"""
    records = normalize_listings(
        [_krx_row("0068Y0", "비엔케이제3호스팩")], "KOSDAQ", "20261221", "a" * 64
    )
    assert records[0]["stock_code"] == "0068Y0"
    assert records[0]["security_type"] == "COMMON"
    assert records[0]["special_type_candidate"] == "SPAC_CANDIDATE"


def test_pref_and_reit_classification():
    """우선주·리츠 표시"""
    rows = [
        _krx_row("005935", "삼성전자우", "우선주"),
        {**_krx_row("123456", "예시리츠"), "SECUGRP_NM": "부동산투자회사"},
    ]
    result = normalize_listings(rows, "KOSPI", "20261221", "a" * 64)
    by_code = {item["stock_code"]: item for item in result}
    assert by_code["005935"]["security_type"] == "PREFERRED"
    assert by_code["123456"]["special_type_candidate"] == "REIT"


def test_unambiguous_match_and_name_review():
    """일치·기업명 검토 구분"""
    rows = normalize_listings(
        [_krx_row("005930", "삼성전자"), _krx_row("000660", "다른기업")],
        "KOSPI", "20261221", "x" * 64,
    )
    links, verified, stats = map_companies(rows, [
        _dart("005930", "00126380", "삼성전자"),
        _dart("000660", "00164779", "SK하이닉스"),
    ])
    assert stats["matched"] == 1
    assert stats["review_name"] == 1
    assert len(verified) == 1
    assert {row["match_status"] for row in links} == {"matched", "review_name"}


def test_duplicate_stock_code_and_unmatched():
    """KRX 코드 충돌·DART 중복·미연결 처리"""
    rows = [
        *normalize_listings([_krx_row("005930", "삼성전자")], "KOSPI", "20261221", "a" * 64),
        *normalize_listings([_krx_row("005930", "삼성전자"), _krx_row("012345", "예시기업")],
                            "KOSDAQ", "20261221", "b" * 64),
        *normalize_listings([_krx_row("111111", "중복회사")], "KOSPI", "20261221", "a" * 64),
    ]
    _, verified, stats = map_companies(rows, [
        _dart("005930", "00126380", "삼성전자"),
        _dart("111111", "00000001", "중복회사"),
        _dart("111111", "00000002", "중복회사"),
    ])
    assert len(verified) == 0
    assert stats["duplicate_krx_code"] == 2
    assert stats["ambiguous_dart_code"] == 1
    assert stats["unmatched_dart"] == 1


def test_invalid_stock_code_fails():
    """잘못된 단축코드 차단"""
    with pytest.raises(ValueError):
        normalize_listings([_krx_row("A123", "예시")], "KOSPI", "20261221", "x")
