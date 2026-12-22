"""전체 재무제표 수집 이후 표준화·검증 통합 테스트"""

import json

from dart_agent.clients.opendart import DartResponse
from dart_agent.financial.account_mapping import METRIC_RULES
from dart_agent.financial.batch_quality import process_quality_batch
from dart_agent.ingestion.batch_full_financials import collect_batch, run
from dart_agent.storage.files import write_csv, write_json


BASE_DATE = "20261221"
YEAR = 2025
REPORT = "11011"
QUEUE_COLUMNS = (
    "base_date", "corp_code", "corp_name", "market", "stock_code",
    "company_status", "source_sha256",
)


def _queue(tmp_path, count=2):
    """검증용 수집 대상 목록"""

    data = tmp_path / "data"
    rows = [
        {
            "base_date": BASE_DATE, "corp_code": f"{i:08d}",
            "corp_name": f"검증기업{i}", "market": "KOSPI",
            "stock_code": f"{i:06d}", "company_status": "READY_PROVISIONAL",
            "source_sha256": "a" * 64,
        }
        for i in range(1, count + 1)
    ]
    folder = data / "manifests" / "listings" / BASE_DATE / "selection"
    write_csv(folder / "company_collection_queue.csv", QUEUE_COLUMNS, rows)
    write_json(folder / "selection_summary.json", {
        "base_date": BASE_DATE, "queue_count": count, "queue_includes_provisional": True,
    })
    return data, rows


class FakeClient:
    """실제 API를 호출하지 않는 재무제표 응답"""

    def __init__(self, *, no_data=False, invalid_balance=False):
        self.calls = []
        self.no_data = no_data
        self.invalid_balance = invalid_balance

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def get_full_financials(self, corp_code, year, report_code, basis):
        self.calls.append((corp_code, basis))
        if self.no_data and basis == "CFS":
            response = {"status": "013", "message": "조회 자료 없음"}
        else:
            amounts = {
                "revenue": "1000", "operating_profit": "100", "net_income": "80",
                "total_assets": "1000", "total_liabilities": "400", "total_equity": "600",
                "operating_cash_flow": "130", "investing_cash_flow": "-40",
                "financing_cash_flow": "-20",
            }
            if self.invalid_balance:
                amounts["total_equity"] = "500"
            rows = []
            for i, rule in enumerate(METRIC_RULES):
                rows.append({
                    "corp_code": corp_code, "bsns_year": str(year), "reprt_code": report_code,
                    "rcept_no": "20260310002820", "fs_div": basis,
                    "sj_div": rule.statement_types[0],
                    "account_id": rule.account_ids[0], "account_nm": rule.account_names[0],
                    "account_detail": "-", "thstrm_nm": "제 57 기",
                    "thstrm_amount": amounts[rule.code], "currency": "KRW", "ord": str(i),
                })
            response = {"status": "000", "list": rows}
        return DartResponse(payload=response, raw_bytes=json.dumps(response, ensure_ascii=False).encode())


def _ingest(data, client, max_companies=2):
    """기존 배치 수집 재현"""

    return collect_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS", "OFS"),
        max_companies=max_companies, max_api_calls=10, delay_seconds=0,
        execute=True, client=client,
    )


def _quality(data, **kwargs):
    """검증 배치 공통 인자"""

    return process_quality_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS", "OFS"),
        max_companies=2, execute=True, **kwargs,
    )


def test_quality_backfill_and_resume_without_api(tmp_path):
    """기수집 데이터 검증 및 재실행 중복 처리 방지"""

    data, rows = _queue(tmp_path)
    client = FakeClient()
    collection = _ingest(data, client)
    assert collection["pending_after"] == 0
    assert len(client.calls) == 4
    first_raw = data / "raw" / "full_financials" / str(YEAR) / REPORT / rows[0]["corp_code"] / "CFS"
    raw_files = list(first_raw.glob("*.json"))
    before = raw_files[0].read_bytes()

    verified = _quality(data)
    assert verified["counts"] == {"quality_pass": 4}
    assert raw_files[0].read_bytes() == before
    report = json.loads((data / "manifests" / "financial_validation" / str(YEAR) / REPORT
                         / rows[0]["corp_code"] / "CFS.json").read_text(encoding="utf-8"))
    assert report["status"] == "pass"
    assert report["standardized_count"] == 9
    assert report["balance_sheet"]["status"] == "matched"
    assert report["published"] is True

    again = _quality(data)
    assert again["counts"] == {}
    assert len(client.calls) == 4


def test_quality_failure_does_not_publish(tmp_path):
    """재무 합계 불일치 시 분석용 파일 게시 차단"""

    data, rows = _queue(tmp_path, count=1)
    client = FakeClient(invalid_balance=True)
    _ingest(data, client)
    result = _quality(data)
    assert result["counts"] == {"quality_failed": 2}
    report = data / "manifests" / "financial_validation" / str(YEAR) / REPORT / rows[0]["corp_code"] / "CFS.json"
    verification = json.loads(report.read_text(encoding="utf-8"))
    assert verification["status"] == "fail"
    assert any(item["code"] == "balance_sheet_mismatch" for item in verification["issues"])
    std = data / "curated" / "standardized_financials" / str(YEAR) / REPORT / rows[0]["corp_code"] / "CFS.csv"
    assert not std.exists()
    assert _quality(data)["counts"]["previously_failed"] == 2
    assert _quality(data, retry_failed=True)["counts"]["quality_failed"] == 2
    assert len(client.calls) == 2


