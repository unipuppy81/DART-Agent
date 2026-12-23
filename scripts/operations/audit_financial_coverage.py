"""재무 데이터 운영 KRX·수집 매니페스트·품질 상태·PostgreSQL 읽기 전용 실측."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path
from time import perf_counter

from dotenv import load_dotenv

from dart_agent.operations.financial_coverage import (
    CoverageError, DatabaseRecord, scan_coverage, write_reports,
)


QUALITY_SQL = """
    WITH stored AS (
        SELECT corp_code, fs_div, count(*)::integer AS n
        FROM dart.financial_metrics
        WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = %s
        GROUP BY corp_code, fs_div
    ), visible AS (
        SELECT corp_code, fs_div, count(*)::integer AS n
        FROM dart.financial_queryable_metrics
        WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = %s
        GROUP BY corp_code, fs_div
    )
    SELECT q.corp_code, q.fs_div, q.status,
           q.validation_sha256,
           coalesce(stored.n, 0) AS metric_count,
           coalesce(visible.n, 0) AS queryable_count,
           (a.validation_sha256 = q.validation_sha256) AS warning_approved
    FROM dart.financial_quality q
    LEFT JOIN stored ON q.corp_code = stored.corp_code AND q.fs_div = stored.fs_div
    LEFT JOIN visible ON q.corp_code = visible.corp_code AND q.fs_div = visible.fs_div
    LEFT JOIN dart.financial_warning_approval a
      ON a.as_of_date = q.as_of_date
     AND a.bsns_year = q.bsns_year
     AND a.reprt_code = q.reprt_code
     AND a.corp_code = q.corp_code
     AND a.fs_div = q.fs_div
    WHERE q.as_of_date = %s AND q.bsns_year = %s AND q.reprt_code = %s
"""


def _get_rows(connection, sql, args=()):
    """기본 psycopg 커서 반환을 딕셔너리로 변환."""

    with connection.cursor() as cursor:
        cursor.execute(sql, args)
        columns = [column.name for column in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]


def query_snapshot(connection, as_of: str, year: int, report_code: str):
    """검증 품질 상태·승인 여부·보관/게시 지표 수를 묶어 조회."""

    base = datetime.strptime(as_of, "%Y%m%d").date()
    scope = (base, year, report_code)
    rows = _get_rows(connection, QUALITY_SQL, scope * 3)
    result = {}
    for row in rows:
        key = (row["corp_code"], row["fs_div"])
        if key in result:
            raise CoverageError(f"DB 중복 품질 상태: {key}")
        result[key] = DatabaseRecord(
            status=row["status"], validation_sha256=row["validation_sha256"].strip(),
            metric_count=int(row["metric_count"]),
            queryable_count=int(row["queryable_count"]),
            warning_approved=row["warning_approved"] is True,
        )
    total_bytes = _get_rows(connection, """
        SELECT pg_total_relation_size('dart.financial_quality')
             + pg_total_relation_size('dart.financial_metrics')
             + pg_total_relation_size('dart.financial_warning_approval') AS bytes
    """)[0]["bytes"]
    latencies = []
    for _ in range(5):
        started = perf_counter()
        _get_rows(connection, """
            SELECT metric_code, amount FROM dart.financial_queryable_metrics
            WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = %s LIMIT 10
        """, scope)
        latencies.append(round((perf_counter() - started) * 1000, 3))
    return result, int(total_bytes), latencies


def run(argv: list[str] | None = None) -> int:
    """재무 데이터 운영 커버리지 검사 CLI."""

    parser = argparse.ArgumentParser(description="재무 데이터 운영 전수 수집/품질/게시 커버리지 점검 (DB 읽기 전용)")
    parser.add_argument("--as-of", required=True, help="시장 마스터 기준일 YYYYMMDD")
    parser.add_argument("--year", type=int, required=True, help="재무 사업연도")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--report-code", default="11011", choices=["11011"])
    parser.add_argument("--verify-hashes", action="store_true", help="원본·표준 CSV SHA-256 추가 검사")
    parser.add_argument("--out-dir", type=Path, default=Path("data/reports/financial_coverage"))
    args = parser.parse_args(argv)
    load_dotenv(dotenv_path=Path.cwd() / ".env")
    dsn = os.getenv("DART_DATABASE_URL", "").strip()
    if not dsn:
        print("재무 데이터 운영 점검 중단: DART_DATABASE_URL 환경변수 없음", file=sys.stderr)
        return 1
    try:
        import psycopg
    except ImportError:
        print('PostgreSQL 드라이버 필요: pip install "psycopg[binary]>=3.2,<4"', file=sys.stderr)
        return 1
    try:
        with psycopg.connect(dsn, autocommit=True,
                             options="-c default_transaction_read_only=on",
                             connect_timeout=10) as connection:
            db, db_bytes, latencies = query_snapshot(connection, args.as_of, args.year, args.report_code)
        report, records = scan_coverage(
            args.data_dir, args.as_of, args.year, db,
            report_code=args.report_code, verify_hashes=args.verify_hashes,
            measured_db_bytes=db_bytes, query_latency_ms=latencies,
        )
        paths = write_reports(args.out_dir, report, records)
    except (CoverageError, OSError, ValueError, psycopg.Error) as exc:
        print(f"재무 데이터 운영 점검 실패: {exc}", file=sys.stderr)
        return 1
    counts = report["counts"]
    print(f"재무 데이터 운영 기준일 {args.as_of}, 사업연도 {args.year}, 수집 기업 {report['market']['queue_companies']}개")
    print(f"기대 작업 {report['expected_tasks']}건 / 수집 {counts['collected']}건 / "
          f"검증 {counts['validated']}건 / DB {counts['db_recorded']}건 / "
          f"조회 가능 {counts['queryable_tasks']}건")
    print("품질 상태:", {key.removeprefix("quality:"): value for key, value in counts.items() if key.startswith("quality:")})
    print("조치 현황:", report["actions"])
    print("이상 현황:", report["problems"], f"/ 범위 밖 DB 작업 {len(report['extra_db_tasks'])}건")
    for name, path in paths.items():
        print(f"결과 {name}: {path}")
    # 데이터 부재·미승인은 운영 위험이지만 커버리지 점검 자체의 실패는 아님.
    return 2 if report["problems"] or report["extra_db_tasks"] else 0


if __name__ == "__main__":
    sys.exit(run())
