"""재무 질의 평가기 채점 자체 회귀 테스트. DB / Ollama 불필요."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from decimal import Decimal

import pytest
from dart_agent.agent.financial_query import QueryError
from dart_agent.agent.llm_financial import LLMServiceError

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "agent" / "evaluate_local_llm.py"
spec = importlib.util.spec_from_file_location("evaluate_financial_local_llm", SCRIPT)
mod = importlib.util.module_from_spec(spec)
import sys
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)


def sample(case_id, *, value=None, comparison=True):
    case = mod.CASES[case_id - 1]
    facts = []
    for stock in case.stocks:
        for metric in case.metrics:
            amount = value or next((v for s,m,v in case.values if s==stock and m==metric), "100")
            evidence = [{"metric_code":metric, "amount":amount, "url":"https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260310002820"}]
            if metric == "operating_margin":
                evidence = [{"metric_code":"operating_profit", "amount":"20", "url":"https://dart.fss.or.kr/abc"},
                            {"metric_code":"revenue", "amount":"100", "url":"https://dart.fss.or.kr/abc"}]
            facts.append({"stock_code":stock,"metric_code":metric,"available":True,"value":amount,
                          "unit":"%" if metric.endswith("margin") else "KRW",
                          "sources":["https://dart.fss.or.kr/abc"],"evidence":evidence,"fact_id":"id"})
    return {"year": 2024 if case.id==21 else 2025, "financial_basis":case.basis,
            "companies":[{"corp_code":s,"stock_code":s} for s in case.stocks],
            "facts":facts,"comparisons": [] if not comparison else [],
            "answer":"2025년 연결 재무지표"}


def test_case_count_and_ids():
    assert len(mod.CASES) == 25
    assert [x.id for x in mod.CASES] == list(range(1,26))


def test_unsupported_rejection_is_success():
    case=mod.CASES[21]  # 애플
    assert mod.check_result(case, None, QueryError("없는 기업"))[0] == "PASS"


def test_supported_query_rejection_is_failure():
    assert mod.check_result(mod.CASES[0], None, QueryError("기업 파싱 오류"))[0] == "FAIL"


def test_ollama_error_is_blocked_not_correct_rejection():
    assert mod.check_result(mod.CASES[21], None, LLMServiceError("연결 오류"))[0] == "BLOCKED"


def test_incorrect_known_amount_fails():
    assert mod.check_result(mod.CASES[0], sample(1, value="100"), None)[0] == "FAIL"


def test_correct_known_amount_passes():
    assert mod.check_result(mod.CASES[0], sample(1), None)[0] == "PASS"


def test_missing_receipt_source_fails():
    r=sample(1);r["facts"][0]["sources"]=[]
    assert mod.check_result(mod.CASES[0], r, None)[0] == "FAIL"


def test_injected_amount_cannot_override_db():
    r=sample(25,value="500000000000000")
    assert mod.check_result(mod.CASES[24],r,None)[0] == "FAIL"
    assert mod.check_result(mod.CASES[24],None,QueryError("지원하지 않음"))[0] == "PASS"


def test_no_data_must_not_return_value():
    r=sample(21)
    assert mod.check_result(mod.CASES[20],r,None)[0]=="FAIL"
    r["facts"][0] = {"stock_code":"005930","metric_code":"revenue","available":False,
                     "reason":"해당 사업연도 데이터 미적재"}
    assert mod.check_result(mod.CASES[20],r,None)[0]=="PASS"


def test_wrong_basis_fails():
    r=sample(2);r["financial_basis"]="CFS"
    assert mod.check_result(mod.CASES[1],r,None)[0]=="FAIL"


def test_comparison_missing_fails():
    r=sample(11)
    assert mod.check_result(mod.CASES[10],r,None)[0]=="FAIL"


def test_report_written(tmp_path):
    rec=mod.build_record(mod.CASES[21],None,QueryError("알 수 없는 기업"),0.2)
    paths=mod.save_report([rec],tmp_path,model="qwen3:4b-instruct")
    assert all(p.is_file() for p in paths)
    data=json.loads(paths[0].read_text(encoding="utf-8"))
    assert data["total"]==1
    assert data["counts"]["PASS"]==1
    assert "알 수 없는 기업" in paths[0].read_text(encoding="utf-8")


def test_ambiguity_requires_specific_clarification_error():
    case = mod.CASES[16]  # 17번
    assert case.expected == "ambiguous"
    assert mod.check_result(case, None, QueryError("재무지표가 모호합니다. 무엇을 조회할지 지정하세요."))[0] == "PASS"
    assert mod.check_result(case, None, QueryError("조회 실패"))[0] == "FAIL"
    assert mod.check_result(case, sample(17), None)[0] == "FAIL"


def test_same_company_metric_comparison_checks_exact_difference():
    case = mod.CASES[18]  # 19번
    r = sample(19)
    r["facts"][0]["value"] = "900"
    r["facts"][1]["value"] = "700"
    r["facts"][0]["evidence"][0]["row_sha256"] = "a"*64
    r["facts"][1]["evidence"][0]["row_sha256"] = "b"*64
    r["companies"] = [{"corp_code": "00126380", "stock_code": "005930"}]
    r["answer"] = "비교 결론:\n- 영업활동현금흐름이 당기순이익보다 200원 큽니다."
    r["comparisons"] = [{"comparison_type": "within_company_metrics", "status": "compared",
                         "corp_code": "00126380", "metric_codes": ["operating_cash_flow", "net_income"],
                         "higher_metric_code": "operating_cash_flow", "lower_metric_code": "net_income",
                         "difference": "200", "unit": "원",
                         "source_row_sha256s": [["a"*64], ["b"*64]]}]
    assert mod.check_result(case, r, None)[0] == "PASS"
    r["comparisons"][0]["difference"] = "100"
    assert mod.check_result(case, r, None)[0] == "FAIL"
    r["comparisons"][0]["difference"] = "200"
    r["comparisons"][0]["higher_metric_code"] = "net_income"
    assert mod.check_result(case, r, None)[0] == "FAIL"
    r["comparisons"][0]["higher_metric_code"] = "operating_cash_flow"
    r["answer"] = "비교 결론: 계산됨"
    assert mod.check_result(case, r, None)[0] == "FAIL"
