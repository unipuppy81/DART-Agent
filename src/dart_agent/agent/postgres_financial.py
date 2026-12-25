"""PostgreSQL의 승인된 재무지표 View를 조회하는 읽기 전용 도구."""

from __future__ import annotations

from datetime import date
from typing import Any

from dart_agent.agent.financial_query import Company, DB_METRICS, MAX_COMPANIES, QueryError, Request


class PostgresFinancialRepository:
    """SQL 템플릿과 바인딩 인자만 사용."""

    def __init__(self, connection: Any):
        self.connection = connection

    def _rows(self, statement: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        from psycopg.rows import dict_row
        with self.connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(statement, params)
            return cursor.fetchall()

    def list_companies(self, as_of: date) -> list[Company]:
        """정형 품질 기록에 있는 기업만 후보로 사용."""

        rows = self._rows("""
            SELECT DISTINCT corp_code, corp_name, stock_code
            FROM dart.financial_quality
            WHERE as_of_date = %s AND reprt_code = '11011'
            ORDER BY corp_name, stock_code, corp_code
        """, (as_of,))
        return [Company(str(r["corp_code"]), str(r["corp_name"]), str(r["stock_code"]))
                for r in rows]

    def financials(self, request: Request) -> list[dict[str, Any]]:
        """승인된 View 이외의 지표/품질 상태를 조회하지 않는다."""

        if not set(request.db_metrics) <= DB_METRICS:
            raise QueryError("허용되지 않은 재무지표입니다.")
        if request.financial_basis not in {"CFS", "OFS"}:
            raise QueryError("재무제표 기준이 올바르지 않습니다.")
        corp_codes = [c.corp_code for c in request.companies]
        if not corp_codes or len(corp_codes) > MAX_COMPANIES:
            raise QueryError(f"한 번에 최대 {MAX_COMPANIES}개 기업만 조회 가능합니다.")
        return self._rows("""
            SELECT corp_code, corp_name, stock_code, fs_div,
                   metric_code, metric_name, amount, currency,
                   rcept_no, row_sha256, source_sha256, quality_status, period_basis
            FROM dart.financial_queryable_metrics
            WHERE as_of_date = %s AND bsns_year = %s
              AND fs_div = %s
              AND corp_code = ANY(%s::text[])
              AND metric_code = ANY(%s::text[])
              AND reprt_code = %s
            ORDER BY corp_code, metric_code
        """, (request.as_of, request.year, request.financial_basis,
               corp_codes, list(request.db_metrics), request.report_code))

    def quality_statuses(self, request: Request) -> dict[str, str]:
        """지표가 없을 때 격리·경고·자료없음 이유를 반환."""

        rows = self._rows("""
            SELECT q.corp_code, q.status,
                   (a.validation_sha256 = q.validation_sha256) AS warning_approved
            FROM dart.financial_quality q
            LEFT JOIN dart.financial_warning_approval a
              USING (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
            WHERE q.as_of_date = %s AND q.bsns_year = %s
              AND q.reprt_code = %s AND q.fs_div = %s
              AND q.corp_code = ANY(%s::text[])
        """, (request.as_of, request.year, request.report_code, request.financial_basis,
               [c.corp_code for c in request.companies]))
        return {str(r["corp_code"]): (
            "warning_approved" if r["status"] == "warning" and r["warning_approved"]
            else str(r["status"]) ) for r in rows}

    def passed_metrics(self, as_of: date, year: int) -> list[dict[str, Any]]:
        """검증을 통과한 모든 상장사의 연간 지표."""
        return self._rows("""
            SELECT corp_code, corp_name, stock_code, fs_div, metric_code, amount,
                   rcept_no, row_sha256, source_sha256
            FROM dart.financial_queryable_metrics
            WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = '11011'
              AND quality_status = 'pass'
            ORDER BY corp_code, fs_div, metric_code
        """, (as_of, year))

    def passed_sources(self, as_of: date, year: int) -> dict[tuple[str, str], str]:
        """검증을 통과한 회사·재무기준별 원본 해시."""
        rows = self._rows("""
            SELECT corp_code, fs_div, source_sha256
            FROM dart.financial_quality
            WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = '11011' AND status = 'pass'
        """, (as_of, year))
        return {(str(r["corp_code"]), str(r["fs_div"])): str(r["source_sha256"]).strip() for r in rows}
