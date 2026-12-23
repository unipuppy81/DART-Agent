"""누락 지표 진단 결과의 검증 제외 264개/미매핑 3개 근거를 상세 점검한다. 읽기 전용."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from dart_agent.financial.account_mapping import METRIC_RULES, match_metric, normalize_account_name  # noqa: E402

RULES = {rule.code: rule for rule in METRIC_RULES}
TARGETS = {"EXCLUDED_BY_VALIDATION", "UNMAPPED_ACCOUNT_ID"}


def _csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _nonempty(row: dict, key: str) -> str:
    return str(row.get(key) or "").strip()


def exclusion_reasons(row: dict[str, str]) -> list[str]:
    """표준화 필터 순서와 별도로 제외 요인을 모두 기록한다."""
    reasons = []
    if _nonempty(row, "quality_flags"):
        reasons.append("QUALITY_FLAGS")
    if _nonempty(row, "currency") != "KRW":
        reasons.append("NON_KRW_OR_MISSING_CURRENCY")
    if not _nonempty(row, "rcept_no"):
        reasons.append("MISSING_RECEIPT")
    if not _nonempty(row, "source_sha256"):
        reasons.append("MISSING_SOURCE_HASH")
    try:
        amount = Decimal(_nonempty(row, "thstrm_amount").replace(",", ""))
        if not amount.is_finite():
            reasons.append("INVALID_AMOUNT")
    except InvalidOperation:
        reasons.append("INVALID_AMOUNT")
    return reasons


def matched_rows(source: list[dict[str, str]], case: dict[str, str]) -> list[dict[str, str]]:
    code = case["metric_code"]
    if code not in RULES:
        raise ValueError(f"미등록 지표: {code}")
    rule = RULES[code]
    scope = {"corp_code": case["corp_code"], "bsns_year": case["year"],
             "reprt_code": case["reprt_code"], "fs_div": case["fs_div"]}
    scoped = [row for row in source if all(_nonempty(row, k) == v for k, v in scope.items())]
    if case["classification"] == "EXCLUDED_BY_VALIDATION":
        return [row for row in scoped if match_metric(row, rule) is not None]
    aliases = {normalize_account_name(name) for name in rule.account_names}
    return [row for row in scoped if row.get("sj_div") in rule.statement_types
            and _nonempty(row, "account_detail") in ("", "-")
            and normalize_account_name(row.get("account_nm") or "") in aliases
            and match_metric(row, rule) is None]


def examine(cases: list[dict[str, str]]) -> tuple[dict, list[dict], list[dict]]:
    """진단 CSV를 출처 파일과 대조. 원인 개수는 행 단위/지표 단위를 구분한다."""
    selected = [case for case in cases if case.get("classification") in TARGETS]
    selected_counts = Counter(case["classification"] for case in selected)
    rows_out, account_out = [], []
    reason_instance_counts, reason_row_counts = Counter(), Counter()
    cache: dict[str, list[dict[str, str]]] = {}
    for index, case in enumerate(selected, 1):
        path = Path(case["evidence_path"])
        if not path.is_file():
            raise ValueError(f"원본 CSV 없음: {path}")
        if str(path) not in cache:
            cache[str(path)] = _csv(path)
        candidates = matched_rows(cache[str(path)], case)
        if not candidates:
            raise ValueError(f"증거 행을 찾을 수 없음: {case['corp_code']} {case['fs_div']} {case['metric_code']}")
        per_case_reasons = set()
        for row in candidates:
            reasons = exclusion_reasons(row) if case["classification"] == "EXCLUDED_BY_VALIDATION" else []
            per_case_reasons.update(reasons)
            reason_row_counts.update(reasons)
            common = {k: case.get(k, "") for k in ("corp_code", "corp_name", "year", "reprt_code", "fs_div", "metric_code", "classification")}
            evidence = {k: row.get(k, "") for k in ("sj_div", "account_id", "account_nm", "account_detail", "currency", "quality_flags", "thstrm_amount", "rcept_no", "source_sha256", "row_sha256")}
            entry = {**common, **evidence, "exclusion_reasons": ",".join(reasons), "evidence_path": str(path)}
            rows_out.append(entry)
            if case["classification"] == "UNMAPPED_ACCOUNT_ID":
                account_out.append(entry)
        if case["classification"] == "EXCLUDED_BY_VALIDATION":
            if not per_case_reasons:
                per_case_reasons.add("UNEXPLAINED_RECHECK")
            reason_instance_counts.update(per_case_reasons)
        if index % 50 == 0:
            print(f"  상세 증거 확인 {index}/{len(selected)}", flush=True)
    summary = {"generated_at_utc": datetime.now(timezone.utc).isoformat(),
               "read_only": True, "classification_instances": dict(sorted(selected_counts.items())),
               "candidate_rows": len(rows_out), "unmapped_candidate_rows": len(account_out),
               "excluded_reason_instances": dict(sorted(reason_instance_counts.items())),
               "excluded_reason_candidate_rows": dict(sorted(reason_row_counts.items())),
               "note": "다중 원인 집계는 중복 가능. 자동 매핑·DB 수정·경고 승인 없음."}
    return summary, rows_out, account_out


def write_reports(directory: Path, summary: dict, details: list[dict], unmapped: list[dict]) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromisoformat(summary["generated_at_utc"]).strftime("%Y%m%dT%H%M%SZ")
    stem = f"financial_missing_evidence_{stamp}"
    paths = {"json": directory / (stem + ".json"), "csv": directory / (stem + ".csv"),
             "unmapped_csv": directory / (stem + "_unmapped.csv"), "md": directory / (stem + ".md")}
    paths["json"].write_text(json.dumps({"summary": summary, "evidence": details}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    def save_csv(path, items):
        fields = list(details[0]) if details else []
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            if fields:
                w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
                w.writeheader()
                w.writerows(items)
    save_csv(paths["csv"], details)
    save_csv(paths["unmapped_csv"], unmapped)
    lines = ["# 누락 재무지표 상세 증거 검토", "", f"- 제외 지표: {summary['classification_instances'].get('EXCLUDED_BY_VALIDATION', 0)}개", f"- 미매핑 지표: {summary['classification_instances'].get('UNMAPPED_ACCOUNT_ID', 0)}개", f"- 후보 원본 행: {len(details)}개", "", "## 제외 원인 (지표 단위, 중복 가능)", ""]
    lines.extend(f"- {k}: {v}" for k, v in summary["excluded_reason_instances"].items())
    lines.extend(["", "## 미매핑 후보 원본", ""])
    lines.extend(f"- {r['corp_name']} ({r['corp_code']}) {r['fs_div']} {r['metric_code']}: {r['account_id']} / {r['account_nm']} / {r['thstrm_amount']} {r['currency']}" for r in unmapped)
    lines.extend(["", "원본 계정 ID의 재무 의미 검토 전에는 자동 매핑하지 않습니다.", ""])
    paths["md"].write_text("\n".join(lines), encoding="utf-8")
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(description="누락 재무지표 원본 증거 상세 분석 (읽기 전용)")
    parser.add_argument("--diagnosis-csv", type=Path)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "data/reports/financial_missing_evidence")
    args = parser.parse_args()
    try:
        path = args.diagnosis_csv
        if path is None:
            choices = sorted((args.data_dir / "reports/financial_missing_diagnosis").glob("financial_missing_diagnosis_*.csv"))
            if not choices:
                raise ValueError("누락 지표 진단 CSV 없음. diagnose_missing_financial_metrics.py를 먼저 실행하세요.")
            path = choices[-1]
        cases = _csv(path)
        required = {"corp_code", "corp_name", "year", "reprt_code", "fs_div", "metric_code", "classification", "evidence_path"}
        if not cases or not required.issubset(cases[0]):
            raise ValueError("누락 지표 진단 CSV 컬럼 누락")
        summary, details, unmapped = examine(cases)
        print(f"검토: {summary['classification_instances']} | 원본 후보 행: {summary['candidate_rows']}개")
        print(f"검증 제외 사유(지표 단위, 중복 가능): {summary['excluded_reason_instances']}")
        print(f"미매핑 후보 원본 행: {summary['unmapped_candidate_rows']}개")
        for kind, output in write_reports(args.out_dir, summary, details, unmapped).items():
            print(f"결과 {kind}: {output}")
        return 0
    except (OSError, ValueError, csv.Error, KeyError) as exc:
        print(f"상세 증거 검토 실패: {exc}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
