"""재무분석 Agent: PASS 격리, 계획 제한, 출처 검증, 비교 수치."""
from datetime import date
from decimal import Decimal
import pytest

from dart_agent.agent.analysis_orchestrator import make_agent_plan, run_analysis_agent
from dart_agent.agent.financial_query import Company, QueryError

CORPS = [Company("00126380", "삼성전자", "005930"), Company("00164779", "SK하이닉스", "000660")]
AMOUNTS = {
    "00126380": {"revenue": 100, "operating_profit": 20, "net_income": 10,
                 "total_assets": 300, "total_liabilities": 120, "total_equity": 180,
                 "operating_cash_flow": 15},
    "00164779": {"revenue": 200, "operating_profit": 80, "net_income": 40,
                 "total_assets": 400, "total_liabilities": 160, "total_equity": 240,
                 "operating_cash_flow": 35},
}


class Repo:
    def __init__(self, *, blocked=False, conflicting=False):
        self.blocked = blocked
        self.conflicting = conflicting
        self.calls = 0

    def list_companies(self, as_of):
        assert as_of == date(2026, 12, 21)
        return CORPS

    def financials(self, request):
        self.calls += 1
        if self.blocked:
            return []
        rows = []
        for company in request.companies:
            for code in request.db_metrics:
                if code not in AMOUNTS[company.corp_code]:
                    continue
                rows.append({"corp_code": company.corp_code, "metric_code": code,
                             "amount": Decimal(AMOUNTS[company.corp_code][code]),
                             "currency": "KRW", "fs_div": request.financial_basis,
                             "quality_status": "pass", "rcept_no": "20260310002820",
                             "source_sha256": ("c" if self.conflicting and code == "revenue" else "a") * 64,
                             "row_sha256": "b" * 64})
        return rows

    def quality_statuses(self, request):
        return {c.corp_code: ("warning" if self.blocked else "pass") for c in request.companies}


def test_companies_year_and_basis_are_fixed_before_llm():
    plan = make_agent_plan(Repo(), "삼성전자와 SK하이닉스의 2025년 별도 수익성과 재무건전성 비교")
    assert plan.companies == ("005930", "000660")
    assert plan.year == 2025 and plan.basis == "OFS"
    assert plan.dimensions == ("profitability", "solvency")
    assert plan.planner == "deterministic"


def test_comparison_computed_from_facts():
    repo = Repo()
    output = run_analysis_agent(repo, "삼성전자와 SK하이닉스 2025년 수익성과 재무건전성 비교")
    assert repo.calls == 1
    assert output["tool_calls"]["financial_analysis"] == 1
    assert output["tool_calls"]["llm_plan"] == 0
    margin = next(c for c in output["comparisons"] if c["metric"] == "영업이익률")
    assert margin["difference_pct_points"] == "-20.00"
    assert margin["higher"] == "SK하이닉스"
    assert "https://dart.fss.or.kr/" in output["answer"]


def test_warning_never_leaks_numbers():
    output = run_analysis_agent(Repo(blocked=True), "삼성전자 2025년 수익성 분석")
    assert "20.00%" not in output["answer"]
    assert "계산 불가" in output["answer"]
    assert not output["report"]["companies"][0]["metrics"]


def test_cross_source_ratio_unavailable():
    output = run_analysis_agent(Repo(conflicting=True), "삼성전자 2025년 수익성 분석")
    assert "영업이익률: 계산 불가" in output["answer"]


@pytest.mark.parametrize("q", [
    "삼성전자 2024년 2025년 수익성 비교", "삼성전자 2025년 주가 전망",
    "삼성전자 2025년 연결 별도 재무분석", "삼성전자 내년 성장률 분석",
    "수익성 분석해줘", "삼성전자 2025년 분기 영업이익",
])
def test_unsupported_or_missing_company_rejected(q):
    with pytest.raises(QueryError):
        make_agent_plan(Repo(), q, use_llm=False)


def test_vague_analysis_uses_safe_default_without_model():
    output = run_analysis_agent(Repo(), "삼성전자 2025년 재무분석", use_llm=False)
    assert output["plan"]["dimensions"] == ["profitability", "solvency", "cash_flow"]
    assert output["plan"]["planner"] == "deterministic_default"


def test_llm_cannot_choose_unauthorized_dimension():
    from dart_agent.agent.analysis_orchestrator import _llm_dimensions
    class Reply:
        def raise_for_status(self): pass
        def json(self): return {"done": True, "message": {"content": '{"dimensions":["buy_stocks"]}'}}
    def get(*args, **kwargs):
        class Tags(Reply):
            def json(self): return {"models": [{"name": "qwen3:4b-instruct"}]}
        return Tags()
    assert _llm_dimensions("삼성전자 재무분석", transport_get=get,
                           transport_post=lambda *a, **kw: Reply()) == ("profitability", "solvency", "cash_flow")
