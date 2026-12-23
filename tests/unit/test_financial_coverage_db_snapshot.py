"""재무 데이터 운영 PostgreSQL 조회 구문의 매핑·매개변수 검사."""

from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "operations" / "audit_financial_coverage.py"


def _module():
    spec = importlib.util.spec_from_file_location("financial_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.description = []
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=()):
        self.connection.calls.append((sql, params))
        if "WITH stored AS" in sql:
            values = {"corp_code": "00126380", "fs_div": "CFS", "status": "pass",
                      "validation_sha256": "f" * 64, "metric_count": 4,
                      "queryable_count": 4, "warning_approved": None}
        elif "pg_total_relation_size" in sql:
            values = {"bytes": 1234}
        else:
            values = {"metric_code": "revenue", "amount": 1000}
        self.description = [type("Col", (), {"name": key}) for key in values]
        self.rows = [tuple(values.values())]

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self):
        self.calls = []

    def cursor(self):
        return FakeCursor(self)


def test_snapshot_uses_read_only_selects_and_scope_parameters():
    module = _module()
    connection = FakeConnection()
    db, size, latencies = module.query_snapshot(connection, "20261221", 2025, "11011")
    assert db[("00126380", "CFS")].status == "pass"
    assert db[("00126380", "CFS")].metric_count == 4
    assert size == 1234
    assert len(latencies) == 5
    assert len(connection.calls) == 7
    assert connection.calls[0][1] == (date(2026, 12, 21), 2025, "11011") * 3
    for query, _ in connection.calls:
        assert query.strip().upper().startswith(("SELECT", "WITH"))
        assert "INSERT " not in query.upper()
        assert "UPDATE " not in query.upper()
        assert "DELETE " not in query.upper()


def test_snapshot_explicit_approval_join_avoids_ambiguous_using_columns():
    """CTE 중복 열(corp_code/fs_div)에서 USING 조인은 PostgreSQL 오류를 발생시킴."""
    module = _module()
    sql = module.QUALITY_SQL
    assert "LEFT JOIN dart.financial_warning_approval a" in sql
    assert "USING (" not in sql.upper()
    for column in ("as_of_date", "bsns_year", "reprt_code", "corp_code", "fs_div"):
        assert f"a.{column} = q.{column}" in sql
    assert "WHERE q.as_of_date = %s" in sql
    assert sql.count("%s") == 9
