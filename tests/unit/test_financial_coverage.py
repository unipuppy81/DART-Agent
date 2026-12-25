"""재무 데이터 운영 KRX·재무제표·DB 커버리지 결정적 검증."""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from dart_agent.operations.financial_coverage import (
    CoverageError, DatabaseRecord, load_market_selection, scan_coverage, write_reports,
)


BASE_DATE = "20261221"
YEAR = 2025
REPORT = "11011"
CORPS = (
    ("00126380", "삼성전자", "005930", "KOSPI"),
    ("00164779", "SK하이닉스", "000660", "KOSPI"),
    ("00401731", "가상기업", "123456", "KOSDAQ"),
)


def _csv(path, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _setup_selection(root):
    listing = root / "curated" / "listings" / BASE_DATE
    selection = root / "manifests" / "listings" / BASE_DATE / "selection"
    queue = [{"base_date": BASE_DATE, "corp_code": corp, "corp_name": name,
              "market": market, "stock_code": stock,
              "company_status": "READY_PROVISIONAL" if market == "KOSDAQ" else "READY_CONFIRMED"}
             for corp, name, stock, market in CORPS]
    master = [{"base_date": BASE_DATE, "corp_code": r["corp_code"], "market": r["market"],
               "primary_stock_code": r["stock_code"], "company_status": r["company_status"]}
              for r in queue]
    master.append({"base_date": BASE_DATE, "corp_code": "00000001", "market": "",
                   "primary_stock_code": "", "company_status": "HOLD_SPECIAL"})
    links = [{"base_date": BASE_DATE, "corp_code": r["corp_code"],
              "market": r["market"], "stock_code": r["stock_code"], "match_status": "matched"}
             for r in queue]
    links.append({"base_date": BASE_DATE, "corp_code": "", "market": "KOSDAQ",
                  "stock_code": "999999", "match_status": "unmatched_dart"})
    _csv(selection / "company_collection_queue.csv", list(queue[0]), queue)
    _csv(listing / "company_master.csv", list(master[0]), master)
    _csv(listing / "company_links.csv", list(links[0]), links)
    _json(selection / "selection_summary.json", {"base_date": BASE_DATE,
          "queue_includes_provisional": True, "queue_count": len(queue)})
    return selection, listing


def _task(root, corp, basis, status, *, stored=3, queryable=3, approved=False):
    rel = Path(str(YEAR)) / REPORT / corp / basis
    source_path = root / "manifests" / "full_financials" / rel.with_suffix(".json")
    validation_path = root / "manifests" / "financial_validation" / rel.with_suffix(".json")
    raw_bytes = b'{"status":"000"}' if status != "no_data" else b'{"status":"013"}'
    sha = hashlib.sha256(raw_bytes).hexdigest()
    raw = root / "raw" / "full_financials" / str(YEAR) / REPORT / corp / basis / f"{sha}.json"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(raw_bytes)
    source_status = "no_data" if status == "no_data" else "ok"
    _json(source_path, {"corp_code": corp, "bsns_year": YEAR, "reprt_code": REPORT,
          "fs_div": basis, "source_sha256": sha, "status": source_status})
    for group in ("staging", "curated"):
        original = root / group / "full_financials" / rel.with_suffix(".csv")
        original.parent.mkdir(parents=True, exist_ok=True)
        original.write_text("header\n", encoding="utf-8")
    if status in {"pass", "warning"}:
        standard = root / "curated" / "standardized_financials" / rel.with_suffix(".csv")
        standard.parent.mkdir(parents=True, exist_ok=True)
        standard.write_bytes(b"header\n")
        stdsha = hashlib.sha256(standard.read_bytes()).hexdigest()
    else:
        stdsha = None
    issues = ([{"severity": "error", "code": "balance_mismatch"}] if status == "fail" else
              [{"severity": "warning", "code": "unusual_period"}] if status == "warning" else [])
    _json(validation_path, {"status": status, "corp_code": corp, "bsns_year": YEAR,
          "reprt_code": REPORT, "fs_div": basis, "source_sha256": sha,
          "published": status in {"pass", "warning"}, "issues": issues,
          "standardized_csv_sha256": stdsha})
    _json(root / "manifests" / "batch_full_financials" / BASE_DATE / str(YEAR) / REPORT
          / "tasks" / corp / f"{basis}.json", {"status": "NO_DATA" if status == "no_data" else "DONE"})
    return DatabaseRecord(status, hashlib.sha256(validation_path.read_bytes()).hexdigest(),
                          stored if status in {"pass", "warning"} else 0,
                          queryable if status == "pass" or approved else 0, approved)


@pytest.fixture
def setup(tmp_path):
    _setup_selection(tmp_path)
    db = {
        (CORPS[0][0], "CFS"): _task(tmp_path, CORPS[0][0], "CFS", "pass"),
        (CORPS[0][0], "OFS"): _task(tmp_path, CORPS[0][0], "OFS", "pass"),
        (CORPS[1][0], "CFS"): _task(tmp_path, CORPS[1][0], "CFS", "warning", queryable=0),
        (CORPS[1][0], "OFS"): _task(tmp_path, CORPS[1][0], "OFS", "no_data"),
        (CORPS[2][0], "CFS"): _task(tmp_path, CORPS[2][0], "CFS", "fail"),
    }
    return tmp_path, db


def test_market_counts_and_krx_denominator(setup):
    root, _ = setup
    queue, market = load_market_selection(root, BASE_DATE)
    assert len(queue) == 3
    assert market["master_companies"] == 4
    assert market["krx_security_rows"] == {"KOSDAQ": 2, "KOSPI": 2}
    assert market["queue_by_market"] == {"KOSDAQ": 1, "KOSPI": 2}


def test_quality_and_action_counts(setup):
    root, db = setup
    report, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    assert report["expected_tasks"] == 6
    assert report["counts"]["collected"] == 5
    assert report["counts"]["validated"] == 5
    assert report["counts"]["db_recorded"] == 5
    assert report["counts"]["queryable_tasks"] == 2
    assert report["actions"] == {"COLLECT": 1, "NO_DATA": 1, "READY": 2,
                                 "REVIEW_FAIL": 1, "REVIEW_WARNING": 1}
    assert report["coverage_pct"]["collected"] == 83.33
    assert report["counts"]["issue:balance_mismatch"] == 1
    assert report["counts"]["issue:unusual_period"] == 1
    assert report["counts"]["stored_metrics"] == 9
    assert report["counts"]["queryable_metrics"] == 6
    assert len(rows) == 6


def test_no_data_not_recollected(setup):
    root, db = setup
    _, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    row = next(r for r in rows if r["corp_code"] == CORPS[1][0] and r["fs_div"] == "OFS")
    assert row["source_complete"] and row["action"] == "NO_DATA"


def test_missing_validation_needs_quality_batch(setup):
    root, db = setup
    path = root / "manifests" / "financial_validation" / str(YEAR) / REPORT / CORPS[0][0] / "CFS.json"
    path.unlink()
    _, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    assert rows[0]["action"] == "VALIDATE"


def test_missing_db_needs_load(setup):
    root, db = setup
    db.pop((CORPS[0][0], "OFS"))
    _, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    assert rows[1]["action"] == "LOAD_DB"


def test_changed_validation_hash_needs_reload(setup):
    root, db = setup
    item = db[(CORPS[0][0], "CFS")]
    db[(CORPS[0][0], "CFS")] = DatabaseRecord(item.status, "0" * 64, 3, 3)
    report, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    assert rows[0]["action"] == "RELOAD_DB"
    assert report["problems"]["db_quality_hash_or_status_mismatch"] == 1


def test_hash_mismatch_needs_source_inspection(setup):
    root, db = setup
    source = root / "manifests" / "full_financials" / str(YEAR) / REPORT / CORPS[0][0] / "CFS.json"
    meta = json.loads(source.read_text(encoding="utf-8"))
    raw = root / "raw" / "full_financials" / str(YEAR) / REPORT / CORPS[0][0] / "CFS" / f"{meta['source_sha256']}.json"
    raw.write_bytes(b"broken")
    report, rows = scan_coverage(root, BASE_DATE, YEAR, db, verify_hashes=True)
    assert rows[0]["action"] == "INSPECT_SOURCE"
    assert report["problems"]["raw_sha256_mismatch"] == 1


def test_standardized_hash_mismatch(setup):
    root, db = setup
    standard = root / "curated" / "standardized_financials" / str(YEAR) / REPORT / CORPS[0][0] / "CFS.csv"
    standard.write_bytes(b"bad")
    report, rows = scan_coverage(root, BASE_DATE, YEAR, db, verify_hashes=True)
    assert rows[0]["action"] == "INSPECT_QUALITY"
    assert report["problems"]["standardized_sha256_mismatch"] == 1


def test_unapproved_warning_not_queryable(setup):
    root, db = setup
    _, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    assert rows[2]["action"] == "REVIEW_WARNING"


def test_approved_warning_queryable(setup):
    root, db = setup
    item = db[(CORPS[1][0], "CFS")]
    db[(CORPS[1][0], "CFS")] = DatabaseRecord(item.status, item.validation_sha256, 3, 3, True)
    report, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    assert rows[2]["action"] == "READY"
    assert report["counts"]["queryable_tasks"] == 3


def test_quarantined_metrics_violation(setup):
    root, db = setup
    item = db[(CORPS[2][0], "CFS")]
    db[(CORPS[2][0], "CFS")] = DatabaseRecord(item.status, item.validation_sha256, 1, 1)
    report, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    assert rows[4]["action"] == "INSPECT_DB"
    assert report["problems"]["quarantined_metrics_visible"] == 1


def test_extra_db_tasks_recorded(setup):
    root, db = setup
    db[("99999999", "CFS")] = DatabaseRecord("pass", "a" * 64, 1, 1)
    report, _ = scan_coverage(root, BASE_DATE, YEAR, db)
    assert report["extra_db_tasks"] == [{"corp_code": "99999999", "fs_div": "CFS"}]


def test_csv_master_mismatch_fails_closed(setup):
    root, _ = setup
    path = root / "curated" / "listings" / BASE_DATE / "company_master.csv"
    content = path.read_text(encoding="utf-8-sig").replace("005930", "111111")
    path.write_text(content, encoding="utf-8-sig")
    with pytest.raises(CoverageError, match="기업마스터 불일치"):
        load_market_selection(root, BASE_DATE)


def test_missing_queue_company_fails_closed(setup):
    root, _ = setup
    path = root / "manifests" / "listings" / BASE_DATE / "selection" / "company_collection_queue.csv"
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    _csv(path, list(rows[0]), rows[:2])
    summary = path.parent / "selection_summary.json"
    data = json.loads(summary.read_text(encoding="utf-8"))
    data["queue_count"] = 2
    _json(summary, data)
    with pytest.raises(CoverageError, match="누락"):
        load_market_selection(root, BASE_DATE)


def test_invalid_source_manifest_still_reports(setup):
    root, db = setup
    path = root / "manifests" / "full_financials" / str(YEAR) / REPORT / CORPS[0][0] / "CFS.json"
    path.write_text("{bad", encoding="utf-8")
    report, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    assert rows[0]["action"] == "INSPECT_SOURCE"
    assert report["problems"]["source_manifest_invalid"] == 1


def test_report_csv_json_md_saved(setup):
    root, db = setup
    report, rows = scan_coverage(root, BASE_DATE, YEAR, db, measured_db_bytes=1000,
                                 query_latency_ms=[2.0, 1.0])
    paths = write_reports(root / "reports", report, rows)
    assert set(paths) == {"json", "csv", "md", "work_queue"}
    assert json.loads(paths["json"].read_text(encoding="utf-8"))["expected_tasks"] == 6
    with paths["work_queue"].open(encoding="utf-8-sig", newline="") as stream:
        jobs = list(csv.DictReader(stream))
    assert len(jobs) == 3
    assert "2,000" not in paths["md"].read_text(encoding="utf-8")
    assert "재무 데이터 운영 전수 커버리지" in paths["md"].read_text(encoding="utf-8")


def test_date_and_year_validation(setup):
    root, db = setup
    with pytest.raises(CoverageError, match="기준일"):
        load_market_selection(root, "20261342")
    with pytest.raises(CoverageError, match="연간 사업보고서"):
        scan_coverage(root, BASE_DATE, 2000, db)


def test_quality_missing_and_checkpoint_visibility(setup):
    root, db = setup
    _, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    assert rows[-1]["action"] == "COLLECT"
    assert rows[-1]["checkpoint_status"] == "MISSING"
    assert rows[-1]["quality_status"] == "missing"


def test_unapproved_warning_visible_is_quarantined(setup):
    root, db = setup
    item = db[(CORPS[1][0], "CFS")]
    db[(CORPS[1][0], "CFS")] = DatabaseRecord(item.status, item.validation_sha256, 3, 1, False)
    report, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    assert rows[2]["action"] == "INSPECT_DB"
    assert report["problems"]["unapproved_warning_visible"] == 1


def test_market_breakdown_counts(setup):
    root, db = setup
    report, _ = scan_coverage(root, BASE_DATE, YEAR, db)
    assert report["by_market"]["KOSPI"]["expected_tasks"] == 4
    assert report["by_market"]["KOSPI"]["queryable_tasks"] == 2
    assert report["by_market"]["KOSDAQ"]["expected_tasks"] == 2
    assert report["by_market"]["KOSDAQ"]["queryable_tasks"] == 0


def test_report_reexecution_has_separate_output_paths(setup):
    root, db = setup
    report, rows = scan_coverage(root, BASE_DATE, YEAR, db)
    paths = write_reports(root / "reports", report, rows)
    assert "20261221_2025_" in paths["json"].name
    assert "_work_queue.csv" in paths["work_queue"].name


# 재무 데이터 운영 PostgreSQL 조회 구문의 매핑·매개변수 검사

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "operations" / "audit_financial_coverage.py"


def _module():
    spec = importlib.util.spec_from_file_location("financial_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.description = []
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=()):
        self.connection.calls.append((sql, params))
        if "WITH stored AS" in sql:
            values = {"corp_code": "00126380", "fs_div": "CFS", "status": "pass",
                      "validation_sha256": "f" * 64, "metric_count": 4,
                      "queryable_count": 4, "warning_approved": None}
        elif "pg_total_relation_size" in sql:
            values = {"bytes": 1234}
        else:
            values = {"metric_code": "revenue", "amount": 1000}
        self.description = [type("Col", (), {"name": key}) for key in values]
        self.rows = [tuple(values.values())]

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self):
        self.calls = []

    def cursor(self):
        return FakeCursor(self)


