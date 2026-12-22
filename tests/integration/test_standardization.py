"""재무계정 표준화 테스트"""

import csv
import json

import pytest

from dart_agent.financial.standardization import standardize_annual_financials
from dart_agent.financial.standardization_job import run


COMPANY = {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}


def _row(**changes):
    """표준화용 모의 재무 행"""

    row = {
        "corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930",
        "bsns_year": "2025", "reprt_code": "11011", "rcept_no": "20260310002820",
        "fs_div": "CFS", "sj_div": "CIS", "account_id": "ifrs-full_Revenue",
        "account_nm": "매출액", "account_detail": "-", "thstrm_amount": "97,146,675",
        "currency": "KRW", "source_sha256": "test-source", "row_sha256": "row-id",
        "quality_flags": "",
    }
    row.update(changes)
    return row


def _standardize(rows):
    """연간 연결재무제표 표준화"""

    return standardize_annual_financials(
        rows, company=COMPANY, year=2025, report_code="11011", financial_basis="CFS"
    )


def test_cis_revenue_is_mapped_without_is():
    """CIS만 있는 회사 매출액 매핑"""

    output, manifest = _standardize([_row()])
    assert len(output) == 1
    assert output[0]["metric_code"] == "revenue"
    assert output[0]["amount"] == "97146675"
    assert output[0]["sj_div"] == "CIS"
    assert "revenue" not in manifest["missing_metrics"]
    assert "operating_profit" in manifest["missing_metrics"]


def test_cash_flow_negative_amount():
    """음수 현금흐름 보존"""

    flow = _row(sj_div="CF", account_id="ifrs-full_CashFlowsFromUsedInFinancingActivities",
                account_nm="재무활동현금흐름", thstrm_amount="-13,478,040")
    output, _ = _standardize([flow])
    assert len(output) == 1
    assert output[0]["metric_code"] == "financing_cash_flow"
    assert output[0]["amount"] == "-13478040"


def test_unclassified_id_uses_exact_name_fallback():
    """미분류 계정의 정확한 이름은 보조 매핑"""

    output, manifest = _standardize([_row(account_id="-표준계정코드 미사용-")])
    assert len(output) == 1
    assert output[0]["metric_code"] == "revenue"
    assert output[0]["mapping_method"] == "account_name_fallback"
    assert manifest["name_fallback_metrics"] == ["revenue"]


def test_verified_id_has_priority_over_name():
    """표준 계정ID는 계정명 차이보다 우선"""

    output, _ = _standardize([_row(account_nm="기타영업수익")])
    assert len(output) == 1
    assert output[0]["metric_code"] == "revenue"
    assert output[0]["mapping_method"] == "account_id"


def test_conflicting_values_are_not_selected():
    """같은 지표의 금액 충돌 격리"""

    first = _row()
    second = _row(account_id="ifrs-full_RevenueFromContractsWithCustomers",
                  thstrm_amount="97,100,000", row_sha256="row2")
    output, manifest = _standardize([first, second])
    assert not output
    assert manifest["ambiguous_metrics"]["revenue"] == "conflicting_amounts"


def test_identical_values_are_collapsed_with_trace():
    """동일 금액 복수 항목 통합 기록"""

    first = _row()
    second = _row(account_id="ifrs-full_RevenueFromContractsWithCustomers", row_sha256="row2")
    output, manifest = _standardize([first, second])
    assert len(output) == 1
    assert output[0]["account_id"] == "ifrs-full_Revenue"
    assert manifest["repeated_metric_rows"] == {"revenue": 2}


def test_quality_and_scope_rejections():
    """품질 플래그·재무기준·통화 불일치 제외"""

    rows = [_row(quality_flags="invalid_thstrm_amount"),
            _row(fs_div="OFS"), _row(currency="USD"), _row(corp_code="00000000")]
    output, manifest = _standardize(rows)
    assert not output
    assert manifest["rejected_rows"] == {
        "currency_mismatch": 1, "quality_flags": 1, "scope_mismatch": 2,
    }


def test_reject_quarterly_unvalidated_period_basis():
    """분기 금액을 연간 금액으로 오인 방지"""

    with pytest.raises(ValueError, match="사업보고서"):
        standardize_annual_financials(
            [], company=COMPANY, year=2025, report_code="11013", financial_basis="CFS"
        )


def test_separate_basis_is_not_mixed():
    """연결과 별도 금액 분리"""

    rows = [_row(), _row(fs_div="OFS", thstrm_amount="55", row_sha256="row2")]
    output, _ = _standardize(rows)
    assert len(output) == 1
    assert output[0]["fs_div"] == "CFS"
    assert output[0]["amount"] == "97146675"


def test_cli_saves_new_files_without_modifying_source(tmp_path):
    """기존 전체 재무제표 보존·표준 데이터 생성"""

    company_path = tmp_path / "curated" / "companies.csv"
    company_path.parent.mkdir(parents=True)
    with company_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=["corp_code", "corp_name", "stock_code"])
        writer.writeheader()
        writer.writerow(COMPANY)

    originals = []
    for basis in ("CFS", "OFS"):
        source = tmp_path / "curated" / "full_financials" / "2025" / "11011" / "00126380" / f"{basis}.csv"
        source.parent.mkdir(parents=True, exist_ok=True)
        with source.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=list(_row()))
            writer.writeheader()
            writer.writerow(_row(fs_div=basis))
        originals.append((source, source.read_bytes()))

    assert run(["--year", "2025", "--stock-codes", "005930", "--data-dir", str(tmp_path)]) == 0

    for source, initial in originals:
        assert source.read_bytes() == initial
        relative = source.relative_to(tmp_path / "curated" / "full_financials")
        target = tmp_path / "curated" / "standardized_financials" / relative
        with target.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        assert len(rows) == 1
        assert rows[0]["metric_code"] == "revenue"
        report = tmp_path / "manifests" / "standardized_financials" / relative.with_suffix(".json")
        assert json.loads(report.read_text(encoding="utf-8"))["standardized_count"] == 1
