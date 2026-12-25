"""누락 지표 진단의 분류 및 읽기 전용 동작 검증."""
import csv
import importlib.util
import json
from pathlib import Path

import pytest
from scripts.operations.inspect_missing_metric_evidence import examine, exclusion_reasons

from dart_agent.financial.account_mapping import METRIC_RULES
from dart_agent.operations.financial_missing_diagnosis import (
    DiagnosisInputError, classify_metric, diagnose, save_report,
)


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


# 품질 검토 CSV와 누락 진단기 간 연결 회귀 테스트

CLI = Path(__file__).resolve().parents[2] / 'scripts/operations/diagnose_missing_financial_metrics.py'
spec = importlib.util.spec_from_file_location('diagnose_missing_financial_metrics_cli', CLI)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def make_row(action='REVIEW_WARNING', **overrides):
    return {'priority': 'P2', 'corp_code': '00123456', 'corp_name': '테스트',
            'year': '2025', 'reprt_code': '11011', 'fs_div': 'CFS',
            'action': action, 'issues': 'missing_metrics', **overrides}


def test_review_export_without_quality_status():
    rows = module.normalize_review_rows([make_row(), make_row('REVIEW_FAIL')])
    assert [row['quality_status'] for row in rows] == ['warning', 'fail']


def test_legacy_queue_with_quality_status():
    assert module.normalize_review_rows([make_row(quality_status='warning')])[0]['quality_status'] == 'warning'


def test_mismatch_rejected():
    with pytest.raises(module.DiagnosisInputError, match='불일치'):
        module.normalize_review_rows([make_row(quality_status='pass')])


def test_invalid_action_rejected():
    with pytest.raises(module.DiagnosisInputError, match='작업 상태'):
        module.normalize_review_rows([make_row(action='READY')])


def test_missing_required_field_rejected():
    row = make_row()
    del row['corp_code']
    with pytest.raises(module.DiagnosisInputError, match='corp_code'):
        module.normalize_review_rows([row])


# 누락 지표 증거 점검: 분류와 원본 행 대조

def test_exclusion_reasons():
    row = {"currency": "USD", "quality_flags": "bad", "rcept_no": "", "source_sha256": "", "thstrm_amount": "N/A"}
    assert set(exclusion_reasons(row)) == {"QUALITY_FLAGS", "NON_KRW_OR_MISSING_CURRENCY", "MISSING_RECEIPT", "MISSING_SOURCE_HASH", "INVALID_AMOUNT"}


def test_valid_row_no_reasons():
    assert exclusion_reasons({"currency":"KRW", "quality_flags":"", "rcept_no":"123", "source_sha256":"abc", "thstrm_amount":"1000"}) == []


def test_examine_evidence(tmp_path: Path):
    path = tmp_path / "full.csv"
    columns = ["corp_code","bsns_year","reprt_code","fs_div","sj_div","account_detail","account_id","account_nm","currency","quality_flags","rcept_no","source_sha256","thstrm_amount","row_sha256"]
    base = {"corp_code":"00123456","bsns_year":"2025","reprt_code":"11011","fs_div":"CFS","sj_div":"IS","account_detail":"-","account_nm":"매출액","currency":"USD","quality_flags":"","rcept_no":"123","source_sha256":"abc","thstrm_amount":"42","row_sha256":"row1"}
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=columns)
        writer.writeheader()
        writer.writerow({**base,"account_id":"ifrs-full_Revenue"})
        writer.writerow({**base,"account_id":"custom_Revenue","currency":"KRW","row_sha256":"row2"})
    template={"corp_code":"00123456","corp_name":"테스트","year":"2025","reprt_code":"11011","fs_div":"CFS","metric_code":"revenue","evidence_path":str(path)}
    summary, rows, accounts = examine([{**template,"classification":"EXCLUDED_BY_VALIDATION"},{**template,"classification":"UNMAPPED_ACCOUNT_ID"}])
    assert summary["classification_instances"] == {"EXCLUDED_BY_VALIDATION":1,"UNMAPPED_ACCOUNT_ID":1}
    assert summary["excluded_reason_instances"] == {"NON_KRW_OR_MISSING_CURRENCY":1}
    assert len(rows)==2 and len(accounts)==1
    assert accounts[0]["account_id"] == "custom_Revenue"
