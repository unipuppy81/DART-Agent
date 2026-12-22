"""KRX 종목 마스터 파일 생성 테스트"""

import csv
import json

import pytest

from dart_agent.clients.krx import KrxAPIError, KrxClient, KrxResponse
from dart_agent.ingestion.listings import collect, run
from dart_agent.processing.listings import LINK_COLUMNS
from dart_agent.storage.files import write_csv


def _response(market: str) -> bytes:
    code, name = ("005930", "삼성전자") if market == "KOSPI" else ("0068Y0", "비엔케이제3호스팩")
    row = {
        "ISU_CD": f"KR7{code}0000", "ISU_SRT_CD": code,
        "ISU_NM": name, "ISU_ABBRV": name, "ISU_ENG_NM": "SAMPLE",
        "LIST_DD": "2024/01/01", "MKT_TP_NM": market,
        "SECUGRP_NM": "주권", "SECT_TP_NM": "", "KIND_STKCERT_TP_NM": "보통주",
        "PARVAL": "100", "LIST_SHRS": "1,000",
    }
    return json.dumps({"OutBlock_1": [row]}, ensure_ascii=False).encode("utf-8")


def _setup(tmp_path):
    data = tmp_path / "data"
    write_csv(data / "curated" / "companies.csv", ("corp_code", "corp_name", "stock_code"), [
        {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"},
        {"corp_code": "01933981", "corp_name": "비엔케이제3호스팩", "stock_code": "0068Y0"},
    ])
    return data


def _csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def test_collect_cache_no_key_and_preserve_financials(tmp_path):
    """캐시만 사용·기존 재무 파일 보존"""
    data = _setup(tmp_path)
    financial = data / "curated" / "full_financials" / "2025" / "11011" / "00126380" / "CFS.csv"
    financial.parent.mkdir(parents=True)
    financial.write_text("before", encoding="utf-8")
    for market in ("KOSPI", "KOSDAQ"):
        target = data / "raw" / "krx" / "listings" / "20261221" / market / "cache.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_response(market))
    report = collect(data, "20261221")
    assert report["match_status_counts"]["matched"] == 2
    assert report["verified_company_count"] == 2
    folder = data / "curated" / "listings" / "20261221"
    assert len(_csv_rows(folder / "securities.csv")) == 2
    assert len(_csv_rows(folder / "company_links.csv")) == 2
    assert len(_csv_rows(folder / "verified_companies.csv")) == 2
    assert set(_csv_rows(folder / "company_links.csv")[0]) == set(LINK_COLUMNS)
    assert financial.read_text(encoding="utf-8") == "before"
    assert run(["--as-of", "20261221", "--data-dir", str(data)]) == 0


def test_collect_without_key_and_cache_fails_without_output(tmp_path):
    """인증키·캐시 부재 시 게시 중단"""
    data = _setup(tmp_path)
    with pytest.raises(ValueError, match="KRX_API_KEY"):
        collect(data, "20261221")
    assert not (data / "curated" / "listings").exists()


def test_one_invalid_market_does_not_publish(tmp_path):
    """시장 중 하나 오류면 게시 중단"""
    data = _setup(tmp_path)
    for market in ("KOSPI", "KOSDAQ"):
        target = data / "raw" / "krx" / "listings" / "20261221" / market / "cache.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_response(market) if market == "KOSPI" else b'{"OutBlock_1": []}')
    with pytest.raises(KrxAPIError):
        collect(data, "20261221")
    assert not (data / "curated" / "listings").exists()


def test_collect_live_client_mock(tmp_path, monkeypatch):
    """실제 API 없이 두 시장 호출 검증"""
    data = _setup(tmp_path)
    received = []

    def fake_get(self, market, base_date):
        received.append((market, base_date))
        content = _response(market)
        return KrxResponse(rows=json.loads(content)["OutBlock_1"], raw_bytes=content)

    monkeypatch.setattr(KrxClient, "get_listings", fake_get)
    report = collect(data, "20261221", api_key="fake-krx-key")
    assert received == [("KOSPI", "20261221"), ("KOSDAQ", "20261221")]
    assert report["market_sources"]["KOSPI"]["retrieval_mode"] == "api"
    assert len(list((data / "raw" / "krx" / "listings" / "20261221" / "KOSPI").glob("*.json"))) == 1


def test_client_auth_header_not_query(monkeypatch):
    """인증키 헤더 전송 확인"""
    calls = []
    class FakeResult:
        status_code = 200
        content = _response("KOSPI")

    def fake_http_get(self, url, **kwargs):
        calls.append((url, kwargs))
        return FakeResult()

    monkeypatch.setattr("requests.Session.get", fake_http_get)
    with KrxClient("test-secret") as client:
        assert client.get_listings("KOSPI", "20261221").rows
    assert calls[0][1]["headers"]["AUTH_KEY"] == "test-secret"
    assert calls[0][1]["params"] == {"basDd": "20261221"}
    assert "test-secret" not in calls[0][0]
