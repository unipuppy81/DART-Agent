"""재무지표 정합성 검증 테스트"""

import pytest

from dart_agent.financial.standardization import standardize_annual_financials
from dart_agent.financial.validation import validate_annual_financials


COMPANY = {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}
ACCOUNTS = (
    ("total_assets", "BS", "ifrs-full_Assets", "자산총계", "1000"),
    ("total_liabilities", "BS", "ifrs-full_Liabilities", "부채총계", "400"),
    ("total_equity", "BS", "ifrs-full_Equity", "자본총계", "600"),
    ("revenue", "CIS", "ifrs-full_Revenue", "매출액", "800"),
    ("operating_profit", "CIS", "dart_OperatingIncomeLoss", "영업이익(손실)", "200"),
    ("net_income", "CIS", "ifrs-full_ProfitLoss", "당기순이익(손실)", "150"),
    ("operating_cash_flow", "CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "영업활동현금흐름", "300"),
    ("investing_cash_flow", "CF", "ifrs-full_CashFlowsFromUsedInInvestingActivities", "투자활동현금흐름", "-100"),
    ("financing_cash_flow", "CF", "ifrs-full_CashFlowsFromUsedInFinancingActivities", "재무활동현금흐름", "-50"),
)


def _dataset():
    """일관된 연결재무제표 모의 데이터"""

    source = []
    for i, (_, statement, account_id, name, amount) in enumerate(ACCOUNTS):
        source.append({
            "corp_code": COMPANY["corp_code"], "corp_name": COMPANY["corp_name"],
            "stock_code": COMPANY["stock_code"], "bsns_year": "2025",
            "reprt_code": "11011", "rcept_no": "20260310002820", "fs_div": "CFS",
            "sj_div": statement, "account_id": account_id, "account_nm": name,
            "account_detail": "-", "thstrm_nm": "제 57 기", "thstrm_amount": amount,
            "currency": "KRW", "source_sha256": "abc123",
            "row_sha256": f"row-{i}", "quality_flags": "",
        })
    standardized, _ = standardize_annual_financials(
        source, company=COMPANY, year=2025, report_code="11011", financial_basis="CFS"
    )
    return source, standardized


def _validate(source, standardized, **kwargs):
    """연간 연결재무제표 검사"""

    return validate_annual_financials(
        source, standardized, company=COMPANY, year=2025,
        report_code="11011", financial_basis="CFS", **kwargs,
    )


def _error_codes(report):
    """오류 코드 추출"""

    return {item["code"] for item in report["issues"] if item["severity"] == "error"}


def test_valid_statement_passes():
    """정상 재무제표와 CIS 손익계정 통과"""

    source, standardized = _dataset()
    report = _validate(source, standardized)
    assert report["status"] == "pass"
    assert report["balance_sheet"] == {"status": "matched", "difference_won": "0"}
    assert report["standardized_count"] == 9


def test_balance_sheet_mismatch_fails():
    """자산 합계 불일치 탐지"""

    source, standardized = _dataset()
    source[0]["thstrm_amount"] = "1001"
    next(row for row in standardized if row["metric_code"] == "total_assets")["amount"] = "1001"
    report = _validate(source, standardized)
    assert "balance_sheet_mismatch" in _error_codes(report)


def test_cross_basis_source_fails():
    """연결·별도 혼합 탐지"""

    source, standardized = _dataset()
    standardized[0]["fs_div"] = "OFS"
    report = _validate(source, standardized)
    assert {"scope_mismatch", "lineage_mismatch"} <= _error_codes(report)


def test_duplicate_metric_fails():
    """중복 표준지표 탐지"""

    source, standardized = _dataset()
    standardized.append(standardized[0].copy())
    assert "duplicate_metric" in _error_codes(_validate(source, standardized))


def test_forged_amount_fails():
    """금액 변조 탐지"""

    source, standardized = _dataset()
    standardized[0]["amount"] = "9999"
    codes = _error_codes(_validate(source, standardized))
    assert "amount_mismatch" in codes
    assert "mapping_value_mismatch" in codes


def test_missing_source_reference_fails():
    """원본 행 연결 누락 탐지"""

    source, standardized = _dataset()
    standardized[0]["row_sha256"] = "not-present"
    assert "missing_source_row" in _error_codes(_validate(source, standardized))


def test_raw_hash_and_missing_file(tmp_path):
    """API 원본 파일 존재·변조 검증"""

    source, standardized = _dataset()
    assert "raw_missing" in _error_codes(_validate(source, standardized, raw_dir=tmp_path))
    (tmp_path / "abc123.json").write_bytes(b"tampered")
    codes = _error_codes(_validate(source, standardized, raw_dir=tmp_path))
    assert "raw_hash_mismatch" in codes


def test_period_label_mismatch_fails():
    """당기 기간 표기 충돌 탐지"""

    source, standardized = _dataset()
    source[0]["thstrm_nm"] = "제 56 기"
    assert "period_label_mismatch" in _error_codes(_validate(source, standardized))


def test_missing_metrics_warns():
    """지원 데이터가 없는 계정은 경고"""

    source, standardized = _dataset()
    source = [row for row in source if row["account_nm"] != "영업활동현금흐름"]
    standardized = [row for row in standardized if row["metric_code"] != "operating_cash_flow"]
    report = _validate(source, standardized)
    assert report["status"] == "warning"
    assert "operating_cash_flow" in report["missing_metrics"]


def test_conflicting_account_rule_fails():
    """충돌 계정의 임의 선택 차단"""

    source, standardized = _dataset()
    source.append({**source[3], "row_sha256": "other-revenue", "thstrm_amount": "900"})
    standardized = [row for row in standardized if row["metric_code"] != "revenue"]
    report = _validate(source, standardized)
    assert "ambiguous_metrics" in _error_codes(report)


def test_reject_quarterly():
    """연간 기준 외 보고서 차단"""

    source, standardized = _dataset()
    with pytest.raises(ValueError, match="사업보고서"):
        validate_annual_financials(source, standardized, company=COMPANY,
                                   year=2025, report_code="11013", financial_basis="CFS")
