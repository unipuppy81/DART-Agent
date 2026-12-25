"""PostgreSQL 재무데이터 품질 게이트 및 원본 CSV 일치 검사 (읽기 전용)."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from dart_agent.ingestion.batch_full_financials import load_collection_queue


REPORT_CODE = "11011"
BASES = ("CFS", "OFS")
COMPARE_FIELDS = (
    "metric_code", "metric_name", "currency", "period_basis", "rcept_no",
    "sj_div", "account_id", "account_nm", "row_sha256", "source_sha256",
)


class VerificationError(ValueError):
    """품질 게이트/원본 대조 실패."""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VerificationError(f"검증 JSON 읽기 실패: {path}") from exc
    if not isinstance(payload, dict):
        raise VerificationError(f"검증 JSON 형식 오류: {path}")
    return payload


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def local_snapshot(data_dir: Path, as_of: str, year: int, report_code: str = REPORT_CODE) -> tuple[dict[tuple[str, str], tuple[str, str]], Counter[str], int, dict[str, dict[str, str]]]:
    """선정된 전 기업의 검증 보고서 상태/해시/지표 건수를 확인."""
    companies = load_collection_queue(data_dir, as_of)
    snapshot: dict[tuple[str, str], tuple[str, str]] = {}
    statuses: Counter[str] = Counter()
    metric_total = 0
    lookup: dict[str, dict[str, str]] = {}
    for company in companies:
        stock_code = company["stock_code"]
        if stock_code in lookup:
            raise VerificationError(f"종목코드 중복: {stock_code}")
        lookup[stock_code] = company
        for basis in BASES:
            path = (data_dir / "manifests" / "financial_validation" / str(year)
                    / report_code / company["corp_code"] / f"{basis}.json")
            report = _read_json(path)
            for field, expected in (("corp_code", company["corp_code"]),
                                    ("bsns_year", year), ("reprt_code", report_code),
                                    ("fs_div", basis)):
                if report.get(field) != expected:
                    raise VerificationError(f"{path}: {field} 불일치")
            status = report.get("status")
            if status not in {"pass", "warning", "fail", "no_data"}:
                raise VerificationError(f"{path}: 알 수 없는 상태 {status}")
            statuses[status] += 1
            if status in ("pass", "warning"):
                count = report.get("standardized_count")
                if type(count) is not int or count < 1:
                    raise VerificationError(f"{path}: 표준지표 건수 불일치")
                metric_total += count
            snapshot[company["corp_code"], basis] = (status, _sha256(path))
    return snapshot, statuses, metric_total, lookup


def compare_snapshot(local: dict[tuple[str, str], tuple[str, str]],
                     remote: dict[tuple[str, str], tuple[str, str]]) -> None:
    """DB에 누락/초과 작업 또는 원본 검증 보고서와 다른 상태가 없도록 검사."""
    missing = sorted(set(local) - set(remote))
    unexpected = sorted(set(remote) - set(local))
    changed = sorted(key for key in set(local) & set(remote) if local[key] != remote[key])
    if missing or unexpected or changed:
        raise VerificationError(
            f"검증 상태/해시 불일치: DB 누락 {len(missing)}건, 초과 {len(unexpected)}건, "
            f"불일치 {len(changed)}건; 예시 { (missing or unexpected or changed)[:5] }"
        )


def compare_metric_rows(csv_rows: list[dict[str, str]],
                        db_rows: list[dict[str, Any]], *, label: str) -> None:
    """통화/금액/출처 행 해시 포함, 양방향 CSV↔DB 일치 검증."""
    expected: dict[tuple[str, str], dict[str, str]] = {}
    actual: dict[tuple[str, str], dict[str, Any]] = {}
    for row in csv_rows:
        code = row.get("metric_code", "")
        key = (code, row.get("period_basis", ""))
        if not code or key in expected:
            raise VerificationError(f"{label}: CSV 지표 중복/누락 {code}")
        expected[key] = row
    for row in db_rows:
        code = row.get("metric_code", "")
        key = (code, row.get("period_basis", ""))
        if not code or key in actual:
            raise VerificationError(f"{label}: DB 지표 중복/누락 {code}")
        actual[key] = row
    if set(expected) != set(actual):
        raise VerificationError(
            f"{label}: 지표 목록 불일치: CSV만 {sorted(set(expected)-set(actual))}, "
            f"DB만 {sorted(set(actual)-set(expected))}"
        )
    for key, row in expected.items():
        code, target = key[0], actual[key]
        for field in COMPARE_FIELDS:
            if row.get(field, "") != str(target.get(field) or ""):
                raise VerificationError(f"{label}/{code}: {field} 값 불일치")
        try:
            left, right = Decimal(row["amount"]), Decimal(str(target["amount"]))
        except (InvalidOperation, KeyError, TypeError) as exc:
            raise VerificationError(f"{label}/{code}: 금액 형식 불일치") from exc
        if left != right:
            raise VerificationError(f"{label}/{code}: 금액 불일치 CSV={left} DB={right}")


def _get_rows(connection: Any, sql: str, args: tuple[Any, ...]) -> list[dict[str, Any]]:
    """psycopg dict_row를 사용하여 조회."""
    from psycopg.rows import dict_row
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(sql, args)
        return cursor.fetchall()


def _count(connection: Any, sql: str, args: tuple[Any, ...]) -> int:
    return int(_get_rows(connection, sql, args)[0]["count"])


def verify(connection: Any, data_dir: Path, as_of: str, year: int,
           stock_codes: list[str], report_code: str = REPORT_CODE) -> None:
    """읽기 전용으로 상태 스냅샷, 조회 격리, 대표기업 CSV 일치 검사."""
    local, statuses, expected_metrics, companies = local_snapshot(data_dir, as_of, year, report_code)
    base = datetime.strptime(as_of, "%Y%m%d").date()
    scope = (base, year, report_code)
    rows = _get_rows(connection, """
        SELECT corp_code, fs_div, status, validation_sha256
        FROM dart.financial_quality
        WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = %s
    """, scope)
    remote = {(row["corp_code"], row["fs_div"]):
              (row["status"], row["validation_sha256"].strip()) for row in rows}
    if len(rows) != len(remote):
        raise VerificationError("DB 품질 기록에 중복이 있습니다")
    compare_snapshot(local, remote)
    print(f"[PASS] 검증 보고서와 PostgreSQL 상태/해시 일치: {len(local):,}건")
    print(f"       품질 상태 {dict(sorted(statuses.items()))}")

    metric_count = _count(connection, """
        SELECT COUNT(*) FROM dart.financial_metrics
        WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = %s
    """, scope)
    if metric_count != expected_metrics:
        raise VerificationError(f"표준지표 행 수 불일치: 로컬={expected_metrics}, DB={metric_count}")
    print(f"[PASS] 전체 표준지표 적재 행 수: {metric_count:,}행")

    quarantined = _count(connection, """
        SELECT COUNT(*) FROM dart.financial_quarantine
        WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = %s
    """, scope)
    if quarantined != statuses["fail"]:
        raise VerificationError(f"특별관리 누락: 예상 {statuses['fail']}건, DB {quarantined}건")

    unexpected_metrics = _count(connection, """
        SELECT COUNT(*) FROM dart.financial_metrics m
        JOIN dart.financial_quality q
          USING (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
        WHERE m.as_of_date = %s AND m.bsns_year = %s AND m.reprt_code = %s
          AND q.status IN ('fail', 'no_data')
    """, scope)
    if unexpected_metrics:
        raise VerificationError(f"실패/자료없음에 지표가 적재됨: {unexpected_metrics}행")

    wrong_view_states = _count(connection, """
        SELECT COUNT(*) FROM dart.financial_queryable_metrics
        WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = %s
          AND quality_status NOT IN ('pass', 'warning')
    """, scope)
    if wrong_view_states:
        raise VerificationError(f"조회 뷰에 금지된 품질 상태 노출: {wrong_view_states}행")
    invalid_warnings = _count(connection, """
        SELECT COUNT(*) FROM dart.financial_queryable_metrics v
        JOIN dart.financial_quality q
          USING (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
        LEFT JOIN dart.financial_warning_approval a
          USING (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
        WHERE v.as_of_date = %s AND v.bsns_year = %s AND v.reprt_code = %s
          AND q.status = 'warning'
          AND a.validation_sha256 IS DISTINCT FROM q.validation_sha256
    """, scope)
    if invalid_warnings:
        raise VerificationError(f"미승인 경고 지표가 조회 뷰에 노출됨: {invalid_warnings}행")
    queryable_count = _count(connection, """
        SELECT COUNT(*) FROM dart.financial_queryable_metrics
        WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = %s
    """, scope)
    print(f"[PASS] 특별관리 {quarantined}건 격리 / 실패·자료없음 지표 0행 / 미승인 경고 조회 제외")
    print(f"       LLM 조회 가능 지표 {queryable_count:,}행")

    # 기업별 CFS/OFS 2개 재무제표씩: CSV와 안전 조회 뷰를 양방향 대조.
    for stock_code in dict.fromkeys(stock_codes):
        company = companies.get(stock_code)
        if company is None:
            raise VerificationError(f"선정 기업에 없는 종목코드: {stock_code}")
        for basis in BASES:
            corp_code = company["corp_code"]
            status = local[corp_code, basis][0]
            label = f"{company['corp_name']}({stock_code}) {basis}"
            if status != "pass":
                raise VerificationError(f"{label}: 상태가 pass가 아님 ({status})")
            csv_path = (data_dir / "curated" / "standardized_financials" / str(year)
                        / report_code / corp_code / f"{basis}.csv")
            validation_path = (data_dir / "manifests" / "financial_validation" / str(year)
                               / report_code / corp_code / f"{basis}.json")
            digest = _read_json(validation_path).get("standardized_csv_sha256")
            if not csv_path.is_file() or _sha256(csv_path) != digest:
                raise VerificationError(f"{label}: 표준 CSV 해시 불일치")
            with csv_path.open(encoding="utf-8-sig", newline="") as handle:
                csv_rows = list(csv.DictReader(handle))
            db_rows = _get_rows(connection, """
                SELECT metric_code, metric_name, amount, currency, period_basis,
                       rcept_no, sj_div, account_id, account_nm, row_sha256,
                       source_sha256
                FROM dart.financial_queryable_metrics
                WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = %s
                  AND corp_code = %s AND fs_div = %s
            """, (*scope, corp_code, basis))
            compare_metric_rows(csv_rows, db_rows, label=label)
            # 분기 손익은 누적 금액을 표시
            values = {row["metric_code"]: Decimal(str(row["amount"])) for row in db_rows
                      if row["period_basis"] != "quarter"}
            revenue = f"{int(values['revenue']):,}원" if "revenue" in values else "미제공"
            op = f"{int(values['operating_profit']):,}원" if "operating_profit" in values else "미제공"
            print(f"[PASS] {label}: {len(db_rows)}개 지표 CSV=DB 일치")
            print(f"       매출액 {revenue} / 영업이익 {op}")

    print("검증 완료: 모든 검사 통과 (DB 변경 없음)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DART 재무지표 PostgreSQL 적재/조회 검증(읽기 전용)")
    parser.add_argument("--as-of", required=True, help="상장기업 기준일 YYYYMMDD")
    parser.add_argument("--year", required=True, type=int, help="사업연도")
    parser.add_argument("--report-code", default=REPORT_CODE, choices=("11011", "11014"))
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--stock-codes", nargs="+", default=["005930", "000660"],
                        help="CSV와 직접 대조할 종목코드 (기본 삼성전자, SK하이닉스)")
    args = parser.parse_args(argv)
    load_dotenv(dotenv_path=Path.cwd() / ".env")
    dsn = os.getenv("DART_DATABASE_URL", "").strip()
    if not dsn:
        print("DART_DATABASE_URL 환경변수가 필요합니다.", file=sys.stderr)
        return 1
    try:
        import psycopg
    except ImportError:
        print('PostgreSQL 드라이버 필요: pip install "psycopg[binary]>=3.2,<4"', file=sys.stderr)
        return 1
    try:
        with psycopg.connect(dsn, autocommit=True, options="-c default_transaction_read_only=on") as connection:
            verify(connection, args.data_dir, args.as_of, args.year, args.stock_codes,
                   args.report_code)
    except (VerificationError, OSError, ValueError, psycopg.Error) as exc:
        print(f"[FAIL] PostgreSQL 검증 실패: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
