"""매출액 항목이 없는 금융회사와 영업수익으로 적은 회사의 매핑 규칙"""

from __future__ import annotations

import pytest

from dart_agent.financial.standardization import standardize_annual_financials

COMPANY = {"corp_code": "00126380", "corp_name": "테스트기업", "stock_code": "005930"}
OPERATING = "dart_OperatingIncomeLoss"
UNCLASSIFIED = "-표준계정코드 미사용-"


def _row(account_id, name, amount, *, report_code="11011", detail="-", total="", statement="IS"):
    return {
        "corp_code": "00126380", "stock_code": "005930", "bsns_year": "2025", "reprt_code": report_code,
        "rcept_no": "20260310002820", "fs_div": "CFS", "sj_div": statement, "account_id": account_id,
        "account_nm": name, "account_detail": detail, "thstrm_amount": amount, "thstrm_add_amount": total,
        "currency": "KRW", "source_sha256": "raw", "row_sha256": f"{account_id}-{name}-{amount}-{detail}",
        "quality_flags": "",
    }


def _revenue(rows, report_code="11011"):
    output, manifest = standardize_annual_financials(
        rows, company=COMPANY, year=2025, report_code=report_code, financial_basis="CFS")
    return [r for r in output if r["metric_code"] == "revenue"], manifest


@pytest.mark.parametrize("account_id", [UNCLASSIFIED, "ifrs-full_GrossProfit"])
@pytest.mark.parametrize("expense", ["90000", "-90000"])
def test_operating_revenue_needs_matching_profit(account_id, expense):
    revenue, manifest = _revenue([_row(account_id, "I. 영업수익", "100000"), _row(UNCLASSIFIED, "영업비용", expense),
                                  _row(OPERATING, "영업이익(손실)", "10000")])
    assert (revenue[0]["amount"], revenue[0]["mapping_method"]) == ("100000", "operating_revenue")
    assert "revenue" not in manifest["missing_metrics"] and not manifest["name_fallback_metrics"]


@pytest.mark.parametrize("rows", [
    [("영업수익", "100000"), ("영업비용", "80000")],                          # 영업이익과 맞지 않음
    [("영업수익", "100000")],                                                 # 검산할 비용 없음
    [("영업수익", "100000"), ("영업수익", "120000"), ("영업비용", "90000")],  # 영업수익이 둘
])
def test_unverified_operating_revenue_stays_missing(rows):
    revenue, manifest = _revenue([*(_row(UNCLASSIFIED, name, amount) for name, amount in rows),
                                  _row(OPERATING, "영업이익", "10000")])
    assert not revenue and "revenue" in manifest["missing_metrics"]


def test_standard_revenue_is_never_replaced():
    revenue, _ = _revenue([_row("ifrs-full_Revenue", "매출액", "200000"), _row(UNCLASSIFIED, "영업수익", "100000"),
                           _row(UNCLASSIFIED, "영업비용", "90000"), _row(OPERATING, "영업이익", "10000")])
    assert [r["amount"] for r in revenue] == ["200000"]


def test_quarter_checks_each_period():
    def rows(total):
        return [_row(UNCLASSIFIED, "영업수익", "100000", report_code="11014", total="300000"),
                _row(UNCLASSIFIED, "영업비용", "90000", report_code="11014", total=total),
                _row(OPERATING, "영업이익", "10000", report_code="11014", total="30000")]
    assert {r["period_basis"]: r["amount"] for r in _revenue(rows("270000"), "11014")[0]} == {
        "quarter": "100000", "cumulative": "300000"}
    assert not _revenue(rows("200000"), "11014")[0]


def test_financial_company_has_no_revenue_item():
    bank = [_row("ifrs-full_RevenueFromInterest", "이자수익", "500000"), _row("ifrs-full_InterestExpense", "이자비용", "300000"),
            _row(OPERATING, "영업이익", "100000")]
    revenue, manifest = _revenue(bank)
    assert not revenue and manifest["not_applicable_metrics"] == ["revenue"]
    assert "revenue" not in manifest["missing_metrics"]


@pytest.mark.parametrize("rows", [
    [("ifrs-full_FinanceIncome", "금융수익", "-"), ("ifrs-full_FinanceCosts", "금융비용", "-")],
    [("ifrs-full_InterestExpense", "이자비용", "-")],
    [("ifrs-full_RevenueFromInterest", "이자수익", "주석"), ("ifrs-full_InterestExpense", "이자비용", "주석")],
])
def test_other_companies_still_warn(rows):
    _, manifest = _revenue([_row(i, name, "1000", detail=detail) for i, name, detail in rows])
    assert "revenue" in manifest["missing_metrics"] and not manifest["not_applicable_metrics"]
