"""전체 재무제표 배치 실행 통합 테스트"""

import csv
import json

import pytest

from dart_agent.clients.opendart import DartAPIError, DartLimitError, DartResponse
from dart_agent.ingestion.batch_full_financials import collect_batch, load_collection_queue, run
from dart_agent.storage.files import write_csv, write_json


BASE_DATE = "20261221"
YEAR = 2025
REPORT = "11011"
COLUMNS = (
    "base_date", "corp_code", "corp_name", "market", "stock_code",
    "company_status", "source_sha256",
)


def _make_queue(tmp_path, *, count=3, include_provisional=True, overrides=None):
    """검증용 기업 수집 대기열 생성"""

    data = tmp_path / "data"
    folder = data / "manifests" / "listings" / BASE_DATE / "selection"
    rows = [
        {
            "base_date": BASE_DATE, "corp_code": f"{index + 1:08d}",
            "corp_name": f"테스트기업{index + 1}", "market": "KOSPI",
            "stock_code": f"{index + 1:06d}", "company_status": "READY_PROVISIONAL",
            "source_sha256": "a" * 64,
        }
        for index in range(count)
    ]
    for index, change in (overrides or {}).items():
        rows[index].update(change)
    write_csv(folder / "company_collection_queue.csv", COLUMNS, rows)
    write_json(folder / "selection_summary.json", {
        "base_date": BASE_DATE, "queue_count": count,
        "queue_includes_provisional": include_provisional,
    })
    return data, rows


def _response(corp_code, year=YEAR):
    """전체 재무제표 정상 응답"""

    payload = {
        "status": "000", "message": "정상",
        "list": [{
            "corp_code": corp_code, "bsns_year": str(year), "reprt_code": REPORT,
            "rcept_no": "20260310002820", "sj_div": "BS", "sj_nm": "재무상태표",
            "account_id": "ifrs-full_Assets", "account_nm": "자산총계",
            "account_detail": "-", "thstrm_amount": "1,000", "frmtrm_amount": "900",
            "ord": "1", "currency": "KRW",
        }],
    }
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return DartResponse(payload=payload, raw_bytes=raw)


class FakeClient:
    """호출 이력·실패 조건을 가진 OpenDART 모의 클라이언트"""

    def __init__(self, fail_once=None, status=None):
        self.calls = []
        self.fail_once = set(fail_once or [])
        self.status = status

    def get_full_financials(self, corp_code, year, report_code, basis):
        key = (corp_code, basis)
        self.calls.append(key)
        if key in self.fail_once:
            self.fail_once.remove(key)
            raise DartAPIError("일시적인 요청 오류")
        if self.status == "020":
            raise DartLimitError("OpenDART 요청 제한 020")
        if self.status == "013":
            payload = {"status": "013", "message": "조회 자료 없음"}
            return DartResponse(payload=payload, raw_bytes=json.dumps(payload).encode())
        return _response(corp_code, year)


def _collect(data, client=None, **kwargs):
    """기본 배치 실행 조건"""

    return collect_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS", "OFS"),
        max_companies=20, max_api_calls=40, delay_seconds=0,
        execute=client is not None, client=client, **kwargs,
    )


def test_preview_no_api_no_outputs(tmp_path):
    """미리보기에서 API 요청·상태 파일 생성 방지"""

    data, _ = _make_queue(tmp_path)
    result = _collect(data)
    assert result["mode"] == "PREVIEW"
    assert result["counts"]["preview_tasks"] == 6
    assert result["counts"]["api_calls"] == 6
    assert result["pending_after"] == 6
    assert not (data / "manifests" / "batch_full_financials").exists()
    assert not (data / "raw").exists()


def test_queue_rejects_unapproved_status(tmp_path):
    """보류 기업 수집 대기열 혼입 차단"""

    data, _ = _make_queue(tmp_path, overrides={0: {"company_status": "HOLD_SPECIAL"}})
    with pytest.raises(ValueError, match="보류·제외"):
        load_collection_queue(data, BASE_DATE)


def test_queue_requires_explicit_provisional_flag(tmp_path):
    """잠정 기업 수집 허용 여부 검사"""

    data, _ = _make_queue(tmp_path, include_provisional=False)
    with pytest.raises(ValueError, match="include-provisional"):
        load_collection_queue(data, BASE_DATE)


