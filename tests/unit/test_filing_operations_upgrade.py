"""운영 배치·사업 근거 선별·수치 요약 회귀 테스트."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dart_agent.agent.evidence_policy import prioritize_evidence
from dart_agent.agent.evidence_summary import make_summary


def _batch():
    path = Path(__file__).resolve().parents[2] / "scripts/ingestion/run_filing_collection_batches.py"
    spec = importlib.util.spec_from_file_location("safe_multi_batch", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _row(section, content="사업 제품 생산"):
    return {"section_path": section, "excerpt": content}


def test_business_overview_outweighs_market_commentary():
    items = [_row("II. 사업의 내용 / 7. 기타 참고사항", "시장 전망 분기"),
             _row("II. 사업의 내용 / 1. 사업의 개요", "주요 제품 제조 및 판매"),
             _row("II. 사업의 내용 / 2. 주요 제품 및 서비스", "제품 제조 판매")]
    chosen = prioritize_evidence(items, "business", "2025년 사업구조 수익성 비교")
    assert "사업의 개요" in chosen[0]["section_path"]
    assert "주요 제품" in chosen[1]["section_path"]


def test_specific_material_query_does_not_force_overview():
    rows = [_row("II. 사업의 내용 / 3. 원재료 및 생산설비"), _row("II. 사업의 내용 / 1. 사업의 개요")]
    assert prioritize_evidence(rows, "business", "웨이퍼 원재료 공급사") == rows


def test_risk_prefers_risk_management():
    rows = [_row("연결 재무제표 / 주석"), _row("II. 사업의 내용 / 5. 위험관리 및 파생거래")]
    assert "위험관리" in prioritize_evidence(rows, "risk", "신용위험")[0]["section_path"]


def test_invalid_topic_rejected():
    with pytest.raises(ValueError):
        prioritize_evidence([], "other", "질문")


def test_batch_default_is_preview_and_single_run():
    mod = _batch()
    commands = mod.build_commands(batches=4, batch_size=100, execute=False)
    assert len(commands) == 1 and "--execute" not in commands[0]


def test_batch_execute_bounded():
    mod = _batch()
    commands = mod.build_commands(batches=3, batch_size=100, execute=True)
    assert len(commands) == 3 and all("--execute" in x for x in commands)
    with pytest.raises(ValueError):
        mod.build_commands(batches=11, batch_size=100, execute=True)
    with pytest.raises(ValueError):
        mod.build_commands(batches=10, batch_size=500, execute=True)


def test_batch_stops_on_error_and_saves_result(tmp_path):
    mod = _batch()
    calls = []
    def runner(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=1 if len(calls) == 2 else 0)
    status, rows = mod.run_batches(mod.build_commands(batches=5, batch_size=10, execute=True),
                                   runner=runner, log_path=tmp_path / "logs" / "state.jsonl")
    assert status == 1 and len(calls) == 2 and len(rows) == 2
    assert [json.loads(x)["exit_code"] for x in (tmp_path / "logs/state.jsonl").read_text().splitlines()] == [0,1]


def test_batch_keyboard_interrupt_stops_immediately():
    mod = _batch()
    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt()
    code, rows = mod.run_batches(mod.build_commands(batches=3, batch_size=10, execute=True), runner=interrupt)
    assert code == 130 and not rows


def test_summary_has_no_unsupported_risk_rating():
    data = {"report": {"companies": [{"corp_code":"1", "corp_name":"삼성전자"},
                                       {"corp_code":"2", "corp_name":"SK하이닉스"}]},
            "comparisons":[{"status":"compared", "metric":"영업이익률", "higher":"SK하이닉스", "difference_pct_points":"-35.52"}]}
    answer = make_summary(data, [{"corp_code":"1", "topic":"business", "evidence_id":"E01"}])
    assert "35.52%p" in " ".join(answer)
    assert "근거 E01" in " ".join(answer)
    assert "보류" in " ".join(answer)
    assert "더 안전" not in " ".join(answer)
