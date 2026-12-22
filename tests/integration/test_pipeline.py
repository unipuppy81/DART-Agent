"""수집·저장 통합 테스트"""

import io
import json
import zipfile

from dart_agent.clients.opendart import DartResponse
from dart_agent.ingestion.major_accounts import _load_companies, _save_financials


class FakeDartClient:
    """모의 OpenDART 클라이언트"""

    def get_company_archive(self) -> bytes:
        """모의 기업 목록 ZIP 반환"""

        content = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<result><list><corp_code>00126380</corp_code><corp_name>Samsung</corp_name>'
            b'<stock_code>005930</stock_code><modify_date>20260101</modify_date>'
            b'</list></result>'
        )
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("CORPCODE.xml", content)
        return buffer.getvalue()


def test_offline_pipeline(tmp_path) -> None:
    """RAW·STAGING·CURATED 저장 확인"""

    companies = _load_companies(FakeDartClient(), tmp_path, refresh=False)
    assert len(companies) == 1
    assert (tmp_path / "curated" / "companies.csv").exists()
    assert len(list((tmp_path / "raw" / "company_codes").glob("*.zip"))) == 1

    payload = {
        "status": "000", "message": "정상", "list": [
            {
                "bsns_year": "2025", "reprt_code": "11011",
                "rcept_no": "20260312000001", "fs_div": "CFS", "sj_div": "IS",
                "account_nm": "매출액", "thstrm_amount": "1,200,000",
                "currency": "KRW", "ord": "1",
            }
        ],
    }
    response = DartResponse(payload=payload, raw_bytes=json.dumps(payload).encode())
    result = _save_financials(tmp_path, companies[0], 2025, response, "sample_hash", "cache")
    assert result["raw_count"] == 1
    assert result["curated_count"] == 1
    destination = tmp_path / "curated" / "financials" / "2025" / "11011" / "00126380.csv"
    assert destination.exists()
    assert "1200000" in destination.read_text(encoding="utf-8-sig")
    manifest = tmp_path / "manifests" / "financials" / "2025" / "11011" / "00126380.json"
    assert json.loads(manifest.read_text(encoding="utf-8"))["status"] == "ok"


def test_duplicate_manifest_and_saved_csv(tmp_path) -> None:
    """중복 제외 건수·원본 보존·정제 CSV 확인"""

    import csv

    company = {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}
    base = {
        "rcept_no": "20260310002820", "reprt_code": "11011", "bsns_year": "2025",
        "fs_div": "CFS", "sj_div": "IS", "account_nm": "당기순이익(손실)",
        "thstrm_amount": "45,206,805,000,000", "currency": "KRW",
    }
    payload = {
        "status": "000", "list": [{**base, "ord": "29"}, {**base, "ord": "61"}],
    }
    response = DartResponse(payload=payload, raw_bytes=json.dumps(payload).encode("utf-8"))
    manifest = _save_financials(tmp_path, company, 2025, response, "source_hash", "cache")
    assert manifest["raw_count"] == 2
    assert manifest["staging_count"] == 2
    assert manifest["curated_count"] == 1
    assert manifest["quality_flags"]["duplicate_except_ord"] == 1

    path = "financials/2025/11011/00126380.csv"
    with (tmp_path / "staging" / path).open(encoding="utf-8-sig", newline="") as file:
        staging_rows = list(csv.DictReader(file))
    with (tmp_path / "curated" / path).open(encoding="utf-8-sig", newline="") as file:
        curated_rows = list(csv.DictReader(file))
    assert len(staging_rows) == 2
    assert len(curated_rows) == 1
    assert staging_rows[1]["quality_flags"] == "duplicate_except_ord"
    assert curated_rows[0]["ord"] == "29"