def test_queue_rejects_duplicate_company(tmp_path):
    """동일 기업 중복 수집 방지"""

    data, _ = _make_queue(tmp_path, overrides={1: {"corp_code": "00000001"}})
    with pytest.raises(ValueError, match="동일 기업 중복"):
        load_collection_queue(data, BASE_DATE)


def test_queue_rejects_count_mismatch(tmp_path):
    """선정 보고서와 수집 대기열 건수 검증"""

    data, _ = _make_queue(tmp_path)
    folder = data / "manifests" / "listings" / BASE_DATE / "selection"
    write_json(folder / "selection_summary.json", {
        "base_date": BASE_DATE, "queue_count": 2, "queue_includes_provisional": True,
    })
    with pytest.raises(ValueError, match="건수"):
        load_collection_queue(data, BASE_DATE)


def test_successful_batch_and_resume(tmp_path):
    """기존 결과를 건너뛰고 다음 기업으로 이어받기"""

    data, rows = _make_queue(tmp_path)
    client = FakeClient()
    first = collect_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS", "OFS"),
        max_companies=1, max_api_calls=2, delay_seconds=0,
        execute=True, client=client,
    )
    assert first["counts"]["success"] == 2
    assert first["pending_after"] == 4
    assert len(client.calls) == 2
    assert first["stop_reason"] == "COMPANY_BUDGET"
    next_run = _collect(data, client)
    assert next_run["pending_after"] == 0
    assert len(client.calls) == 6
    assert next_run["counts"]["api_calls"] == 4
    assert len(list((data / "manifests" / "batch_full_financials" / BASE_DATE / str(YEAR) / REPORT / "runs").glob("*.json"))) == 2
    last = _collect(data, client)
    assert last["counts"] == {}
    assert last["pending_before"] == 0
    assert len(client.calls) == 6
    for row in rows:
        for basis in ("CFS", "OFS"):
            folder = data / "curated" / "full_financials" / str(YEAR) / REPORT / row["corp_code"]
            assert (folder / f"{basis}.csv").exists()


def test_api_budget_limits_requests(tmp_path):
    """신규 API 요청 횟수 상한 적용"""

    data, _ = _make_queue(tmp_path)
    client = FakeClient()
    result = collect_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS", "OFS"),
        max_companies=20, max_api_calls=1, delay_seconds=0,
        execute=True, client=client,
    )
    assert len(client.calls) == 1
    assert result["stop_reason"] == "API_BUDGET"
    assert result["pending_after"] == 5


def test_error_recorded_and_retried(tmp_path):
    """실패 체크포인트 기록과 다음 실행 재시도"""

    data, rows = _make_queue(tmp_path, count=1)
    first_cfs = (rows[0]["corp_code"], "CFS")
    client = FakeClient(fail_once=[first_cfs])
    first = _collect(data, client)
    assert first["counts"]["failed"] == 1
    assert first["pending_after"] == 1
    task = data / "manifests" / "batch_full_financials" / BASE_DATE / str(YEAR) / REPORT / "tasks" / rows[0]["corp_code"] / "CFS.json"
    assert json.loads(task.read_text(encoding="utf-8"))["status"] == "FAILED"
    again = _collect(data, client)
    assert again["counts"]["success"] == 1
    assert again["pending_after"] == 0
    assert len(client.calls) == 3


def test_failed_retry_exhaustion(tmp_path):
    """실패 누적 한도 초과 시 재요청 차단"""

    data, _ = _make_queue(tmp_path, count=1)
    client = FakeClient(fail_once=[("00000001", "CFS")])
    first = collect_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS",),
        max_companies=1, max_api_calls=2, delay_seconds=0,
        max_attempts=1, execute=True, client=client,
    )
    assert first["counts"]["failed"] == 1
    again = collect_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS",),
        max_companies=1, max_api_calls=2, delay_seconds=0,
        max_attempts=1, execute=True, client=client,
    )
    assert again["counts"]["retry_exhausted"] == 1
    assert len(client.calls) == 1
    retry = collect_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS",),
        max_companies=1, max_api_calls=2, delay_seconds=0,
        max_attempts=1, retry_failed=True, execute=True, client=client,
    )
    assert retry["counts"]["success"] == 1


