"""표본 검수표 추출과 일치율 계산 테스트."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[2] / "scripts" / "evaluation" / "sample_agreement.py"
spec = importlib.util.spec_from_file_location("sample_agreement", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def _rows():
    return [{"case_id": f"C{i % 5}", "chunk_id": str(i), "question": "질문", "text": "본문",
             "section_path": "절", "ai_label": "1" if i < 10 else "0", "basis": "AI 직접 판정"}
            for i in range(30)]


def test_sample_is_blind_and_balanced():
    sheet, key = module.draw_sample(_rows(), 5, seed=1)
    assert [k["ai_label"] for k in key].count("1") == 5 and len(sheet) == 10
    assert all("ai_label" not in row and row["human_label"] == "" for row in sheet)


def test_agreement_requires_all_labels_and_scores():
    sheet, key = module.draw_sample(_rows(), 5, seed=1)
    with pytest.raises(ValueError):
        module.agreement(sheet, key)
    answers = {k["sample_id"]: k["ai_label"] for k in key}
    for row in sheet:
        row["human_label"] = answers[row["sample_id"]]
    result = module.agreement(sheet, key)
    assert result["weighted"] == pytest.approx(1.0) and result["kappa"] == pytest.approx(1.0)
