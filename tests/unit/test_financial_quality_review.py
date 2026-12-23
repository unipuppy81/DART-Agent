"""재무 데이터 운영 품질 검토 대기열 테스트."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import pytest

from dart_agent.operations.financial_quality_review import ReviewInputError, build_review, load_review_queue, write_review


def fixture(tmp_path, *, status="fail", issue="currency_mismatch", tamper=False):
    data = tmp_path / "data"
    path = data / "manifests/financial_validation/2025/11011/00123456/CFS.json"
    path.parent.mkdir(parents=True)
    obj = {"corp_code": "00123456", "bsns_year": 2025, "reprt_code": "11011", "fs_div": "CFS",
           "status": status, "issues": [{"code": issue, "severity": "error", "detail": "검토 필요"}]}
    if tamper:
        obj["corp_code"] = "99999999"
    path.write_text(json.dumps(obj), encoding="utf-8")
    row = {"corp_code": "00123456", "corp_name": "테스트", "year": "2025", "reprt_code": "11011",
           "fs_div": "CFS", "action": "REVIEW_FAIL" if status == "fail" else "REVIEW_WARNING",
           "quality_status": status, "issues": issue, "market": "KOSPI", "stock_code": "005930"}
    work = tmp_path / "work_queue.csv"
    with work.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(row)); writer.writeheader();writer.writerow(row)
    return data, work


def test_fail_analysis(tmp_path):
    data, work = fixture(tmp_path)
    rows = load_review_queue(work)
    report, cases = build_review(data, rows)
    assert report["review_tasks"] == 1
    assert report["issue_counts"]["currency_mismatch"] == 1
    assert cases[0]["priority"] == "P1"
    assert cases[0]["decision"] == "PENDING"
    assert cases[0]["evidence_status"] == "OK"
    paths = write_review(tmp_path / "reports", report, cases)
    assert all(p.is_file() for p in paths.values())
    assert "currency_mismatch" in paths["csv"].read_text(encoding="utf-8-sig")


def test_warning_priority(tmp_path):
    data, work = fixture(tmp_path, status="warning", issue="account_partial")
    report, cases = build_review(data, load_review_queue(work))
    assert cases[0]["priority"] == "P2"
    assert report["actions"] == {"REVIEW_WARNING": 1}


def test_manifest_mismatch_never_approved(tmp_path):
    data, work = fixture(tmp_path, tamper=True)
    report, cases = build_review(data, load_review_queue(work))
    assert cases[0]["priority"] == "P0"
    assert cases[0]["evidence_status"] == "MISMATCH"
    assert report["reviewed_tasks"] == 0


def test_no_data_excluded(tmp_path):
    data, work = fixture(tmp_path)
    with work.open("a", encoding="utf-8") as f:
        f.write("00123457,테스트,2025,11011,OFS,NO_DATA,no_data,,KOSPI,005931\n")
    assert len(load_review_queue(work)) == 1


def test_duplicate_rejected(tmp_path):
    _, work = fixture(tmp_path)
    with work.open(encoding="utf-8") as f:
        content = f.read()
    work.write_text(content + content.splitlines()[-1] + "\n", encoding="utf-8")
    with pytest.raises(ReviewInputError, match="중복"):
        load_review_queue(work)


def test_missing_header_rejected(tmp_path):
    p = tmp_path / "bad.csv"; p.write_text("corp_code,action\n1,REVIEW_FAIL\n")
    with pytest.raises(ReviewInputError, match="필수 컬럼"):
        load_review_queue(p)


def test_issue_mismatch(tmp_path):
    data, work = fixture(tmp_path)
    txt = work.read_text(encoding="utf-8").replace("currency_mismatch", "balance_sheet_mismatch")
    work.write_text(txt, encoding="utf-8")
    report, cases = build_review(data, load_review_queue(work))
    assert cases[0]["evidence_status"] == "ISSUE_MISMATCH"
    assert report["priorities"] == {"P0": 1}
