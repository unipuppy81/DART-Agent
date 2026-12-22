"""상장기업 마스터 선정 통합 테스트"""

import csv
import json

from dart_agent.processing.listing_selection_job import run, select
from dart_agent.storage.files import write_csv


COLUMNS = (
    "base_date", "market", "stock_code", "corp_code", "corp_name",
    "match_status", "security_type", "isu_nm", "isu_abbrv", "isu_cd",
    "source_sha256", "classification_source", "special_type_candidate",
)


def _row(code, corp, name, status="matched"):
    return {
        "base_date": "20261221", "market": "KOSPI", "stock_code": code,
        "corp_code": corp, "corp_name": name, "match_status": status,
        "security_type": "UNKNOWN", "isu_nm": name, "isu_abbrv": name,
        "isu_cd": "KR7" + code + "000", "source_sha256": "a" * 64,
        "classification_source": "UNCLASSIFIED", "special_type_candidate": "",
    }


def _setup(tmp_path):
    data = tmp_path / "data"
    links = data / "curated" / "listings" / "20261221" / "company_links.csv"
    types = data / "manifests" / "listings" / "20261221" / "review" / "security_type_candidates.csv"
    rows = [_row("005930", "00126380", "삼성전자"), _row("0068Y0", "01933981", "비엔케이제3호스팩")]
    write_csv(links, COLUMNS, rows)
    write_csv(types, ("market", "stock_code", "type_review_reason"), [
        {"market": "KOSPI", "stock_code": "0068Y0", "type_review_reason": "스팩 후보"},
    ])
    policy = tmp_path / "configs" / "listing_collection_policy.json"
    policy.parent.mkdir(parents=True)
    policy.write_text(json.dumps({
        "policy_version": "test.v1", "markets": ["KOSPI", "KOSDAQ"],
        "preferred_security": "EXCLUDE_SECURITY_ONLY",
        "spac": "HOLD_IF_CANDIDATE_EXCLUDE_IF_CONFIRMED",
        "reit": "HOLD_IF_CANDIDATE_EXCLUDE_IF_CONFIRMED",
        "etf_etn": "EXCLUDE_IF_CONFIRMED_HOLD_IF_CANDIDATE",
        "name_mismatch": "HOLD", "unknown_share_type": "PROVISIONAL",
        "multiple_primary_candidates": "HOLD", "allow_provisional_queue_by_default": False,
    }, ensure_ascii=False), encoding="utf-8")
    return data, policy, links, types


def test_create_reports_without_editing_inputs(tmp_path):
    """원본 매핑 CSV 유지 및 선정 보고서 생성"""

    data, policy, links, types = _setup(tmp_path)
    before = (links.read_bytes(), types.read_bytes())
    result = select(data, "20261221", policy)
    assert result["unique_mapped_companies"] == 2
    assert result["queue_count"] == 0
    assert before == (links.read_bytes(), types.read_bytes())
    output = data / "manifests" / "listings" / "20261221" / "selection"
    with (output / "type_candidate_details.csv").open(encoding="utf-8-sig", newline="") as stream:
        details = list(csv.DictReader(stream))
    assert len(details) == 1
    with (data / "curated" / "listings" / "20261221" / "company_master.csv").open(encoding="utf-8-sig", newline="") as stream:
        companies = list(csv.DictReader(stream))
    assert {r["company_status"] for r in companies} == {"READY_PROVISIONAL", "HOLD_SPECIAL"}
    report = json.loads((output / "selection_summary.json").read_text(encoding="utf-8"))
    assert report["source_securities"] == 2
    assert report["source_review_candidates"] == 1


def test_opt_in_queue_and_script(tmp_path):
    """잠정 수집 대상 포함 옵션 및 실행 결과"""

    data, policy, _, _ = _setup(tmp_path)
    assert run([
        "--as-of", "20261221", "--data-dir", str(data), "--policy", str(policy),
        "--include-provisional",
    ]) == 0
    output = data / "manifests" / "listings" / "20261221" / "selection" / "company_collection_queue.csv"
    with output.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 1 and rows[0]["stock_code"] == "005930"


def test_missing_inputs_fail_without_outputs(tmp_path):
    """소스·정책 누락 시 오염 없이 중단"""

    data, policy, links, _ = _setup(tmp_path)
    links.unlink()
    assert run(["--as-of", "20261221", "--data-dir", str(data), "--policy", str(policy)]) == 1
    assert not (data / "manifests" / "listings" / "20261221" / "selection").exists()


def test_reject_policy_drift(tmp_path):
    """설정과 구현 정책 불일치 차단"""

    data, policy, _, _ = _setup(tmp_path)
    obj = json.loads(policy.read_text(encoding="utf-8"))
    obj["name_mismatch"] = "AUTO_APPROVE"
    policy.write_text(json.dumps(obj), encoding="utf-8")
    assert run(["--as-of", "20261221", "--data-dir", str(data), "--policy", str(policy)]) == 1
