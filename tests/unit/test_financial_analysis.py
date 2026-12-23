from datetime import date
from decimal import Decimal
import pytest
from dart_agent.agent.financial_analysis import analyze_financials, format_analysis, make_plan
from dart_agent.agent.financial_query import Company, QueryError

R = "20260310002820"

class Repo:
    def __init__(self, status="pass", mismatched=False):
        self.status = status
        self.mismatched = mismatched
        self.calls = 0
    def list_companies(self, as_of):
        assert as_of == date(2026, 12, 21)
        return [Company("00126380", "삼성전자", "005930")]
    def financials(self, request):
        self.calls += 1
        if self.status != "pass":
            return []
        source = {"revenue": 100, "operating_profit": 20, "net_income": 10,
                  "total_assets": 300, "total_liabilities": 120,
                  "total_equity": 180, "operating_cash_flow": 15}
        rows = []
        for code in request.db_metrics:
            if code not in source:
                continue
            rows.append({"corp_code": "00126380", "metric_code": code, "amount": Decimal(source[code]),
                         "currency": "KRW", "fs_div": request.financial_basis,
                         "quality_status": "pass", "rcept_no": R,
                         "source_sha256": ("c" if self.mismatched and code == "revenue" else "a") * 64,
                         "row_sha256": "b" * 64})
        return rows
    def quality_statuses(self, request):
        return {"00126380": self.status}

def test_plan_rejects_invalid():
    with pytest.raises(QueryError): make_plan([])
    with pytest.raises(QueryError): make_plan(["삼성전자", "삼성전자"])
    with pytest.raises(QueryError): make_plan(["삼성전자"], basis="BOTH")

def test_report_calculations():
    repo = Repo()
    report = analyze_financials(repo, ["삼성전자"])
    assert repo.calls == 1
    assert report["companies"][0]["ratios"] == {
        "operating_margin_pct": "20.00", "net_margin_pct": "10.00",
        "debt_to_equity_pct": "66.67", "operating_cash_flow_to_net_income_pct": "150.00"}
    assert "출처: https://dart.fss.or.kr" in format_analysis(report)

def test_excludes_nonpass():
    report = analyze_financials(Repo(status="warning"), ["삼성전자"])
    assert report["companies"][0]["metrics"] == {}
    assert all(value is None for value in report["companies"][0]["ratios"].values())

def test_different_sources_cannot_be_mixed():
    report = analyze_financials(Repo(mismatched=True), ["삼성전자"])
    assert report["companies"][0]["ratios"]["operating_margin_pct"] is None
    assert report["companies"][0]["ratios"]["debt_to_equity_pct"] == "66.67"
