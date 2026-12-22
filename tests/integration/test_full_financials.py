"""전체 재무제표 수집·정제 테스트"""

import csv
import json

import pytest

from dart_agent.clients.opendart import DartAPIError, DartClient, DartLimitError, DartResponse
from dart_agent.ingestion.full_financials import _load_full_response, _save_full_financials
from dart_agent.processing.full_financials import normalize_full_financials


COMPANY = {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}


def _row(**changes):
    """전체 재무제표 모의 행"""

    row = {
        "corp_code": "00126380", "bsns_year": "2025", "reprt_code": "11011",
        "rcept_no": "20260310002820", "sj_div": "CF", "sj_nm": "현금흐름표",
        "account_id": "ifrs-full_CashFlowsFromUsedInOperatingActivities",
        "account_nm": "영업활동 현금흐름", "account_detail": "-",
        "thstrm_nm": "제57기", "thstrm_amount": "12,345",
        "frmtrm_nm": "제56기", "frmtrm_amount": "10,000",
        "ord": "1", "currency": "KRW",
    }
    row.update(changes)
    return row


def test_full_financials_keeps_cashflow_and_metadata():
    """현금흐름표·계정ID·기간·금액 보존"""

    staging, curated = normalize_full_financials([_row()], COMPANY, 2025, "11011", "CFS", "hash")
    assert len(staging) == len(curated) == 1
    row = curated[0]
    assert row["fs_div"] == "CFS"
    assert row["sj_div"] == "CF"
    assert row["account_id"] == "ifrs-full_CashFlowsFromUsedInOperatingActivities"
    assert row["account_detail"] == "-"
    assert row["thstrm_amount_raw"] == "12,345"
    assert row["thstrm_amount"] == "12345"
    assert row["thstrm_add_amount"] == ""
    assert row["quality_flags"] == ""


def test_full_financials_deduplicates_except_ord():
    """표시 순서만 다른 동일 행 통합"""

    first = _row()
    second = _row(ord="61")
    staging, curated = normalize_full_financials(
        [first, second], COMPANY, 2025, "11011", "CFS", "hash"
    )
    assert len(staging) == 2
    assert len(curated) == 1
    assert staging[1]["quality_flags"] == "duplicate_except_ord"
    assert staging[0]["row_sha256"] != staging[1]["row_sha256"]


def test_full_financials_preserves_distinct_account_details():
    """자본변동표 계정상세 차이 유지"""

    first = _row(sj_div="SCE", account_detail="지배기업 소유주")
    second = _row(sj_div="SCE", account_detail="비지배지분", ord="2")
    staging, curated = normalize_full_financials(
        [first, second], COMPANY, 2025, "11011", "CFS", "hash"
    )
    assert len(staging) == len(curated) == 2


def test_full_financials_separates_period_amounts():
    """분기 금액과 누적 금액 별도 보존"""

    row = _row(reprt_code="11013", thstrm_amount="100", thstrm_add_amount="350",
               frmtrm_q_amount="80")
    _, curated = normalize_full_financials([row], COMPANY, 2025, "11013", "OFS", "hash")
    assert curated[0]["thstrm_amount"] == "100"
    assert curated[0]["thstrm_add_amount"] == "350"
    assert curated[0]["frmtrm_q_amount"] == "80"
    assert curated[0]["fs_div"] == "OFS"


def test_full_financials_rejects_mismatched_request_fields():
    """기업·회계연도·보고서 불일치 격리"""

    rows = [_row(corp_code="99999999"), _row(bsns_year="2024"),
            _row(reprt_code="11014"), _row(fs_div="OFS")]
    staging, curated = normalize_full_financials(rows, COMPANY, 2025, "11011", "CFS", "hash")
    assert not curated
    assert "company_mismatch" in staging[0]["quality_flags"]
    assert "year_mismatch" in staging[1]["quality_flags"]
    assert "report_mismatch" in staging[2]["quality_flags"]
    assert "financial_basis_mismatch" in staging[3]["quality_flags"]


def test_full_financials_invalid_amount_and_missing_all():
    """비정상 금액·전체 금액 부재 격리"""

    invalid = _row(thstrm_amount="오류")
    empty = _row(ord="2", thstrm_amount="", frmtrm_amount="")
    staging, curated = normalize_full_financials([invalid, empty], COMPANY, 2025, "11011", "CFS", "hash")
    assert not curated
    assert "invalid_thstrm_amount" in staging[0]["quality_flags"]
    assert "missing_all_amounts" in staging[1]["quality_flags"]


