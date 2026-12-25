"""PostgreSQL 품질 게이트 적재 규칙 테스트"""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import sys
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from dart_agent.storage import postgres_quality as q


COMPANY = {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}


def _save_json(path: Path, value: dict) -> str:
    """테스트용 검증 JSON 저장"""

    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(value, ensure_ascii=False).encode("utf-8")
    path.write_bytes(content)
    return hashlib.sha256(content).hexdigest()


def _save_csv(path: Path, rows: list[dict]) -> str:
    """테스트용 CSV 저장"""

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _files(root: Path, basis: str, status: str) -> dict[str, Path]:
    """실제 파이프라인과 같은 경로에 임시 출력 생성"""

    rel = Path("2025/11011") / COMPANY["corp_code"] / basis
    digest = hashlib.sha256(f"raw-{basis}".encode()).hexdigest()
    raw = root / "raw" / "full_financials" / rel.parent / basis / f"{digest}.json"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(f"raw-{basis}".encode())
    source = root / "manifests" / "full_financials" / rel.with_suffix(".json")
    _save_json(source, {"corp_code": COMPANY["corp_code"], "bsns_year": 2025,
        "reprt_code": "11011", "fs_div": basis,
        "source_sha256": digest, "status": "no_data" if status == "no_data" else "ok"})
    full = root / "curated" / "full_financials" / rel.with_suffix(".csv")
    standard = root / "curated" / "standardized_financials" / rel.with_suffix(".csv")
    full_hash = _save_csv(full, [{"corp_code": COMPANY["corp_code"], "value": "1000"}])
    standard_hash = _save_csv(standard, [{
        "corp_code": COMPANY["corp_code"], "stock_code": COMPANY["stock_code"],
        "bsns_year": "2025", "reprt_code": "11011", "fs_div": basis,
        "source_sha256": digest, "period_basis": "annual", "currency": "KRW",
        "metric_code": "total_assets", "metric_name": "자산총계", "amount": "1000",
        "rcept_no": "20260310002820", "sj_div": "BS", "account_id": "ifrs-full_Assets",
        "account_nm": "자산총계", "row_sha256": "a" * 64,
    }])
    errs = 1 if status == "fail" else 0
    warns = 1 if status == "warning" else 0
    report = root / "manifests" / "financial_validation" / rel.with_suffix(".json")
    _save_json(report, {
        "corp_code": COMPANY["corp_code"], "bsns_year": 2025,
        "reprt_code": "11011", "fs_div": basis, "source_sha256": digest,
        "status": status, "error_count": errs, "warning_count": warns,
        "issues": ([{"severity": "error", "code": "ambiguous_metrics", "detail": "충돌"}] if errs
                   else [{"severity": "warning", "code": "missing_metrics", "detail": "검토"}] if warns else []),
        "published": status in {"pass", "warning"},
        "source_csv_sha256": full_hash, "standardized_csv_sha256": standard_hash,
        "standardized_count": 1,
    })
    return {"raw": raw, "source": source, "full": full, "standard": standard, "report": report}


@pytest.mark.parametrize("status", ["pass", "warning", "fail", "no_data"])
def test_status_controls_metric_publication(tmp_path, status):
    """실패·부재 데이터는 지표 적재 대상에서 제외"""

    _files(tmp_path, "CFS", status)
    task = q._task(tmp_path, date(2026, 12, 21), COMPANY, 2025, "11011", "CFS")
    assert task.quality["status"] == status
    assert len(task.metrics) == (1 if status in {"pass", "warning"} else 0)
    assert len(task.quality["validation_sha256"]) == 64


def test_hash_mismatch_blocks_all_publication(tmp_path):
    """검증 후 원본 CSV가 바뀌면 적재 차단"""

    paths = _files(tmp_path, "CFS", "pass")
    paths["standard"].write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError, match="CSV 해시 불일치"):
        q._task(tmp_path, date(2026, 12, 21), COMPANY, 2025, "11011", "CFS")


def test_failed_status_must_not_be_published(tmp_path):
    """검증 실패를 게시 가능 상태로 변경하면 적재 차단"""

    paths = _files(tmp_path, "CFS", "fail")
    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    report["published"] = True
    _save_json(paths["report"], report)
    with pytest.raises(ValueError, match="게시 상태"):
        q._task(tmp_path, date(2026, 12, 21), COMPANY, 2025, "11011", "CFS")


def test_preflight_requires_both_bases(tmp_path, monkeypatch):
    """연결/별도 전체를 사전검사하고 누락을 차단"""

    _files(tmp_path, "CFS", "pass")
    monkeypatch.setattr(q, "load_collection_queue", lambda data, as_of: [COMPANY])
    with pytest.raises(ValueError, match="JSON 파일을 읽을 수 없음"):
        q.prepare_tasks(tmp_path, "20261221", 2025)
    _files(tmp_path, "OFS", "fail")
    tasks = q.prepare_tasks(tmp_path, "20261221", 2025)
    assert q.summarize_tasks(tasks) == {"fail": 1, "pass": 1}


