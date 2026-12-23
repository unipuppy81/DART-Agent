"""누락 지표 진단의 분류 및 읽기 전용 동작 검증."""

import csv
import json
from pathlib import Path

import pytest
from dart_agent.financial.account_mapping import METRIC_RULES
from dart_agent.operations.financial_missing_diagnosis import classify_metric, diagnose, save_report, DiagnosisInputError

RULES = {rule.code: rule for rule in METRIC_RULES}
SCOPE = {"corp_code": "00123456", "bsns_year": "2025", "reprt_code": "11011", "fs_div": "CFS"}


def row(**kwargs):
    return {**SCOPE, "sj_div": "IS", "account_detail": "-", "account_id": "ifrs-full_Revenue",
            "account_nm": "매출액", "thstrm_amount": "123", "currency": "KRW", "quality_flags": "",
            "rcept_no": "123456789", "source_sha256": "abc", **kwargs}


def test_no_source_candidate():
    status, _, _ = classify_metric([], RULES["revenue"], SCOPE)
    assert status == "NOT_FOUND_IN_SOURCE"


def test_accepted_account_requires_recheck():
    status, _, _ = classify_metric([row()], RULES["revenue"], SCOPE)
    assert status == "RECHECK_STANDARDIZATION"


def test_non_krw_rejected():
    status, _, _ = classify_metric([row(currency="USD")], RULES["revenue"], SCOPE)
    assert status == "EXCLUDED_BY_VALIDATION"


def test_unmapped_id_not_auto_approved():
    status, _, _ = classify_metric([row(account_id="custom_Revenue")], RULES["revenue"], SCOPE)
    assert status == "UNMAPPED_ACCOUNT_ID"


def test_invalid_amount():
    status, _, _ = classify_metric([row(thstrm_amount="N/A")], RULES["revenue"], SCOPE)
    assert status == "INVALID_AMOUNT"


def test_conflicting_values():
    status, _, _ = classify_metric([row(), row(thstrm_amount="999")], RULES["revenue"], SCOPE)
    assert status == "CONFLICTING_CANDIDATES"


def test_scope_filtering():
    status, _, _ = classify_metric([row(fs_div="OFS")], RULES["revenue"], SCOPE)
    assert status == "NOT_FOUND_IN_SOURCE"


def test_diagnose_and_reports(tmp_path):
    base = tmp_path / "data"
    rel = Path("2025/11011/00123456/CFS")
    manifest = base / "manifests/financial_validation" / rel.with_suffix(".json")
    source = base / "curated/full_financials" / rel.with_suffix(".csv")
    manifest.parent.mkdir(parents=True)
    source.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({**SCOPE, "status": "warning", "missing_metrics": ["revenue"]}), encoding="utf-8")
    with source.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(row()))
        writer.writeheader()
        writer.writerow(row())
    review = [{"corp_code": "00123456", "corp_name": "테스트기업", "fs_div": "CFS", "year": "2025",
               "reprt_code": "11011", "action": "REVIEW_WARNING", "quality_status": "warning",
               "issues": "missing_metrics"}]
    before = source.read_bytes()
    summary, cases = diagnose(base, review)
    assert summary["review_tasks_with_missing_metrics"] == 1
    assert summary["classifications"] == {"RECHECK_STANDARDIZATION": 1}
    output = save_report(base / "reports/result", summary, cases)
    assert all(p.is_file() for p in output.values())
    assert source.read_bytes() == before


def test_validation_mismatch_rejected(tmp_path):
    base = tmp_path / "data"
    rel = Path("2025/11011/00123456/CFS")
    manifest = base / "manifests/financial_validation" / rel.with_suffix(".json")
    source = base / "curated/full_financials" / rel.with_suffix(".csv")
    manifest.parent.mkdir(parents=True)
    source.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({**SCOPE, "status": "pass", "missing_metrics": ["revenue"]}), encoding="utf-8")
    source.write_text("corp_code\n", encoding="utf-8")
    with pytest.raises(DiagnosisInputError):
        diagnose(base, [{"corp_code":"00123456", "corp_name":"테스트기업", "fs_div":"CFS", "year":"2025",
                         "reprt_code":"11011", "action":"REVIEW_WARNING", "quality_status":"warning", "issues":"missing_metrics"}])
