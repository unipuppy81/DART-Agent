"""검증 보고서를 기준으로 PostgreSQL 적재 대상을 생성"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from dart_agent.financial.standardization import SUPPORTED_REPORTS, statement_periods
from dart_agent.ingestion.batch_full_financials import load_collection_queue


STATUSES = frozenset({"pass", "warning", "fail", "no_data"})
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class QualityTask:
    """기업·사업연도·재무기준별 적재 레코드"""

    key: tuple[date, int, str, str, str]
    quality: dict[str, Any]
    metrics: tuple[dict[str, Any], ...]


def _json(path: Path) -> dict[str, Any]:
    """필수 검증 파일 조회"""

    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"JSON 파일을 읽을 수 없음: {path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"JSON 형식 오류: {path}")
    return value


def _hash(path: Path) -> str:
    """대용량 파일도 스트리밍 방식으로 해시 확인"""

    digest = hashlib.sha256()
    try:
        with path.open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise ValueError(f"파일을 읽을 수 없음: {path}") from exc
    return digest.hexdigest()


def _require_digest(value: Any, label: str) -> str:
    """원본 해시 형식 확인"""

    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{label}: SHA-256 값 오류")
    return value


def _read_metrics(path: Path, company: dict[str, str], year: int, report_code: str,
                  basis: str, source_hash: str) -> tuple[dict[str, Any], ...]:
    """게시할 표준 지표의 범위·통화·금액 확인"""

    metrics: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    try:
        with path.open(encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file):
                for field, expected in (
                    ("corp_code", company["corp_code"]), ("stock_code", company["stock_code"]),
                    ("bsns_year", str(year)), ("reprt_code", report_code), ("fs_div", basis),
                    ("source_sha256", source_hash),
                    ("currency", "KRW"),
                ):
                    if row.get(field) != expected:
                        raise ValueError(f"{path}: {field} 불일치")
                period_basis = row.get("period_basis", "")
                if period_basis not in dict(statement_periods(report_code, row.get("sj_div", ""))):
                    raise ValueError(f"{path}: period_basis 불일치")
                code = row.get("metric_code", "")
                if not code or (code, period_basis) in seen:
                    raise ValueError(f"{path}: 지표 중복 또는 누락: {code}")
                seen.add((code, period_basis))
                if not row.get("rcept_no") or not row.get("row_sha256"):
                    raise ValueError(f"{path}: 출처 정보 누락")
                try:
                    amount = Decimal(row.get("amount") or "")
                except InvalidOperation as exc:
                    raise ValueError(f"{path}: 금액 형식 오류") from exc
                if not amount.is_finite() or amount != amount.to_integral_value():
                    raise ValueError(f"{path}: KRW 금액의 정수성 오류")
                metrics.append({
                    "metric_code": code, "metric_name": row.get("metric_name", ""),
                    "amount": amount, "currency": "KRW", "period_basis": period_basis,
                    "rcept_no": row["rcept_no"], "sj_div": row.get("sj_div", ""),
                    "account_id": row.get("account_id", ""),
                    "account_nm": row.get("account_nm", ""),
                    "row_sha256": row["row_sha256"], "source_sha256": source_hash,
                })
    except OSError as exc:
        raise ValueError(f"표준 지표 CSV를 읽을 수 없음: {path}") from exc
    if not metrics:
        raise ValueError(f"표준 지표 CSV가 비어 있음: {path}")
    return tuple(metrics)


def _task(data_dir: Path, base: date, company: dict[str, str], year: int,
          report_code: str, basis: str) -> QualityTask:
    """검증 기록과 해시를 검사해 적재 자료 구성"""

    relative = Path(str(year)) / report_code / company["corp_code"] / basis
    report_path = data_dir / "manifests" / "financial_validation" / relative.with_suffix(".json")
    source_path = data_dir / "manifests" / "full_financials" / relative.with_suffix(".json")
    report = _json(report_path)
    source = _json(source_path)
    key = (base, year, report_code, company["corp_code"], basis)
    for field, expected in (
        ("corp_code", company["corp_code"]), ("bsns_year", year),
        ("reprt_code", report_code), ("fs_div", basis),
    ):
        if report.get(field) != expected or source.get(field) != expected:
            raise ValueError(f"{relative}: 검증/수집 기록의 {field} 불일치")
    status = report.get("status")
    if status not in STATUSES:
        raise ValueError(f"{relative}: 알 수 없는 검증 상태 {status}")
    if source.get("status") != ("no_data" if status == "no_data" else "ok"):
        raise ValueError(f"{relative}: 수집 상태와 검증 상태 불일치")
    source_hash = _require_digest(source.get("source_sha256"), str(relative))
    if report.get("source_sha256") != source_hash:
        raise ValueError(f"{relative}: 검증/수집 원본 해시 불일치")
    raw = data_dir / "raw" / "full_financials" / str(year) / report_code / company["corp_code"] / basis / f"{source_hash}.json"
    if _hash(raw) != source_hash:
        raise ValueError(f"{relative}: API 원본 JSON 해시 불일치")

    errors, warnings = report.get("error_count"), report.get("warning_count")
    if (type(errors) is not int or type(warnings) is not int or errors < 0 or warnings < 0):
        raise ValueError(f"{relative}: 오류/경고 건수 오류")
    if ((status == "pass" and (errors or warnings))
            or (status == "warning" and (errors or not warnings))
            or (status == "fail" and not errors)
            or (status == "no_data" and (errors or warnings))):
        raise ValueError(f"{relative}: 검증 상태와 오류/경고 건수 불일치")
    issues = report.get("issues", [])
    if not isinstance(issues, list) or any(
        not isinstance(issue, dict) or issue.get("severity") not in {"error", "warning"}
        or not issue.get("code") for issue in issues
    ):
        raise ValueError(f"{relative}: 오류 이슈 형식 불일치")
    if (sum(issue["severity"] == "error" for issue in issues) != errors
            or sum(issue["severity"] == "warning" for issue in issues) != warnings):
        raise ValueError(f"{relative}: 오류 이슈와 건수 불일치")

    metrics: tuple[dict[str, Any], ...] = ()
    source_csv_sha = report.get("source_csv_sha256")
    standard_sha = report.get("standardized_csv_sha256")
    if status in {"pass", "warning"}:
        if report.get("published") is not True:
            raise ValueError(f"{relative}: 게시 허용되지 않은 검증 결과")
        original_csv = data_dir / "curated" / "full_financials" / relative.with_suffix(".csv")
        standard_csv = data_dir / "curated" / "standardized_financials" / relative.with_suffix(".csv")
        _require_digest(source_csv_sha, str(relative))
        _require_digest(standard_sha, str(relative))
        if _hash(original_csv) != source_csv_sha or _hash(standard_csv) != standard_sha:
            raise ValueError(f"{relative}: 원본/표준 CSV 해시 불일치")
        metrics = _read_metrics(standard_csv, company, year, report_code, basis, source_hash)
        if len(metrics) != report.get("standardized_count"):
            raise ValueError(f"{relative}: 표준 지표 건수 불일치")
    elif report.get("published") is True:
        raise ValueError(f"{relative}: 실패/자료없음이 게시 상태임")

    quality = {
        "corp_name": company["corp_name"], "stock_code": company["stock_code"],
        "status": status, "error_count": errors, "warning_count": warnings,
        "issues": json.dumps(issues, ensure_ascii=False),
        "source_sha256": source_hash,
        "source_csv_sha256": source_csv_sha if status in {"pass", "warning"} else None,
        "standardized_csv_sha256": standard_sha if status in {"pass", "warning"} else None,
        "validation_sha256": _hash(report_path),
        "validation_report_path": str(report_path),
        "processed_at_utc": report.get("processed_at_utc"),
    }
    return QualityTask(key, quality, metrics)


def prepare_tasks(data_dir: Path, as_of: str, year: int,
                  report_code: str = "11011") -> list[QualityTask]:
    """전체 수집 대기열 사전검사 후 적재 대상 구성"""

    if report_code not in SUPPORTED_REPORTS or not 2015 <= year <= 2100:
        raise ValueError("사업보고서(11011)·3분기보고서(11014)와 유효한 사업연도만 지원")
    try:
        base = datetime.strptime(as_of, "%Y%m%d").date()
    except ValueError as exc:
        raise ValueError("기준일은 YYYYMMDD 형식이어야 함") from exc
    companies = load_collection_queue(data_dir, as_of)
    return [
        _task(data_dir, base, company, year, report_code, basis)
        for company in companies for basis in ("CFS", "OFS")
    ]


def summarize_tasks(tasks: list[QualityTask]) -> dict[str, int]:
    """검증 상태별 작업 건수"""

    return dict(sorted(Counter(item.quality["status"] for item in tasks).items()))


def sync_tasks(connection: Any, tasks: list[QualityTask]) -> None:
    """기준별 상태를 갱신하고 정상·경고 지표만 저장"""

    upsert_quality = """
        INSERT INTO dart.financial_quality (
            as_of_date, bsns_year, reprt_code, corp_code, fs_div,
            corp_name, stock_code, status, error_count, warning_count, issues,
            source_sha256, source_csv_sha256, standardized_csv_sha256,
            validation_sha256, validation_report_path, processed_at_utc
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb,
                  %s, %s, %s, %s, %s, %s)
        ON CONFLICT (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
        DO UPDATE SET
            corp_name = EXCLUDED.corp_name, stock_code = EXCLUDED.stock_code,
            status = EXCLUDED.status, error_count = EXCLUDED.error_count,
            warning_count = EXCLUDED.warning_count, issues = EXCLUDED.issues,
            source_sha256 = EXCLUDED.source_sha256,
            source_csv_sha256 = EXCLUDED.source_csv_sha256,
            standardized_csv_sha256 = EXCLUDED.standardized_csv_sha256,
            validation_sha256 = EXCLUDED.validation_sha256,
            validation_report_path = EXCLUDED.validation_report_path,
            processed_at_utc = EXCLUDED.processed_at_utc,
            loaded_at_utc = NOW()
    """
    delete_metrics = """
        DELETE FROM dart.financial_metrics
        WHERE (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
          = (%s, %s, %s, %s, %s)
    """
    insert_metric = """
        INSERT INTO dart.financial_metrics (
            as_of_date, bsns_year, reprt_code, corp_code, fs_div,
            metric_code, metric_name, amount, currency, period_basis,
            rcept_no, sj_div, account_id, account_nm, row_sha256, source_sha256
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """
    for task in tasks:
        q = task.quality
        with connection.transaction():
            connection.execute(upsert_quality, (*task.key, q["corp_name"], q["stock_code"],
                q["status"], q["error_count"], q["warning_count"], q["issues"],
                q["source_sha256"], q["source_csv_sha256"], q["standardized_csv_sha256"],
                q["validation_sha256"], q["validation_report_path"], q["processed_at_utc"]))
            connection.execute(delete_metrics, task.key)
            if task.metrics:
                with connection.cursor() as cursor:
                    cursor.executemany(insert_metric, [
                        (*task.key, m["metric_code"], m["metric_name"], m["amount"],
                         m["currency"], m["period_basis"], m["rcept_no"], m["sj_div"],
                         m["account_id"], m["account_nm"], m["row_sha256"], m["source_sha256"])
                        for m in task.metrics
                    ])
