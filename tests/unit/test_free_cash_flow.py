"""잉여현금흐름 계산과 원본 확인."""
import hashlib
import json
from decimal import Decimal

import pytest

from dart_agent.agent.free_cash_flow import _CAPEX, add_fcf, mentions_fcf, read_capex


def _save(tmp_path, *amounts):
    rows = [{"sj_div": "CF", "account_id": _CAPEX, "currency": "KRW", "thstrm_amount": a} for a in amounts]
    content = json.dumps({"list": rows}).encode()
    sha = hashlib.sha256(content).hexdigest()
    folder = tmp_path / "raw" / "full_financials" / "2025" / "11011" / "1" / "CFS"
    folder.mkdir(parents=True)
    (folder / f"{sha}.json").write_bytes(content)
    return sha


@pytest.mark.parametrize("amount", ["300", "-300"])
def test_subtracts_capex_regardless_of_sign(tmp_path, amount):
    sha = _save(tmp_path, amount)
    money = {"1": {"basis": "CFS", "facts": {"operating_cash_flow": {"value": "1000", "source_sha256": sha}}}}
    add_fcf(money, data_dir=tmp_path, year=2025)
    assert Decimal(money["1"]["facts"]["free_cash_flow"]["value"]) == 700


def test_missing_ambiguous_or_changed_source_is_not_used(tmp_path):
    sha = _save(tmp_path, "300", "400")
    assert read_capex(tmp_path, "1", "CFS", 2025, sha) is None
    assert read_capex(tmp_path, "1", "CFS", 2025, "0" * 64) is None


@pytest.mark.parametrize("text", ["얘네 free cash flow", "잉여현금흐름은?", "FCF 알려줘", "잉여 현금 흐름"])
def test_names(text):
    assert mentions_fcf(text)
    assert not mentions_fcf("영업활동현금흐름")