def test_snapshot_uses_read_only_selects_and_scope_parameters():
    module = _module()
    connection = FakeConnection()
    db, size, latencies = module.query_snapshot(connection, "20261221", 2025, "11011")
    assert db[("00126380", "CFS")].status == "pass"
    assert db[("00126380", "CFS")].metric_count == 4
    assert size == 1234
    assert len(latencies) == 5
    assert len(connection.calls) == 7
    assert connection.calls[0][1] == (date(2026, 12, 21), 2025, "11011") * 3
    for query, _ in connection.calls:
        assert query.strip().upper().startswith(("SELECT", "WITH"))
        assert "INSERT " not in query.upper()
        assert "UPDATE " not in query.upper()
        assert "DELETE " not in query.upper()


def test_snapshot_explicit_approval_join_avoids_ambiguous_using_columns():
    """CTE 중복 열(corp_code/fs_div)에서 USING 조인은 PostgreSQL 오류를 발생시킴."""
    module = _module()
    sql = module.QUALITY_SQL
    assert "LEFT JOIN dart.financial_warning_approval a" in sql
    assert "USING (" not in sql.upper()
    for column in ("as_of_date", "bsns_year", "reprt_code", "corp_code", "fs_div"):
        assert f"a.{column} = q.{column}" in sql
    assert "WHERE q.as_of_date = %s" in sql
    assert sql.count("%s") == 9