def test_full_financial_api_request_parameters(monkeypatch):
    """연결·별도 구분을 API 요청에 전달"""

    client = DartClient("a" * 40)
    calls = []

    def fake_get(endpoint, params):
        calls.append((endpoint, params))
        return json.dumps({"status": "000", "list": [_row()]}).encode("utf-8")

    monkeypatch.setattr(client, "_get", fake_get)
    response = client.get_full_financials("00126380", 2025, "11011", "OFS")
    assert response.payload["status"] == "000"
    assert calls == [("fnlttSinglAcntAll.json", {
        "corp_code": "00126380", "bsns_year": "2025", "reprt_code": "11011", "fs_div": "OFS",
    })]
    client.close()


@pytest.mark.parametrize("status,exception", [("020", DartLimitError), ("100", DartAPIError)])
def test_full_financial_api_error_status(monkeypatch, status, exception):
    """호출 제한과 잘못된 요청 구분"""

    client = DartClient("a" * 40)
    monkeypatch.setattr(
        client, "_get", lambda endpoint, params: json.dumps({"status": status}).encode()
    )
    with pytest.raises(exception):
        client.get_full_financials("00126380", 2025, "11011", "CFS")
    client.close()


def test_full_financial_api_no_data(monkeypatch):
    """데이터 없음 응답은 정상 반환"""

    client = DartClient("a" * 40)
    monkeypatch.setattr(client, "_get", lambda endpoint, params: b'{"status":"013"}')
    response = client.get_full_financials("00126380", 2025, "11011", "OFS")
    assert response.payload["status"] == "013"
    client.close()


def test_full_financial_pipeline_files_and_manifest(tmp_path):
    """계층별 저장과 현금흐름표 집계"""

    data = {"status": "000", "list": [_row(), _row(ord="2")]}
    content = json.dumps(data, ensure_ascii=False).encode("utf-8")
    response = DartResponse(payload=data, raw_bytes=content)
    manifest = _save_full_financials(
        tmp_path, COMPANY, 2025, "11011", "CFS", response, "hash", "api"
    )
    assert manifest["raw_count"] == 2
    assert manifest["curated_count"] == 1
    assert manifest["statement_counts"] == {"CF": 1}
    assert manifest["quality_flags"] == {"duplicate_except_ord": 1}

    base = "full_financials/2025/11011/00126380/CFS.csv"
    with (tmp_path / "curated" / base).open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 1
    assert rows[0]["sj_div"] == "CF"
    assert rows[0]["account_id"] == "ifrs-full_CashFlowsFromUsedInOperatingActivities"
    assert (tmp_path / "manifests" / "full_financials/2025/11011/00126380/CFS.json").exists()


def test_full_financial_pipeline_no_data(tmp_path):
    """미제공 연결재무제표 별도 기록"""

    data = {"status": "013", "message": "조회된 데이터가 없습니다."}
    response = DartResponse(payload=data, raw_bytes=json.dumps(data).encode())
    manifest = _save_full_financials(
        tmp_path, COMPANY, 2025, "11011", "CFS", response, "hash", "api"
    )
    assert manifest["status"] == "no_data"
    assert manifest["curated_count"] == 0
    assert (tmp_path / "curated/full_financials/2025/11011/00126380/CFS.csv").exists()


def test_full_financial_cache_isolated_by_basis(tmp_path):
    """연결·별도 원본 캐시 분리"""

    class FakeClient:
        """API 호출 횟수 확인"""

        calls = []

        def get_full_financials(self, corp_code, year, report_code, financial_basis):
            self.calls.append(financial_basis)
            data = {"status": "000", "list": [_row()]}
            return DartResponse(payload=data, raw_bytes=json.dumps(data).encode())

    client = FakeClient()
    _, _, mode_first = _load_full_response(client, tmp_path, "00126380", 2025, "11011", "CFS", False)
    _, _, mode_second = _load_full_response(client, tmp_path, "00126380", 2025, "11011", "OFS", False)
    _, _, mode_third = _load_full_response(client, tmp_path, "00126380", 2025, "11011", "CFS", False)
    assert (mode_first, mode_second, mode_third) == ("api", "api", "cache")
    assert client.calls == ["CFS", "OFS"]
