"""검증 완료 재무제표 PostgreSQL 적재"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from dart_agent.storage.postgres_quality import prepare_tasks, summarize_tasks, sync_tasks


def main() -> int:
    """미리보기 기본, 실행 시 품질 상태와 지표 반영"""

    parser = argparse.ArgumentParser(description="검증 보고서 기반 PostgreSQL 재무지표 적재")
    parser.add_argument("--as-of", required=True, help="상장기업 기준일 YYYYMMDD")
    parser.add_argument("--year", required=True, type=int, help="사업연도")
    parser.add_argument("--report-code", default="11011", choices=("11011", "11014"))
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--execute", action="store_true", help="실제 DB 반영(기본 미리보기)")
    args = parser.parse_args()
    try:
        tasks = prepare_tasks(args.data_dir, args.as_of, args.year, args.report_code)
    except (ValueError, OSError) as exc:
        print(f"DB 적재 사전검사 실패: {exc}", file=sys.stderr)
        return 1
    stats = summarize_tasks(tasks)
    metrics = sum(len(task.metrics) for task in tasks)
    print(f"사전검사 완료: 작업 {len(tasks)}건, 품질 상태 {stats}, 표준지표 {metrics}행")
    if not args.execute:
        print("미리보기만 실행했습니다. PostgreSQL 반영은 --execute 지정 시 수행합니다.")
        return 0

    load_dotenv(dotenv_path=Path.cwd() / ".env")
    dsn = os.getenv("DART_DATABASE_URL", "").strip()
    if not dsn:
        print("DART_DATABASE_URL 환경변수가 필요합니다.", file=sys.stderr)
        return 1
    try:
        import psycopg
    except ImportError:
        print('PostgreSQL 드라이버가 없습니다: pip install "psycopg[binary]>=3.2,<4"', file=sys.stderr)
        return 1
    schema = Path(__file__).resolve().parents[2] / "infrastructure" / "postgres" / "001_financial_quality.sql"
    try:
        with psycopg.connect(dsn, autocommit=True) as connection:
            with connection.transaction():
                connection.execute(schema.read_text(encoding="utf-8"))
            sync_tasks(connection, tasks)
    except (psycopg.Error, OSError) as exc:
        print(f"DB 적재 실패: {exc}", file=sys.stderr)
        return 1
    print("PostgreSQL 적재 완료: 검증 실패/자료 없음은 상태만 저장, 경고는 승인 전 조회 제외")
    return 0


if __name__ == "__main__":
    sys.exit(main())
