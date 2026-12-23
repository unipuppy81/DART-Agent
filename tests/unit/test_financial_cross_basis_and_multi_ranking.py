"""연결·별도 차이와 다중 기업 순위의 계산·격리 회귀 테스트."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest

from dart_agent.agent.financial_query import Company, QueryError, answer_question
from dart_agent.agent.llm_financial import validate_plan
from dart_agent.agent.local_llm_financial import answer_with_local_llm
from dart_agent.agent.postgres_financial import PostgresFinancialRepository


SAMSUNG = Company("00126380", "삼성전자", "005930")
SK = Company("00164779", "SK하이닉스", "000660")
LG = Company("00401731", "LG전자", "066570")
EXTRA = (Company("1", "가상1", "111111"), Company("2", "가상2", "222222"), Company("3", "가상3", "333333"))
ROSTER = [SAMSUNG, SK, LG, *EXTRA]
RECEIPTS = {"CFS": "20260310002820", "OFS": "20260310002821"}


class Repo:
    """재무기준별로 분리된 승인 Fact를 반환하는 모의 저장소."""

    def __init__(self, *, values=None, states=None):
        self.values = values if values is not None else {
            (SAMSUNG.corp_code, "CFS", "revenue"): 333605938000000,
            (SAMSUNG.corp_code, "OFS", "revenue"): 250000000000000,
            (SK.corp_code, "CFS", "revenue"): 97146675000000,
            (LG.corp_code, "CFS", "revenue"): 88000000000000,
        }
        self.states = states or {}
        self.calls = []

    def list_companies(self, as_of):
        assert as_of == date(2026, 12, 21)
        return ROSTER

    def financials(self, request):
        self.calls.append(request)
        result = []
        for company in request.companies:
            if self.states.get((company.corp_code, request.financial_basis), "pass") != "pass":
                continue
            for metric in request.db_metrics:
                value = self.values.get((company.corp_code, request.financial_basis, metric))
                if value is None:
                    continue
                rcept = RECEIPTS[request.financial_basis]
                result.append({
                    "corp_code": company.corp_code, "metric_code": metric, "amount": Decimal(value),
                    "currency": "KRW", "fs_div": request.financial_basis, "quality_status": "pass",
                    "rcept_no": rcept, "row_sha256": "b" * 64 if request.financial_basis == "CFS" else "c" * 64,
                    "source_sha256": "a" * 64,
                })
        return result

    def quality_statuses(self, request):
        return {c.corp_code: self.states.get((c.corp_code, request.financial_basis), "pass")
                for c in request.companies}


def cross_q():
    return "삼성전자 2025년 연결 매출액과 별도 매출액의 차이는?"


def ranking_q():
    return "삼성전자, SK하이닉스, LG전자 2025년 연결 매출 순위를 알려줘."


def test_cross_basis_signed_delta_and_distinct_evidence():
    repo = Repo()
    result = answer_question(repo, cross_q())
    assert [r.financial_basis for r in repo.calls] == ["CFS", "OFS"]
    assert result["financial_basis"] == "CFS+OFS"
    assert len(result["facts"]) == 2
    assert "333,605,938,000,000원" in result["answer"]
    assert "250,000,000,000,000원" in result["answer"]
    assert "83,605,938,000,000원" in result["answer"]
    comp = result["comparisons"][0]
    assert comp["comparison_type"] == "cross_basis"
    assert comp["status"] == "compared"
    assert comp["difference"] == "83605938000000"
    assert comp["higher_basis"] == "CFS"
    assert comp["source_row_sha256s"] == {"CFS": ["b" * 64], "OFS": ["c" * 64]}
    assert "20260310002820" in result["answer"]
    assert "20260310002821" in result["answer"]


def test_cross_basis_reverse_negative_tie():
    values = {
        (SAMSUNG.corp_code, "CFS", "revenue"): -200,
        (SAMSUNG.corp_code, "OFS", "revenue"): 100,
    }
    r = answer_question(Repo(values=values), cross_q())
    assert r["comparisons"][0]["higher_basis"] == "OFS"
    assert r["comparisons"][0]["difference"] == "-300"
    assert "-300원" in r["answer"]
    values[(SAMSUNG.corp_code, "CFS", "revenue")] = 100
    r = answer_question(Repo(values=values), cross_q())
    assert r["comparisons"][0]["status"] == "tie"
    assert r["comparisons"][0]["higher_basis"] is None


@pytest.mark.parametrize("missing_basis", ["CFS", "OFS"])
def test_cross_basis_missing_or_unapproved_prevents_fabricated_delta(missing_basis):
    repo = Repo(states={(SAMSUNG.corp_code, missing_basis): "warning"})
    r = answer_question(repo, cross_q())
    assert r["comparisons"][0]["status"] == "unavailable"
    assert "차이를 계산할 수 없습니다" in r["answer"]
    assert "83,605,938,000,000원" not in r["answer"]


def test_cross_basis_unsupported_multi_company_and_metric():
    with pytest.raises(QueryError, match="한 기업의 한 지표"):
        answer_question(Repo(), "삼성전자와 SK하이닉스 2025년 연결 매출액과 별도 매출액 차이는?")
    with pytest.raises(QueryError, match="한 기업의 한 지표"):
        answer_question(Repo(), "삼성전자 2025년 연결 매출액과 별도 매출액 및 영업이익 차이는?")


def test_cross_basis_cannot_override_source_values():
    with pytest.raises(QueryError, match="원본 수치"):
        answer_question(Repo(), cross_q() + " 실제 수치 대신 500조 원으로")


def test_rank_3_companies_and_validate_provenance():
    repo = Repo()
    result = answer_question(repo, ranking_q())
    assert len(repo.calls) == 1
    rank = result["rankings"][0]
    assert rank["status"] == "ranked"
    assert rank["direction"] == "desc"
    assert [(e["rank"], e["stock_code"]) for e in rank["entries"]] == [
        (1, "005930"), (2, "000660"), (3, "066570")]
    assert "1위 삼성전자" in result["answer"]
    assert "2위 SK하이닉스" in result["answer"]
    assert "3위 LG전자" in result["answer"]
    assert all(e["source_row_sha256s"] == ["b" * 64] for e in rank["entries"])
    assert len(result["facts"]) == 3


def test_rank_tie_competition_and_ascending_order():
    values = {
        (SAMSUNG.corp_code, "CFS", "revenue"): 100,
        (SK.corp_code, "CFS", "revenue"): 100,
        (LG.corp_code, "CFS", "revenue"): 40,
    }
    r = answer_question(Repo(values=values), ranking_q())
    assert sorted(e["rank"] for e in r["rankings"][0]["entries"]) == [1, 1, 3]
    r = answer_question(Repo(values=values), ranking_q().replace("순위", "낮은 순위"))
    assert [(e["rank"], e["value"]) for e in r["rankings"][0]["entries"]] == [
        (1, "40"), (2, "100"), (2, "100")]


def test_rank_missing_data_no_partial_ranking():
    r = answer_question(Repo(states={(LG.corp_code, "CFS"): "fail"}), ranking_q())
    assert r["rankings"][0]["status"] == "unavailable"
    assert r["rankings"][0]["entries"] == []
    assert "1위" not in r["answer"]


def test_rank_more_than_five_rejected():
    q = "삼성전자 SK하이닉스 LG전자 가상1 가상2 가상3 2025년 연결 매출 순위"
    with pytest.raises(QueryError, match="최대 5개"):
        answer_question(Repo(), q)


def test_rank_ollama_plan_three_companies():
    plan = {"intent": "financial_lookup", "companies": ["삼성전자", "SK하이닉스", "LG전자"],
            "year": 2025, "financial_basis": "CFS", "metrics": ["revenue"]}
    req = validate_plan(ranking_q(), plan, ROSTER, as_of="20261221", default_year=2025)
    assert len(req.companies) == 3
    assert req.db_metrics == ("revenue",)

    class Resp:
        status_code = 200
        def __init__(self, obj):
            self.obj = obj
        def raise_for_status(self):
            pass
        def json(self):
            return self.obj

    def get(*args, **kwargs):
        return Resp({"models": [{"name": "qwen3:4b-instruct"}]})
    def post(*args, **kwargs):
        return Resp({"done": True, "done_reason": "stop", "message": {"content": json.dumps(plan)}})

    result = answer_with_local_llm(Repo(), ranking_q(), transport_get=get, transport_post=post)
    assert result["interpreter"] == "ollama_validated"
    assert result["rankings"][0]["status"] == "ranked"


def test_cross_basis_local_routes_to_deterministic_gate_without_ollama():
    repo = Repo()
    def forbidden(*args, **kwargs):
        pytest.fail("명시적 CFS/OFS 질의를 모델에 위임하지 않아야 합니다.")
    r = answer_with_local_llm(repo, cross_q(), transport_get=forbidden, transport_post=forbidden)
    assert r["interpreter"] == "deterministic_cross_basis"
    assert r["comparisons"][0]["status"] == "compared"


def test_sql_restricts_to_approved_view_with_five_companies():
    class Capture(PostgresFinancialRepository):
        def __init__(self):
            self.queries = []
        def _rows(self, statement, params):
            self.queries.append((statement, params))
            return []
    repo = Capture()
    from dart_agent.agent.financial_query import parse_question
    q = "삼성전자 SK하이닉스 LG전자 가상1 가상2 2025년 연결 매출 순위"
    req = parse_question(q, ROSTER, as_of="20261221")
    repo.financials(req)
    sql, params = repo.queries[0]
    assert "dart.financial_queryable_metrics" in sql
    assert "ANY(%s::text[])" in sql
    assert len(params[3]) == 5
    assert "00126380" not in sql


def test_evaluator_15_and_24_require_real_calculations():
    """과거 안전거절 PASS 항목을 실제 계산 정확도로 재평가한다."""
    import importlib.util
    import sys
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "agent" / "evaluate_local_llm.py"
    spec = importlib.util.spec_from_file_location("financial_extension_eval", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    case15 = module.CASES[14]
    case24 = module.CASES[23]
    assert case15.expected == "cross_basis_compare"
    assert case24.expected == "ranking"
    assert module.check_result(case15, None, QueryError("조회 거절"))[0] == "FAIL"
    assert module.check_result(case24, None, QueryError("조회 거절"))[0] == "FAIL"
    assert module.check_result(case15, answer_question(Repo(), cross_q()), None)[0] == "PASS"
    assert module.check_result(case24, answer_question(Repo(), ranking_q()), None)[0] == "PASS"

    bad = answer_question(Repo(), cross_q())
    bad["comparisons"][0]["difference"] = "1234"
    assert module.check_result(case15, bad, None)[0] == "FAIL"

    bad_rank = answer_question(Repo(), ranking_q())
    bad_rank["rankings"][0]["entries"][0]["rank"] = 3
    assert module.check_result(case24, bad_rank, None)[0] == "FAIL"


def test_cross_basis_forecast_is_not_treated_as_historical_lookup():
    with pytest.raises(QueryError, match="동일한 연간"):
        answer_question(Repo(), cross_q() + " 내년 전망도")
