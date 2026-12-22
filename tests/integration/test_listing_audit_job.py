"""상장종목 검토 리포트 통합 테스트"""

import csv
import json

from dart_agent.processing.listing_audit_job import review, run
from dart_agent.storage.files import write_csv


COLUMNS = (
    "base_date", "market", "stock_code", "corp_code", "corp_name",
    "source_corp_nm", "isu_nm", "isu_abbrv", "match_status", "security_type",
    "special_type_candidate", "isu_cd", "classification_source", "source_sha256",
)


def _row(code, name, status="matched", special=""):
    return {
        "base_date": "20261221", "market": "KOSDAQ", "stock_code": code,
        "corp_code": code.zfill(8), "corp_name": name,
        "source_corp_nm": name, "isu_nm": name, "isu_abbrv": name,
        "match_status": status, "security_type": "UNKNOWN",
        "special_type_candidate": special, "isu_cd": "KR7" + code + "000",
        "classification_source": "UNCLASSIFIED", "source_sha256": "a" * 64,
    }


def test_reports_without_touching_input(tmp_path):
    """검토 파일 생성·원본 CSV 보존"""

    data = tmp_path / "data"
    path = data / "curated" / "listings" / "20261221" / "company_links.csv"
    rows = [
        _row("005930", "삼성전자"),
        _row("009999", "예시기업", "review_name"),
        _row("0068Y0", "비엔케이제3호스팩", special="SPAC_CANDIDATE"),
    ]
    write_csv(path, COLUMNS, rows)
    before = path.read_bytes()
    result = review(data, "20261221")
    assert result["name_review_count"] == 1
    assert result["type_review_count"] == 1
    assert result["collection_candidate_count"] == 1
    assert path.read_bytes() == before
    folder = data / "manifests" / "listings" / "20261221" / "review"
    with (folder / "name_mismatches.csv").open(encoding="utf-8-sig", newline="") as file:
        assert len(list(csv.DictReader(file))) == 1
    with (folder / "collection_candidates.csv").open(encoding="utf-8-sig", newline="") as file:
        candidates = list(csv.DictReader(file))
    assert candidates[0]["collection_status"] == "PROVISIONAL"
    assert json.loads((folder / "review_summary.json").read_text(encoding="utf-8"))["provisional_count"] == 1
    assert run(["--as-of", "20261221", "--data-dir", str(data)]) == 0


def test_missing_input_does_not_create_reports(tmp_path):
    """입력 파일 없으면 오류 반환"""

    assert run(["--as-of", "20261221", "--data-dir", str(tmp_path)]) == 1
    assert not (tmp_path / "manifests").exists()
