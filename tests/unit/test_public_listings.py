"""공공데이터 상장종목 파싱·정규화 테스트"""

import json

import pytest

from dart_agent.clients.public_data import (
    LISTINGS_URL, PublicDataAPIError, PublicDataClient, parse_public_listing_page,
)
from dart_agent.processing.listed_securities import normalize_public_rows, normalize_public_stock_code


def _row(code="005930", market="KOSPI", name="삼성전자"):
    return {
        "basDt": "20261221", "srtnCd": code, "isinCd": "KR7005930003",
        "mrktCtg": market, "itmsNm": name, "corpNm": name, "crno": "0000000000000",
    }


def _payload(rows, *, total=None, page=1, code="00"):
    return json.dumps({
        "response": {
            "header": {"resultCode": code, "resultMsg": "정상"},
            "body": {
                "totalCount": len(rows) if total is None else total,
                "pageNo": page,
                "items": {"item": rows},
            },
        },
    }, ensure_ascii=False).encode("utf-8")


def test_parse_page():
    """단일 행·다중 행 처리"""
    raw = _payload([_row()])
    parsed = parse_public_listing_page(raw, 1)
    assert parsed.total_count == 1
    assert parsed.rows[0]["srtnCd"] == "005930"
    payload = json.loads(raw)
    payload["response"]["body"]["items"]["item"] = _row()
    assert len(parse_public_listing_page(json.dumps(payload).encode(), 1).rows) == 1


def test_reject_bad_pages():
    """오류 응답·빈 페이지 차단"""
    invalid = [
        b"not json", b"{}", _payload([_row()], code="20"),
        _payload([], total=1), _payload([_row()], total=0),
        _payload([_row()], page=2),
    ]
    for raw in invalid:
        with pytest.raises(PublicDataAPIError):
            parse_public_listing_page(raw, 1)


def test_market_filter_and_code():
    """시장별 분류·영문 종목코드"""
    rows = [
        _row(), _row("0068Y0", "코스닥", "비엔케이제3호스팩"),
        _row("999999", "KONEX", "예시"),
    ]
    converted, skipped = normalize_public_rows(rows, "20261221", "a" * 64)
    assert {r["market"] for r in converted} == {"KOSPI", "KOSDAQ"}
    assert skipped == {"KONEX": 1}
    assert next(r for r in converted if r["stock_code"] == "0068Y0")["special_type_candidate"] == "SPAC_CANDIDATE"
    assert converted[0]["security_type"] == "UNKNOWN"
    assert converted[0]["source_corp_nm"] == "삼성전자"
    assert converted[0]["corporate_registration_no"] == "0000000000000"


def test_reject_wrong_date():
    """혼합 기준일 차단"""
    with pytest.raises(ValueError, match="기준일"):
        normalize_public_rows([{**_row(), "basDt": "20261220"}], "20261221", "a")


def test_reject_invalid_stock_code():
    """단축코드 형식 오류 차단"""
    with pytest.raises(ValueError):
        normalize_public_rows([_row("123")], "20261221", "a")


def test_auth_in_query(monkeypatch):
    """공공데이터포털 서비스키 쿼리 전달"""
    calls = []

    class FakeResponse:
        status_code = 200
        content = _payload([_row()])

    def fake_get(self, url, **kwargs):
        calls.append((url, kwargs))
        return FakeResponse()

    monkeypatch.setattr("requests.Session.get", fake_get)
    with PublicDataClient("sample-secret") as client:
        client.get_page("20261221", 1)
    assert calls[0][0] == LISTINGS_URL
    params = calls[0][1]["params"]
    assert params == {
        "serviceKey": "sample-secret", "resultType": "json", "basDt": "20261221",
        "pageNo": 1, "numOfRows": 1000,
    }
    assert "sample-secret" not in calls[0][0]


def test_error_does_not_include_key(monkeypatch):
    """예외 메시지에서 인증키 숨김"""
    import requests

    def broken_get(self, url, **kwargs):
        raise requests.ConnectionError("secret-test-key")

    monkeypatch.setattr("requests.Session.get", broken_get)
    with PublicDataClient("secret-test-key") as client:
        with pytest.raises(PublicDataAPIError) as info:
            client.get_page("20261221", 1)
    assert "secret-test-key" not in str(info.value)


def test_normalize_share_prefix_and_preserve_source():
    """주식 접두어 제거·원본 보존"""

    rows = [
        _row("A900110", "KOSDAQ", "예시외국기업"),
        _row("A0068Y0", "KOSDAQ", "예시스팩"),
        _row("005930", "KOSPI", "삼성전자"),
    ]
    converted, _ = normalize_public_rows(rows, "20261221", "a" * 64)
    assert [(r["stock_code"], r["source_stock_code"]) for r in converted] == [
        ("900110", "A900110"),
        ("0068Y0", "A0068Y0"),
        ("005930", "005930"),
    ]
    assert normalize_public_stock_code(" a005930 ") == "005930"
    assert normalize_public_stock_code("A12345") == "A12345"


@pytest.mark.parametrize("invalid", [
    "", "123", "A1234", "A1234567", "B005930", "J005930", "Q005930", "00593!",
])
def test_reject_unapproved_stock_code_forms(invalid):
    """미지원 종목코드 접두어 차단"""

    with pytest.raises(ValueError, match="단축코드 형식 오류"):
        normalize_public_stock_code(invalid)
