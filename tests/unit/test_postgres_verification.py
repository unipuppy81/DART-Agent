"""PostgreSQL 검증 스크립트의 순수 비교 로직 단위 테스트."""

from decimal import Decimal
import importlib.util
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
SUT = ROOT / "scripts" / "storage" / "verify_financial_quality_postgres.py"
spec = importlib.util.spec_from_file_location("verify_financial_quality_postgres", SUT)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


def _csv():
    return [dict(metric_code="revenue", metric_name="매출액", amount="10000",
                 currency="KRW", period_basis="annual", rcept_no="20260310002820",
                 sj_div="IS", account_id="ifrs-full_Revenue", account_nm="매출액",
                 row_sha256="a" * 64, source_sha256="b" * 64)]


def _db():
    return [{**row, "amount": Decimal(row["amount"])} for row in _csv()]


def test_matching_metric_passes():
    module.compare_metric_rows(_csv(), _db(), label="샘플")


def test_amount_mismatch_fails():
    rows = _db()
    rows[0]["amount"] = Decimal(10001)
    with pytest.raises(module.VerificationError, match="금액 불일치"):
        module.compare_metric_rows(_csv(), rows, label="샘플")


def test_hash_mismatch_fails():
    rows = _db()
    rows[0]["row_sha256"] = "c" * 64
    with pytest.raises(module.VerificationError, match="row_sha256"):
        module.compare_metric_rows(_csv(), rows, label="샘플")


def test_extra_db_metric_fails():
    rows = _db()
    rows.append({**rows[0], "metric_code": "operating_profit"})
    with pytest.raises(module.VerificationError, match="지표 목록 불일치"):
        module.compare_metric_rows(_csv(), rows, label="샘플")


def test_matching_snapshot_passes():
    task = {("00126380", "CFS"): ("pass", "a" * 64)}
    module.compare_snapshot(task, dict(task))


@pytest.mark.parametrize("remote", [
    {},
    {("00126380", "CFS"): ("warning", "a" * 64)},
    {("00126380", "CFS"): ("pass", "b" * 64)},
    {("00126380", "CFS"): ("pass", "a" * 64), ("0", "OFS"): ("fail", "a" * 64)},
])
def test_snapshot_missing_wrong_or_extra_fails(remote):
    local = {("00126380", "CFS"): ("pass", "a" * 64)}
    with pytest.raises(module.VerificationError, match="불일치"):
        module.compare_snapshot(local, remote)
