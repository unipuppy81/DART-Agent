"""사건 기록의 PostgreSQL 저장과 조회."""
from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any

from dart_agent.events.records import Event

_COLUMNS = ("rcept_no", "kind", "corp_code", "corp_name", "happened_on", "decided_on", "first_filed_on", "filed_on", "amount",
            "shares", "price", "percent", "method", "purpose", "start_on", "end_on", "issues", "details", "source_sha256")


@dataclass(frozen=True)
class Coverage:
    """수집을 마친 기간."""

    start_on: date
    end_on: date


def replace_events(connection: Any, events: list[Event], coverage: Coverage, company_count: int) -> None:
    """한 트랜잭션에서 전체를 새 기록으로 교체."""
    marks = ", ".join(["%s"] * len(_COLUMNS))
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("DELETE FROM dart.corporate_events")
        cursor.executemany(
            f"INSERT INTO dart.corporate_events ({', '.join(_COLUMNS)}) VALUES ({marks})",
            [tuple(json.dumps(e.details, ensure_ascii=False) if c == "details" else list(e.issues) if c == "issues"
                   else getattr(e, c) for c in _COLUMNS) for e in events])
        cursor.execute(
            "INSERT INTO dart.corporate_event_coverage (id, start_on, end_on, company_count, event_count) VALUES (1, %s, %s, %s, %s) "
            "ON CONFLICT (id) DO UPDATE SET start_on = EXCLUDED.start_on, end_on = EXCLUDED.end_on, "
            "company_count = EXCLUDED.company_count, event_count = EXCLUDED.event_count, loaded_at_utc = NOW()",
            (coverage.start_on, coverage.end_on, company_count, len(events)))


def read_coverage(connection: Any) -> Coverage | None:
    """적재된 기간. 표가 없거나 비었으면 None."""
    if connection.execute("SELECT to_regclass('dart.corporate_event_coverage')").fetchone()[0] is None:
        return None
    row = connection.execute("SELECT start_on, end_on FROM dart.corporate_event_coverage").fetchone()
    return Coverage(*row) if row else None


def find_events(connection: Any, kinds: Iterable[str], start: date, end: date,
                corp_codes: Iterable[str] | None = None) -> list[Event]:
    """기간과 종류에 맞는 사건을 최근 순으로."""
    where, values = "kind = ANY(%s) AND happened_on BETWEEN %s AND %s", [list(kinds), start, end]
    if corp_codes is not None:
        where += " AND corp_code = ANY(%s)"
        values.append(list(corp_codes))
    columns = [c for c in _COLUMNS if c != "happened_on"]
    rows = connection.execute(
        f"SELECT {', '.join(columns)} FROM dart.corporate_events WHERE {where} "
        "ORDER BY happened_on DESC, rcept_no DESC", values).fetchall()
    return [Event(**{**dict(zip(columns, row)), "issues": tuple(row[columns.index("issues")])}) for row in rows]
