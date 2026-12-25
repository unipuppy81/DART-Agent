"""표준 재무지표 정합성 검증"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from dart_agent.core.hashing import sha256
from dart_agent.financial.account_mapping import METRIC_RULES
from dart_agent.financial.standardization import (
    ANNUAL_REPORT,
    SUPPORTED_REPORTS,
    standardize_annual_financials,
    statement_periods,
)


METRIC_CODES = frozenset(rule.code for rule in METRIC_RULES)
REFERENCE_FIELDS = (
    "corp_code", "bsns_year", "reprt_code", "rcept_no", "fs_div", "sj_div",
    "account_id", "account_nm", "account_detail", "currency", "source_sha256", "row_sha256",
)


def _issue(issues: list[dict[str, str]], level: str, code: str, detail: str) -> None:
    """검증 결과 기록"""

    issues.append({"severity": level, "code": code, "detail": detail})


def _decimal(value: str | None) -> Decimal | None:
    """유효한 수치만 변환"""

    try:
        amount = Decimal((value or "").replace(",", "").strip())
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def validate_annual_financials(
    source_rows: list[dict[str, str]],
    standardized_rows: list[dict[str, str]],
    *,
    company: dict[str, str],
    year: int,
    report_code: str,
    financial_basis: str,
    raw_dir: Path | None = None,
) -> dict[str, Any]:
    """원본 정제본·표준화 결과·출처 간 정합성 검사"""

    if report_code not in SUPPORTED_REPORTS:
        raise ValueError("사업보고서(11011)·3분기보고서(11014)만 검증 가능")
    if financial_basis not in ("CFS", "OFS"):
        raise ValueError("재무기준은 CFS 또는 OFS만 지원")

    issues: list[dict[str, str]] = []
    scope = {
        "corp_code": company["corp_code"],
        "bsns_year": str(year),
        "reprt_code": report_code,
        "fs_div": financial_basis,
    }

    if not source_rows:
        _issue(issues, "error", "source_empty", "전체 재무제표 정제본에 데이터 없음")
    if not standardized_rows:
        _issue(issues, "error", "standardized_empty", "표준 재무지표에 데이터 없음")

    # 기업·연도·보고서·재무기준 혼합 여부
    for label, rows in (("full", source_rows), ("standardized", standardized_rows)):
        mismatches = sum(any(row.get(key) != value for key, value in scope.items())
                         or row.get("stock_code") != company["stock_code"]
                         for row in rows)
        if mismatches:
            _issue(issues, "error", "scope_mismatch", f"{label}: 식별·기간·재무기준 불일치 {mismatches}행")

        flagged = sum(bool(row.get("quality_flags", "").strip()) for row in rows)
        if flagged:
            _issue(issues, "error", "flagged_source", f"{label}: 품질 오류가 있는 행 {flagged}개")

        currencies = {row.get("currency", "") for row in rows}
        if currencies - {"KRW"}:
            _issue(issues, "error", "currency_mismatch", f"{label}: KRW 외 통화 또는 통화 누락")

        receipts = {row.get("rcept_no", "") for row in rows}
        if len(receipts) > 1 or "" in receipts:
            _issue(issues, "error", "mixed_receipts", f"{label}: 서로 다른 접수번호 또는 누락")

        hashes = {row.get("source_sha256", "") for row in rows}
        if len(hashes) > 1 or "" in hashes:
            _issue(issues, "error", "mixed_sources", f"{label}: 서로 다른 원본 버전 또는 출처 누락")

    source_by_hash = {row.get("row_sha256", ""): row for row in source_rows if row.get("row_sha256")}
    if len(source_by_hash) != len(source_rows):
        _issue(issues, "error", "source_row_duplicate", "정제본에 동일 행 해시 또는 누락된 행 해시 존재")

    metrics = [row.get("metric_code", "") for row in standardized_rows]
    keys_seen = Counter((row.get("metric_code", ""), row.get("period_basis", ""))
                        for row in standardized_rows)
    duplicates = [code for (code, _), count in keys_seen.items() if count > 1]
    if duplicates:
        _issue(issues, "error", "duplicate_metric", f"중복 표준지표: {', '.join(sorted(duplicates))}")
    unknown = set(metrics) - METRIC_CODES
    if unknown:
        _issue(issues, "error", "unknown_metric", f"미등록 지표: {', '.join(sorted(unknown))}")

    mapped_sources: list[dict[str, str]] = []
    values: dict[str, Decimal] = {}
    for row in standardized_rows:
        metric = row.get("metric_code", "")
        amount = _decimal(row.get("amount"))
        if amount is None:
            _issue(issues, "error", "invalid_amount", f"{metric}: 금액 누락 또는 숫자 변환 실패")
        elif amount != amount.to_integral_value():
            _issue(issues, "error", "non_integer_krw", f"{metric}: 원 단위가 아닌 소수 금액")
        elif metric not in values:
            values[metric] = amount

        original = source_by_hash.get(row.get("row_sha256", ""))
        if original is None:
            _issue(issues, "error", "missing_source_row", f"{metric}: 원본 정제 행을 찾을 수 없음")
            continue
        mapped_sources.append(original)
        column = dict(statement_periods(report_code, original.get("sj_div", ""))).get(
            row.get("period_basis", ""))
        if column is None:
            _issue(issues, "error", "period_basis", f"{metric}: 보고서에 맞지 않는 기간 기준")
        if any(row.get(field, "") != original.get(field, "") for field in REFERENCE_FIELDS):
            _issue(issues, "error", "lineage_mismatch", f"{metric}: 원본 행 메타데이터 불일치")
        if column is not None and _decimal(original.get(column)) != amount:
            _issue(issues, "error", "amount_mismatch", f"{metric}: 원본 금액과 표준 금액 불일치")

    # 동일 보고서 내 기간 표기 확인
    period_labels = {row.get("thstrm_nm", "").strip() for row in mapped_sources}
    if report_code != ANNUAL_REPORT:
        # 분기 재무상태표의 '말' 표기는 같은 기간
        period_labels = {label.removesuffix("말").strip() for label in period_labels}
    if len(period_labels) > 1:
        _issue(issues, "error", "period_label_mismatch", "동일 재무기준 내 당기 기간 표기가 다름")
    elif not period_labels or "" in period_labels:
        _issue(issues, "warning", "period_label_missing", "당기 기간 표기 없음")

    if raw_dir is not None:
        # 저장된 API 원본의 해시 검증
        for digest in sorted({row.get("source_sha256", "") for row in source_rows} - {""}):
            raw_path = raw_dir / f"{digest}.json"
            if not raw_path.is_file():
                _issue(issues, "error", "raw_missing", f"원본 JSON 파일 없음: {digest}")
            elif sha256(raw_path.read_bytes()) != digest:
                _issue(issues, "error", "raw_hash_mismatch", f"원본 JSON 해시 불일치: {digest}")

    # 현재 계정 매핑 규칙으로 재산출한 결과와 대조
    expected, manifest = standardize_annual_financials(
        source_rows, company=company, year=year,
        report_code=report_code, financial_basis=financial_basis,
    )
    expected_by_metric = {(row["metric_code"], row["period_basis"]): row for row in expected}
    current_by_metric = {(row.get("metric_code", ""), row.get("period_basis", "")): row
                         for row in standardized_rows}
    if set(current_by_metric) != set(expected_by_metric):
        _issue(issues, "error", "mapping_set_mismatch", "현재 매핑 규칙과 저장된 표준지표 목록 불일치")
    for key in sorted(set(current_by_metric) & set(expected_by_metric)):
        current, latest = current_by_metric[key], expected_by_metric[key]
        metric = key[0]
        fields = ("amount", "sj_div", "account_id", "account_nm", "row_sha256", "mapping_version", "mapping_method")
        if any(current.get(field) != latest.get(field) for field in fields):
            _issue(issues, "error", "mapping_value_mismatch", f"{metric}: 현재 매핑 규칙과 결과 불일치")

    fallback = manifest.get("name_fallback_metrics", [])
    if fallback:
        _issue(issues, "warning", "name_fallback", f"계정명 보조 매핑 검토: {', '.join(fallback)}")

    missing = manifest["missing_metrics"]
    if missing:
        _issue(issues, "warning", "missing_metrics", f"표준지표 부재: {', '.join(missing)}")
    ambiguous = manifest["ambiguous_metrics"]
    if ambiguous:
        _issue(issues, "error", "ambiguous_metrics", f"계정 매핑 충돌: {', '.join(sorted(ambiguous))}")

    absent = manifest.get("missing_periods", [])
    if absent:
        _issue(issues, "warning", "period_amount_missing", f"기간 금액 부재: {', '.join(absent)}")
    revenue = {row["period_basis"]: Decimal(row["amount"])
               for row in expected if row["metric_code"] == "revenue"}
    if revenue.get("quarter", 0) > revenue.get("cumulative", revenue.get("quarter", 0)):
        _issue(issues, "warning", "quarter_exceeds_cumulative", "3개월 매출액이 누적 매출액보다 큼")

    balance_sheet: dict[str, str] = {"status": "not_checked"}
    keys = ("total_assets", "total_liabilities", "total_equity")
    if all(key in values for key in keys):
        difference = values["total_assets"] - values["total_liabilities"] - values["total_equity"]
        balance_sheet = {"status": "matched" if difference == 0 else "mismatch", "difference_won": format(difference, "f")}
        if difference != 0:
            _issue(issues, "error", "balance_sheet_mismatch", f"자산-부채-자본 = {difference}원")
    else:
        _issue(issues, "warning", "balance_sheet_incomplete", "BS 3대 지표 중 일부 누락")

    errors = sum(item["severity"] == "error" for item in issues)
    warnings = sum(item["severity"] == "warning" for item in issues)
    return {
        "corp_code": company["corp_code"],
        "corp_name": company["corp_name"],
        "stock_code": company["stock_code"],
        "bsns_year": year,
        "reprt_code": report_code,
        "fs_div": financial_basis,
        "status": "fail" if errors else "warning" if warnings else "pass",
        "source_row_count": len(source_rows),
        "standardized_count": len(standardized_rows),
        "period_label": next(iter(period_labels)) if len(period_labels) == 1 else None,
        "balance_sheet": balance_sheet,
        "missing_metrics": missing,
        "not_applicable_metrics": manifest["not_applicable_metrics"],
        "ambiguous_metrics": ambiguous,
        "error_count": errors,
        "warning_count": warnings,
        "issues": issues,
    }