class _FakeCursor:
    def __init__(self, statements):
        self.statements = statements

    def executemany(self, sql, args):
        self.statements.append(("INSERT METRICS", len(args)))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeConnection:
    def __init__(self):
        self.statements = []

    @contextmanager
    def transaction(self):
        yield

    def execute(self, statement, args):
        self.statements.append((statement.strip().split()[0], args))

    def cursor(self):
        return _FakeCursor(self.statements)


def test_sync_excludes_failed_metrics(tmp_path):
    """상태를 모두 기록하되 실패·자료 없음 지표는 삽입 금지"""

    for basis, status in (("CFS", "pass"), ("OFS", "fail")):
        _files(tmp_path, basis, status)
    tasks = [q._task(tmp_path, date(2026, 12, 21), COMPANY, 2025, "11011", basis)
             for basis in ("CFS", "OFS")]
    fake = _FakeConnection()
    q.sync_tasks(fake, tasks)
    assert [action for action, _ in fake.statements].count("INSERT") == 2
    assert [action for action, _ in fake.statements].count("DELETE") == 2
    assert fake.statements[-2][0] == "INSERT"  # 두 번째 상태 저장
    assert sum(n for action, n in fake.statements if action == "INSERT METRICS") == 1


def test_issue_count_mismatch_blocks_import(tmp_path):
    """검증 결과의 오류 세부 내용이 조작되면 적재 거부"""

    paths = _files(tmp_path, "CFS", "fail")
    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    report["issues"] = []
    _save_json(paths["report"], report)
    with pytest.raises(ValueError, match="오류 이슈와 건수 불일치"):
        q._task(tmp_path, date(2026, 12, 21), COMPANY, 2025, "11011", "CFS")


def test_raw_hash_mismatch_blocks_import(tmp_path):
    """API 원본 변조 검출"""

    paths = _files(tmp_path, "CFS", "fail")
    paths["raw"].write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="API 원본 JSON 해시 불일치"):
        q._task(tmp_path, date(2026, 12, 21), COMPANY, 2025, "11011", "CFS")


# PostgreSQL 검증 스크립트의 순수 비교 로직 단위 테스트

ROOT = Path(__file__).resolve().parents[2]
SUT = ROOT / "scripts" / "storage" / "verify_financial_quality_postgres.py"
spec = importlib.util.spec_from_file_location("verify_financial_quality_postgres", SUT)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


def _csv():
    return [dict(metric_code="revenue", metric_name="매출액", amount="10000",
                 currency="KRW", period_basis="annual", rcept_no="20260310002820",
                 sj_div="IS", account_id="ifrs-full_Revenue", account_nm="매출액",
                 row_sha256="a" * 64, source_sha256="b" * 64)]


def _db():
    return [{**row, "amount": Decimal(row["amount"])} for row in _csv()]


def test_matching_metric_passes():
    module.compare_metric_rows(_csv(), _db(), label="샘플")


def test_amount_mismatch_fails():
    rows = _db()
    rows[0]["amount"] = Decimal(10001)
    with pytest.raises(module.VerificationError, match="금액 불일치"):
        module.compare_metric_rows(_csv(), rows, label="샘플")


def test_hash_mismatch_fails():
    rows = _db()
    rows[0]["row_sha256"] = "c" * 64
    with pytest.raises(module.VerificationError, match="row_sha256"):
        module.compare_metric_rows(_csv(), rows, label="샘플")


def test_extra_db_metric_fails():
    rows = _db()
    rows.append({**rows[0], "metric_code": "operating_profit"})
    with pytest.raises(module.VerificationError, match="지표 목록 불일치"):
        module.compare_metric_rows(_csv(), rows, label="샘플")


def test_matching_snapshot_passes():
    task = {("00126380", "CFS"): ("pass", "a" * 64)}
    module.compare_snapshot(task, dict(task))


@pytest.mark.parametrize("remote", [
    {},
    {("00126380", "CFS"): ("warning", "a" * 64)},
    {("00126380", "CFS"): ("pass", "b" * 64)},
    {("00126380", "CFS"): ("pass", "a" * 64), ("0", "OFS"): ("fail", "a" * 64)},
])
def test_snapshot_missing_wrong_or_extra_fails(remote):
    local = {("00126380", "CFS"): ("pass", "a" * 64)}
    with pytest.raises(module.VerificationError, match="불일치"):
        module.compare_snapshot(local, remote)
