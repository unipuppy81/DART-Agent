"""공공데이터 상장기업 매핑 통합 테스트"""

import csv
import json

import pytest

from dart_agent.clients.public_data import PublicDataAPIError, PublicDataClient, PublicListingPage
from dart_agent.ingestion.public_listings import collect, run
from dart_agent.storage.files import write_csv


def _row(code, name, market):
    return {
        "basDt": "20261221", "srtnCd": code, "mrktCtg": market,
        "itmsNm": name, "corpNm": name, "isinCd": f"KR7{code}0000", "crno": "1234567890123",
    }


ROWS = [
    _row("005930", "삼성전자", "KOSPI"),
    _row("0068Y0", "비엔케이제3호스팩", "KOSDAQ"),
    _row("999999", "코넥스예시", "KONEX"),
]


def _raw(rows, page=1, total=None):
    return json.dumps({
        "response": {"header": {"resultCode": "00", "resultMsg": "정상"},
                     "body": {"pageNo": page, "totalCount": total or len(rows),
                              "items": {"item": rows}}}
    }, ensure_ascii=False).encode("utf-8")


def _setup(tmp_path):
    data = tmp_path / "data"
    write_csv(data / "curated" / "companies.csv", ("corp_code", "corp_name", "stock_code"), [
        {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"},
        {"corp_code": "01933981", "corp_name": "비엔케이제3호스팩", "stock_code": "0068Y0"},
    ])
    return data


def _cache(data, content, page=1):
    path = data / "raw" / "public_data" / "listings" / "20261221" / f"page_{page:04d}" / "old.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def test_cache_collect_and_preserve_financials(tmp_path):
    """캐시 수집·재무 CSV 보존"""
    data = _setup(tmp_path)
    financial = data / "curated" / "financials" / "2025" / "sample.csv"
    financial.parent.mkdir(parents=True)
    financial.write_text("unchanged", encoding="utf-8")
    _cache(data, _raw(ROWS))

    report = collect(data, "20261221")
    assert report["match_status_counts"]["matched"] == 2
    assert report["verified_company_count"] == 2
    assert report["skipped_market_counts"] == {"KONEX": 1}
    assert report["market_row_counts"] == {"KOSDAQ": 1, "KOSPI": 1}
    assert financial.read_text(encoding="utf-8") == "unchanged"
    folder = data / "curated" / "listings" / "20261221"
    with (folder / "verified_companies.csv").open(encoding="utf-8-sig", newline="") as f:
        records = list(csv.DictReader(f))
    assert len(records) == 2
    assert all(row["security_type"] == "UNKNOWN" for row in records)
    assert run(["--as-of", "20261221", "--data-dir", str(data)]) == 0


def test_without_key_cannot_fetch(tmp_path):
    """인증키 없는 신규 수집 중단"""
    data = _setup(tmp_path)
    with pytest.raises(ValueError, match="DATA_GO_KR_API_KEY"):
        collect(data, "20261221")
    assert not (data / "curated" / "listings").exists()


def test_missing_market_no_publish(tmp_path):
    """시장 누락 시 게시 차단"""
    data = _setup(tmp_path)
    _cache(data, _raw([ROWS[0]]))
    with pytest.raises(ValueError, match="KOSPI·KOSDAQ"):
        collect(data, "20261221")
    assert not (data / "curated" / "listings").exists()


def test_live_client_mock(tmp_path, monkeypatch):
    """API 호출·RAW 저장"""
    data = _setup(tmp_path)
    called = []

    def fake_get(self, date, page, size):
        called.append((date, page, size))
        raw = _raw(ROWS)
        return PublicListingPage(page, 3, ROWS, raw)

    monkeypatch.setattr(PublicDataClient, "get_page", fake_get)
    report = collect(data, "20261221", api_key="dummy-key")
    assert called == [("20261221", 1, 1000)]
    assert report["page_sources"][0]["retrieval_mode"] == "api"
    assert len(list((data / "raw" / "public_data" / "listings" / "20261221" / "page_0001").glob("*.json"))) == 1


def test_page_count_inconsistency_no_publish(tmp_path):
    """누락 페이지·건수 불일치 차단"""
    data = _setup(tmp_path)
    _cache(data, _raw(ROWS, total=4))
    with pytest.raises(PublicDataAPIError, match="불일치"):
        collect(data, "20261221")
    assert not (data / "curated" / "listings").exists()


def test_wrong_date_no_publish(tmp_path):
    """서로 다른 기준일 혼합 차단"""
    data = _setup(tmp_path)
    _cache(data, _raw([{**ROWS[0], "basDt": "20261220"}, ROWS[1]]))
    with pytest.raises(ValueError, match="기준일"):
        collect(data, "20261221")
    assert not (data / "curated" / "listings").exists()


def test_prefixed_stock_code_matches_dart(tmp_path):
    """주식 접두어가 있는 종목의 DART 연결"""

    data = _setup(tmp_path)
    rows = [
        _row("A005930", "삼성전자", "KOSPI"),
        _row("A0068Y0", "비엔케이제3호스팩", "KOSDAQ"),
    ]
    _cache(data, _raw(rows))
    report = collect(data, "20261221")
    assert report["verified_company_count"] == 2
    path = data / "curated" / "listings" / "20261221" / "verified_companies.csv"
    with path.open(encoding="utf-8-sig", newline="") as file:
        result = list(csv.DictReader(file))
    assert {row["stock_code"] for row in result} == {"005930", "0068Y0"}
    assert {row["source_stock_code"] for row in result} == {"A005930", "A0068Y0"}
    assert {row["corp_code"] for row in result} == {"00126380", "01933981"}


def test_canonical_duplicate_detected_after_prefix_removal(tmp_path):
    """접두어 정규화 후 종목코드 충돌 검출"""

    data = _setup(tmp_path)
    _cache(data, _raw([
        _row("005930", "삼성전자", "KOSPI"),
        _row("A005930", "삼성전자", "KOSPI"),
        _row("A0068Y0", "비엔케이제3호스팩", "KOSDAQ"),
    ]))
    report = collect(data, "20261221")
    assert report["match_status_counts"]["duplicate_krx_code"] == 2
    assert report["verified_company_count"] == 1