def test_rate_limit_stops_immediately(tmp_path):
    """OpenDART 020에서 즉시 중단하고 재개 상태 보존"""

    data, rows = _make_queue(tmp_path)
    client = FakeClient(status="020")
    result = _collect(data, client)
    assert result["stop_reason"] == "RATE_LIMIT"
    assert result["counts"]["rate_limit_stops"] == 1
    assert len(client.calls) == 1
    assert result["pending_after"] == 6
    task = data / "manifests" / "batch_full_financials" / BASE_DATE / str(YEAR) / REPORT / "tasks" / rows[0]["corp_code"] / "CFS.json"
    assert json.loads(task.read_text(encoding="utf-8"))["status"] == "LIMIT_STOP"


def test_no_data_is_completed_and_skipped(tmp_path):
    """OpenDART 013은 실패가 아니라 자료 없음"""

    data, _ = _make_queue(tmp_path, count=1)
    client = FakeClient(status="013")
    first = _collect(data, client)
    assert first["counts"]["no_data"] == 2
    assert first["pending_after"] == 0
    again = _collect(data, client)
    assert again["pending_before"] == 0
    assert len(client.calls) == 2


def test_preview_cli_without_api_key(tmp_path, capsys):
    """인증키 없이 수집 미리보기 가능"""

    data, _ = _make_queue(tmp_path)
    assert run(["--data-dir", str(data), "--as-of", BASE_DATE, "--year", str(YEAR)]) == 0
    assert "미리보기" in capsys.readouterr().out


def test_api_limit_resume_next_run(tmp_path):
    """호출 제한 해제 후 미완료 작업만 재수집"""

    data, _ = _make_queue(tmp_path, count=1)
    limited = FakeClient(status="020")
    result = _collect(data, limited)
    assert result["stop_reason"] == "RATE_LIMIT"
    client = FakeClient()
    resumed = _collect(data, client)
    assert resumed["pending_after"] == 0
    assert len(client.calls) == 2


def test_reject_invalid_source_hash(tmp_path):
    """출처 해시 오류가 있는 수집 대기열 거부"""

    data, _ = _make_queue(tmp_path, overrides={0: {"source_sha256": "a" * 64 + ",invalid"}})
    with pytest.raises(ValueError, match="출처 해시"):
        load_collection_queue(data, BASE_DATE)


def test_invalid_normalization_not_marked_complete(tmp_path):
    """정제 가능한 행이 없으면 성공 처리하지 않음"""

    data, _ = _make_queue(tmp_path, count=1)

    class EmptyClient(FakeClient):
        def get_full_financials(self, corp_code, year, report_code, basis):
            payload = {"status": "000", "list": []}
            return DartResponse(payload=payload, raw_bytes=json.dumps(payload).encode())

    result = collect_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS",),
        max_companies=1, max_api_calls=1, delay_seconds=0,
        execute=True, client=EmptyClient(),
    )
    assert result["counts"]["failed"] == 1
    assert result["pending_after"] == 1


def test_existing_no_data_manifest_skips_api(tmp_path):
    """자료 없음 기록도 완료 상태로 재사용"""

    data, _ = _make_queue(tmp_path, count=1)
    client = FakeClient(status="013")
    _collect(data, client)
    after = _collect(data, FakeClient())
    assert after["pending_before"] == 0


def test_mixed_failed_and_cached_resume(tmp_path):
    """성공 데이터만 유지하며 실패 작업 재처리"""

    data, _ = _make_queue(tmp_path, count=2)
    client = FakeClient(fail_once=[("00000001", "OFS")])
    first = collect_batch(
        data, BASE_DATE, YEAR, REPORT, ("CFS", "OFS"),
        max_companies=1, max_api_calls=2, delay_seconds=0,
        execute=True, client=client,
    )
    assert first["counts"]["failed"] == 1
    preview = _collect(data)
    assert preview["counts"]["preview_tasks"] == 3
    assert preview["counts"]["api_calls"] == 3
    resumed = _collect(data, client)
    assert resumed["pending_after"] == 0
    assert len(client.calls) == 5
