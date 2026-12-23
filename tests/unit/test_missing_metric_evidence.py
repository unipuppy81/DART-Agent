"""누락 지표 증거 점검: 분류와 원본 행 대조."""
import csv
from pathlib import Path

from scripts.operations.inspect_missing_metric_evidence import exclusion_reasons, examine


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
