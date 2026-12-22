#!/usr/bin/env python3
"""Audit saved DART financial validation manifests without modifying source data.

Example:
    python audit_financial_validation.py --data-dir data --as-of 20261221 --year 2025
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


BASIS = ("CFS", "OFS")
VALID_STATUSES = ("pass", "warning", "fail", "no_data")


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def read_queue(path: Path) -> dict[str, dict[str, str]] | None:
    if not path.is_file():
        return None
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if "corp_code" not in (reader.fieldnames or []):
            raise ValueError(f"기업 목록에 corp_code 필드 없음: {path}")
        result: dict[str, dict[str, str]] = {}
        for row in reader:
            code = (row.get("corp_code") or "").strip()
            if code:
                if code in result:
                    raise ValueError(f"기업 목록 중복: {code}")
                result[code] = row
        return result


def write_csv(path: Path, rows: list[dict[str, str]], columns: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="DART 재무제표 검증 실패 원인 일괄 분석")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--as-of", default="20261221", help="상장기업 선정 기준일 YYYYMMDD")
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--report-code", default="11011")
    args = parser.parse_args()

    root = args.data_dir / "manifests" / "financial_validation" / str(args.year) / args.report_code
    queue_file = (args.data_dir / "manifests" / "listings" / args.as_of / "selection"
                  / "company_collection_queue.csv")
    if not root.is_dir():
        parser.error(f"검증 결과 폴더가 없습니다: {root}")
    queue = read_queue(queue_file)
    saved: dict[tuple[str, str], dict[str, Any]] = {}
    unreadable: list[str] = []
    invalid_paths: list[str] = []
    for path in sorted(root.rglob("*.json")):
        relative = path.relative_to(root)
        if len(relative.parts) != 2 or path.stem not in BASIS:
            invalid_paths.append(str(path))
            continue
        corp_code, basis = relative.parts[0], path.stem
        report = read_json(path)
        if report is None:
            unreadable.append(str(path))
            continue
        saved[(corp_code, basis)] = report

    if queue is not None:
        expected = {(code, basis) for code in queue for basis in BASIS}
        missing = sorted(expected - saved.keys())
        unexpected = sorted(saved.keys() - expected)
    else:
        expected = set(saved)
        missing = []
        unexpected = []

    statuses: Counter[str] = Counter()
    error_codes: Counter[str] = Counter()
    warning_codes: Counter[str] = Counter()
    failures: list[dict[str, str]] = []
    issues_rows: list[dict[str, str]] = []
    other_statuses: list[tuple[str, str, str]] = []
    for (corp_code, basis), report in sorted(saved.items()):
        status = str(report.get("status", "missing_status"))
        statuses[status] += 1
        if status not in VALID_STATUSES:
            other_statuses.append((corp_code, basis, status))
        info = (queue or {}).get(corp_code, {})
        corp_name = str(report.get("corp_name") or info.get("corp_name") or "")
        stock_code = str(report.get("stock_code") or info.get("stock_code") or "")
        issue_items = report.get("issues", [])
        if not isinstance(issue_items, list):
            issue_items = []
        codes: list[str] = []
        details: list[str] = []
        for issue in issue_items:
            if not isinstance(issue, dict):
                continue
            severity = str(issue.get("severity", ""))
            code = str(issue.get("code", "unknown"))
            detail = str(issue.get("detail", ""))
            if severity == "error":
                error_codes[code] += 1
            elif severity == "warning":
                warning_codes[code] += 1
            if status == "fail":
                codes.append(f"{severity}:{code}")
                details.append(detail)
            if status in {"fail", "warning"}:
                issues_rows.append({
                    "corp_code": corp_code, "stock_code": stock_code,
                    "corp_name": corp_name, "fs_div": basis,
                    "status": status, "severity": severity,
                    "issue_code": code, "detail": detail,
                })
        if status == "fail":
            failures.append({
                "corp_code": corp_code, "stock_code": stock_code,
                "corp_name": corp_name, "fs_div": basis,
                "error_count": str(report.get("error_count", "")),
                "warning_count": str(report.get("warning_count", "")),
                "issue_codes": " | ".join(codes),
                "issue_details": " | ".join(details),
            })

    out = args.data_dir / "reports" / "financial_quality_audit" / str(args.year)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "failures.csv", failures,
              ["corp_code", "stock_code", "corp_name", "fs_div", "error_count",
               "warning_count", "issue_codes", "issue_details"])
    write_csv(out / "issues.csv", issues_rows,
              ["corp_code", "stock_code", "corp_name", "fs_div", "status",
               "severity", "issue_code", "detail"])
    write_csv(out / "missing_validation.csv",
              [{"corp_code": a, "fs_div": b} for a, b in missing], ["corp_code", "fs_div"])

    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "as_of": args.as_of, "year": args.year, "report_code": args.report_code,
        "expected_task_count": len(expected) if queue is not None else None,
        "validation_file_count": len(saved),
        "status_counts": {name: statuses.get(name, 0) for name in VALID_STATUSES},
        "other_status_counts": {name: count for name, count in statuses.items() if name not in VALID_STATUSES},
        "failure_count": len(failures),
        "failed_company_count": len({r["corp_code"] for r in failures}),
        "error_codes": dict(error_codes.most_common()),
        "warning_codes": dict(warning_codes.most_common()),
        "missing_validation_count": len(missing) if queue is not None else None,
        "unexpected_validation_count": len(unexpected) if queue is not None else None,
        "unreadable_files": unreadable,
        "invalid_paths": invalid_paths,
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md = [
        f"# {args.year} 재무제표 검증 현황",
        "",
        f"- 기준일: {args.as_of}",
        f"- 검증 JSON: {len(saved):,}건",
        f"- 기대 작업 수: {len(expected):,}건" if queue is not None else "- 기업 대기열 없음: 전체 작업 수 확인 불가",
        f"- 검증 기록 누락: {len(missing):,}건" if queue is not None else "- 검증 기록 누락: 확인 불가",
        f"- 실패: {len(failures):,}건 / {len({r['corp_code'] for r in failures}):,}개 기업",
        "",
        "## 상태별 건수",
        "",
    ]
    md.extend(f"- {name}: {statuses.get(name, 0):,}건" for name in VALID_STATUSES)
    md.extend(["", "## 실패 원인 코드 빈도 (오류 이슈 수)", ""])
    md.extend(f"- {code}: {n:,}건" for code, n in error_codes.most_common())
    md.extend(["", "## 실패 건 상세", ""])
    if failures:
        md.append("| 기업 | 종목코드 | 재무기준 | 오류 코드 |")
        md.append("|---|---|---|---|")
        for item in failures:
            md.append(f"| {item['corp_name'].replace('|', '/')} | {item['stock_code']} | "
                      f"{item['fs_div']} | {item['issue_codes'].replace('|', '/')} |")
    else:
        md.append("실패 건 없음")
    if unreadable or invalid_paths or other_statuses:
        md.extend(["", "## 확인 필요", ""])
        md.append(f"- JSON 읽기 실패: {len(unreadable)}")
        md.append(f"- 예상 외 파일 경로: {len(invalid_paths)}")
        md.append(f"- 비정상 상태: {len(other_statuses)}")
    (out / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print(f"검증 JSON {len(saved):,}건 / 실패 {len(failures):,}건 ({summary['failed_company_count']:,}개 기업)")
    if queue is not None:
        print(f"전체 대상 {len(expected):,}건 / 검증 보고서 누락 {len(missing):,}건")
    print("상태별: " + ", ".join(f"{name}={statuses.get(name, 0)}" for name in VALID_STATUSES))
    print("오류 코드: " + (", ".join(f"{code}={n}" for code, n in error_codes.most_common()) or "없음"))
    print(f"보고서: {out / 'summary.md'}")
    print(f"실패 상세: {out / 'failures.csv'}")
    print(f"이슈 전체: {out / 'issues.csv'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
