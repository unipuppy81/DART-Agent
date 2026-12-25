"""재무계정 공통 매핑 규칙 테스트"""

from __future__ import annotations

import pytest

from dart_agent.financial.account_mapping import METRIC_RULES, MAPPING_VERSION, match_metric, normalize_account_name
from dart_agent.financial.standardization import standardize_annual_financials
from dart_agent.financial.validation import validate_annual_financials


COMPANY = {"corp_code": "00126380", "corp_name": "테스트기업", "stock_code": "005930"}
RULES = {rule.code: rule for rule in METRIC_RULES}


def _row(account_id, name, sj_div, amount="100", **extra):
    """공통 매핑 검증용 행"""

    row = {
        "corp_code": "00126380", "corp_name": "테스트기업", "stock_code": "005930",
        "bsns_year": "2025", "reprt_code": "11011", "rcept_no": "20260310002820",
        "fs_div": "CFS", "sj_div": sj_div, "account_id": account_id,
        "account_nm": name, "account_detail": "-", "thstrm_amount": amount,
        "thstrm_nm": "제 57 기", "currency": "KRW", "source_sha256": "raw-digest",
        "row_sha256": f"sha-{account_id}-{name}-{sj_div}-{amount}", "quality_flags": "",
    }
    row.update(extra)
    return row


def _standardize(rows):
    """사업보고서 표준화"""

    return standardize_annual_financials(
        rows, company=COMPANY, year=2025, report_code="11011", financial_basis="CFS"
    )


@pytest.mark.parametrize("account_id,name,statement,metric", [
    ("dart_OperatingIncomeLoss", "영업손익", "IS", "operating_profit"),
    ("dart_OperatingIncomeLoss", "Ⅴ.영업이익", "CIS", "operating_profit"),
    ("ifrs-full_ProfitLoss", "XI. 당기순이익", "CIS", "net_income"),
    ("ifrs-full_CashFlowsFromUsedInOperatingActivities", "Ⅰ. 영업활동으로인한현금흐름", "CF", "operating_cash_flow"),
    ("ifrs-full_CashFlowsFromUsedInInvestingActivities", "Ⅱ. 투자활동으로인한현금흐름", "CF", "investing_cash_flow"),
    ("ifrs-full_CashFlowsFromUsedInFinancingActivities", "Ⅲ. 재무활동으로인한현금흐름", "CF", "financing_cash_flow"),
])
def test_verified_account_id_handles_company_labels(account_id, name, statement, metric):
    """기업마다 다른 계정명을 동일 지표로 매핑"""

    output, manifest = _standardize([_row(account_id, name, statement)])
    assert len(output) == 1
    assert output[0]["metric_code"] == metric
    assert output[0]["mapping_method"] == "account_id"
    assert manifest["name_fallback_metrics"] == []
    assert MAPPING_VERSION == "2.1.0"


@pytest.mark.parametrize("label", [
    "영업손익", "Ⅴ.영업이익", "V. 영업이익", "5. 영업이익", "영업이익(손실)",
])
def test_strict_name_fallback_variants(label):
    """미분류 ID의 허용된 이름만 보조 매핑"""

    row = _row("-표준계정코드 미사용-", label, "IS")
    output, _ = _standardize([row])
    assert len(output) == 1
    assert output[0]["mapping_method"] == "account_name_fallback"
    assert output[0]["metric_code"] == "operating_profit"


def test_fallback_is_not_a_fuzzy_match():
    """부분 일치만으로 임의 계정 매핑 금지"""

    output, manifest = _standardize([_row("-표준계정코드 미사용-", "영업이익 조정분", "IS")])
    assert output == []
    assert "operating_profit" in manifest["missing_metrics"]


def test_known_unrelated_id_never_uses_name_fallback():
    """다른 표준 ID의 계정명 매핑 금지"""

    output, _ = _standardize([_row("ifrs-full_OtherOperatingExpenses", "영업이익", "IS")])
    assert output == []


def test_wrong_statement_type_rejected():
    """다른 재무제표 유형의 같은 계정ID 제외"""

    row = _row("dart_OperatingIncomeLoss", "영업이익", "CF")
    assert match_metric(row, RULES["operating_profit"]) is None


def test_member_dimensions_rejected():
    """구성원별 재무계정과 본계정 구분"""

    row = _row("ifrs-full_ProfitLoss", "당기순이익", "CIS", account_detail="지배주주 [member]")
    output, _ = _standardize([row])
    assert output == []


def test_equal_amount_uses_id_as_primary():
    """ID·이름 후보 금액이 같으면 ID로 통합"""

    rows = [
        _row("-표준계정코드 미사용-", "영업이익", "IS", row_sha256="fallback"),
        _row("dart_OperatingIncomeLoss", "Ⅴ.영업이익", "CIS", row_sha256="official"),
    ]
    output, manifest = _standardize(rows)
    assert len(output) == 1
    assert output[0]["row_sha256"] == "official"
    assert output[0]["mapping_method"] == "account_id"
    assert manifest["repeated_metric_rows"]["operating_profit"] == 2


def test_different_amounts_do_not_publish():
    """금액 충돌 시 임의로 대표값 선택 금지"""

    rows = [
        _row("dart_OperatingIncomeLoss", "영업손익", "IS", "100"),
        _row("-표준계정코드 미사용-", "영업이익", "CIS", "101"),
    ]
    output, manifest = _standardize(rows)
    assert output == []
    assert manifest["ambiguous_metrics"]["operating_profit"] == "conflicting_amounts"


def test_different_receipts_do_not_publish():
    """공시 접수번호가 다르면 통합 금지"""

    rows = [
        _row("dart_OperatingIncomeLoss", "영업손익", "IS", "100"),
        _row("dart_OperatingIncomeLoss", "영업손익", "CIS", "100", rcept_no="20260310002821"),
    ]
    output, manifest = _standardize(rows)
    assert output == []
    assert manifest["ambiguous_metrics"]["operating_profit"] == "conflicting_receipts"


def test_name_fallback_is_a_quality_warning():
    """계정명 보조 매핑은 명시적 경고로 표시"""

    rows = [_row("-표준계정코드 미사용-", "영업이익", "IS")]
    output, _ = _standardize(rows)
    report = validate_annual_financials(
        rows, output, company=COMPANY, year=2025, report_code="11011", financial_basis="CFS"
    )
    assert report["status"] == "warning"
    assert any(item["code"] == "name_fallback" for item in report["issues"])


def test_name_normalization_does_not_strip_meaningful_suffix():
    """계정명 정규화 시 의미 있는 접미어 보존"""

    assert normalize_account_name("Ⅲ. 재무활동으로인한현금흐름") == "재무활동으로인한현금흐름"
    assert normalize_account_name("영업이익 조정분") != normalize_account_name("영업이익")