def test_no_data_skips_standardization(tmp_path):
    """연결자료 없음은 별도재무제표 검증과 구분"""

    data, rows = _queue(tmp_path, count=1)
    client = FakeClient(no_data=True)
    _ingest(data, client)
    result = _quality(data)
    assert result["counts"] == {"quality_no_data": 1, "quality_pass": 1}
    report = data / "manifests" / "financial_validation" / str(YEAR) / REPORT / rows[0]["corp_code"] / "CFS.json"
    assert json.loads(report.read_text(encoding="utf-8"))["status"] == "no_data"
    assert _quality(data)["counts"] == {}


def test_quality_preview_is_read_only(tmp_path):
    """미리보기는 표준화 파일을 만들지 않음"""

    data, rows = _queue(tmp_path, count=1)
    _ingest(data, FakeClient())
    result = process_quality_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS", "OFS"),
        max_companies=1, execute=False,
    )
    assert result["counts"] == {"preview_tasks": 2}
    assert not (data / "manifests" / "financial_validation").exists()
    assert not (data / "curated" / "standardized_financials").exists()


def test_prefer_new_batch_tasks(tmp_path):
    """이번 수집 기업을 이전 미검증 기업보다 먼저 처리"""

    data, rows = _queue(tmp_path, count=2)
    client = FakeClient()
    _ingest(data, client)
    result = process_quality_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS", "OFS"),
        max_companies=1,
        preferred_tasks=[(rows[1]["corp_code"], "CFS"), (rows[1]["corp_code"], "OFS")],
        execute=True,
    )
    assert result["counts"] == {"quality_pass": 2}
    assert (data / "curated" / "standardized_financials" / str(YEAR) / REPORT
            / rows[1]["corp_code"] / "CFS.csv").exists()
    assert not (data / "curated" / "standardized_financials" / str(YEAR) / REPORT
                / rows[0]["corp_code"] / "CFS.csv").exists()


def test_batch_cli_runs_quality_automatically(tmp_path, monkeypatch):
    """기존 배치 수집 명령어에서 표준화·검증 자동 실행"""

    data, rows = _queue(tmp_path, count=1)
    client = FakeClient()
    import dart_agent.ingestion.batch_full_financials as module
    monkeypatch.setattr(module, "DartClient", lambda _key: client)
    monkeypatch.setenv("DART_API_KEY", "dummy")
    code = run([
        "--data-dir", str(data), "--as-of", BASE_DATE, "--year", str(YEAR),
        "--max-companies", "1", "--max-api-calls", "2", "--delay-seconds", "0", "--execute",
    ])
    assert code == 0
    assert len(client.calls) == 2
    assert (data / "curated" / "standardized_financials" / str(YEAR) / REPORT
            / rows[0]["corp_code"] / "OFS.csv").is_file()

    code = run([
        "--data-dir", str(data), "--as-of", BASE_DATE, "--year", str(YEAR),
        "--max-companies", "1", "--max-api-calls", "2", "--delay-seconds", "0", "--execute",
    ])
    assert code == 0
    assert len(client.calls) == 2


def test_revalidate_if_source_csv_changes(tmp_path):
    """원본 정제 CSV의 변경을 감지해 품질검사 다시 수행"""

    data, rows = _queue(tmp_path, count=1)
    _ingest(data, FakeClient())
    assert _quality(data)["counts"] == {"quality_pass": 2}
    full = data / "curated" / "full_financials" / str(YEAR) / REPORT / rows[0]["corp_code"] / "CFS.csv"
    full.write_bytes(full.read_bytes() + b"\n")
    result = _quality(data)
    assert result["counts"] == {"quality_pass": 1}


def test_quality_blocks_modified_financial_values(tmp_path):
    """원본 JSON과 다른 수치를 분석용으로 게시하지 않음"""

    import csv
    from dart_agent.processing.full_financials import FULL_FINANCIAL_COLUMNS

    data, rows = _queue(tmp_path, count=1)
    _ingest(data, FakeClient())
    full = data / "curated" / "full_financials" / str(YEAR) / REPORT / rows[0]["corp_code"] / "CFS.csv"
    with full.open(encoding="utf-8-sig", newline="") as handle:
        edited = list(csv.DictReader(handle))
    edited[0]["thstrm_amount"] = "123456"
    write_csv(full, FULL_FINANCIAL_COLUMNS, edited)

    result = _quality(data)
    assert result["counts"] == {"quality_failed": 1, "quality_pass": 1}
    validation = data / "manifests" / "financial_validation" / str(YEAR) / REPORT / rows[0]["corp_code"] / "CFS.json"
    report = json.loads(validation.read_text(encoding="utf-8"))
    assert report["issues"][0]["code"] == "pipeline_error"
    assert "원본 재정규화" in report["issues"][0]["detail"]
    assert not (data / "curated" / "standardized_financials" / str(YEAR) / REPORT / rows[0]["corp_code"] / "CFS.csv").exists()


def test_quality_detects_raw_file_corruption(tmp_path):
    """원본 JSON 파일이 훼손되면 품질검사 실패"""

    data, rows = _queue(tmp_path, count=1)
    _ingest(data, FakeClient())
    raw_folder = data / "raw" / "full_financials" / str(YEAR) / REPORT / rows[0]["corp_code"] / "CFS"
    raw_file = next(raw_folder.glob("*.json"))
    raw_file.write_bytes(raw_file.read_bytes() + b"bad")
    result = _quality(data)
    assert result["counts"] == {"quality_failed": 1, "quality_pass": 1}
    validation = data / "manifests" / "financial_validation" / str(YEAR) / REPORT / rows[0]["corp_code"] / "CFS.json"
    report = json.loads(validation.read_text(encoding="utf-8"))
    assert "해시 불일치" in report["issues"][0]["detail"]
