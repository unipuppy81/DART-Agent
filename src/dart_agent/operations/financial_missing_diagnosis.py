"""품질 검토 대상의 누락 재무지표 원인 진단. 입력 파일은 변경하지 않는다."""

from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dart_agent.financial.account_mapping import METRIC_RULES, match_metric, normalize_account_name


class DiagnosisInputError(ValueError):
    """진단 입력 오류."""


def load_json(path: Path) -> dict:
    """검증 기록 로드."""
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise DiagnosisInputError(f"JSON 객체 아님: {path}")
    return obj


def load_csv(path: Path) -> list[dict[str, str]]:
    """UTF-8 CSV 로드."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def valid_amount(row: dict[str, str]) -> bool:
    """원화 금액으로 검증 가능한지 판별."""
    try:
        value = Decimal((row.get("thstrm_amount") or "").replace(",", ""))
        return value.is_finite()
    except InvalidOperation:
        return False


def classify_metric(rows: list[dict[str, str]], rule, scope: dict[str, str]) -> tuple[str, str, list[dict[str, str]]]:
    """누락 지표의 원본 증거를 보수적으로 분류."""
    scoped = [r for r in rows if all((r.get(k) or "") == v for k, v in scope.items())]
    matched = [(r, match_metric(r, rule)) for r in scoped if match_metric(r, rule)]
    if matched:
        allowed = []
        for r, method in matched:
            if (r.get("quality_flags") or "").strip() or (r.get("currency") or "").strip() != "KRW":
                continue
            if not (r.get("rcept_no") or "").strip() or not (r.get("source_sha256") or "").strip():
                continue
            allowed.append((r, method))
        if not allowed:
            return "EXCLUDED_BY_VALIDATION", "일치하는 계정이 있으나 통화·품질·출처 검증에서 제외", [r for r, _ in matched]
        if not all(valid_amount(r) for r, _ in allowed):
            return "INVALID_AMOUNT", "계정 후보 금액 누락 또는 숫자 변환 불가", [r for r, _ in allowed]
        amounts = {Decimal(r["thstrm_amount"].replace(",", "")) for r, _ in allowed}
        receipts = {r.get("rcept_no", "") for r, _ in allowed}
        if len(amounts) > 1 or len(receipts) > 1:
            return "CONFLICTING_CANDIDATES", "동일 지표 후보의 금액 또는 접수번호 충돌", [r for r, _ in allowed]
        return "RECHECK_STANDARDIZATION", "일치하는 유효 계정이 존재하므로 재표준화 대조 필요", [r for r, _ in allowed]
    # 계정명이 유사해도 등록된 다른 표준 ID에는 자동 매핑하지 않는다.
    aliases = {normalize_account_name(n) for n in rule.account_names}
    plausible = [r for r in scoped if r.get("sj_div") in rule.statement_types
                 and (r.get("account_detail") or "").strip() in ("", "-")
                 and normalize_account_name(r.get("account_nm") or "") in aliases]
    if plausible:
        return "UNMAPPED_ACCOUNT_ID", "계정명은 일치하나 ID 매핑 불가; 검토 후 규칙 추가 가능", plausible
    return "NOT_FOUND_IN_SOURCE", "해당 계정명·ID 후보가 정제 원본에 없음; 공시 원문 확인 필요", []


def diagnose(data_dir: Path, review_rows: list[dict[str, str]], *, progress=None) -> tuple[dict, list[dict]]:
    """missing_metrics 포함 검토 건만 개별 지표로 분해."""
    details: list[dict] = []
    counts = Counter()
    affected = 0
    for idx, row in enumerate(review_rows, 1):
        if "missing_metrics" not in {x.strip() for x in row.get("issues", "").split(",")}:
            continue
        affected += 1
        year = str(row["year"])
        code = row["corp_code"]
        fs_div = row["fs_div"]
        report = str(row["reprt_code"])
        rel = Path(year) / report / code / f"{fs_div}"
        validation_path = data_dir / "manifests/financial_validation" / rel.with_suffix(".json")
        csv_path = data_dir / "curated/full_financials" / rel.with_suffix(".csv")
        if not validation_path.is_file() or not csv_path.is_file():
            counts["MISSING_EVIDENCE"] += 1
            details.append({"corp_code": code, "corp_name": row["corp_name"], "fs_div": fs_div,
                            "metric_code": "", "classification": "MISSING_EVIDENCE",
                            "reason": "검증 기록 또는 전체 재무 CSV 없음", "candidate_count": 0,
                            "evidence_path": str(csv_path), "candidate_evidence": "[]"})
            continue
        validation = load_json(validation_path)
        for key, expected in (("corp_code", code), ("bsns_year", year), ("reprt_code", report),
                              ("fs_div", fs_div), ("status", row["quality_status"])):
            if str(validation.get(key)) != expected:
                raise DiagnosisInputError(f"검증 기록 식별 불일치: {validation_path} ({key})")
        missing = validation.get("missing_metrics")
        if not isinstance(missing, list) or any(not isinstance(v, str) for v in missing):
            raise DiagnosisInputError(f"누락 지표 목록 형식 오류: {validation_path}")
        source_rows = load_csv(csv_path)
        scope = {"corp_code": code, "bsns_year": year, "reprt_code": report, "fs_div": fs_div}
        rules = {r.code: r for r in METRIC_RULES}
        for metric in missing:
            if metric not in rules:
                raise DiagnosisInputError(f"미등록 지표: {metric}")
            classification, reason, candidates = classify_metric(source_rows, rules[metric], scope)
            counts[classification] += 1
            evidence = [{k: r.get(k, "") for k in ("sj_div", "account_id", "account_nm", "currency",
                        "quality_flags", "thstrm_amount", "rcept_no", "row_sha256")} for r in candidates[:10]]
            details.append({"corp_code": code, "corp_name": row["corp_name"], "fs_div": fs_div,
                            "year": year, "reprt_code": report, "action": row["action"],
                            "metric_code": metric, "classification": classification,
                            "reason": reason, "candidate_count": len(candidates),
                            "evidence_path": str(csv_path),
                            "candidate_evidence": json.dumps(evidence, ensure_ascii=False)})
        if progress and (affected % 25 == 0):
            progress(affected)
    summary = {"generated_at_utc": datetime.now(timezone.utc).isoformat(), "read_only": True,
               "review_tasks_with_missing_metrics": affected, "missing_metric_instances": len(details),
               "classifications": dict(sorted(counts.items())),
               "note": "자동 재매핑·경고 승인·DB 수정 없음. 공시 원문 및 계정 ID 확인 후 재검증."}
    return summary, details


def save_report(out_dir: Path, summary: dict, details: list[dict]) -> dict[str, Path]:
    """진단 결과 출력."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = "financial_missing_diagnosis_" + datetime.fromisoformat(summary["generated_at_utc"]).strftime("%Y%m%dT%H%M%SZ")
    paths = {ext: out_dir / f"{stem}.{ext}" for ext in ("json", "csv", "md")}
    paths["json"].write_text(json.dumps({"summary": summary, "cases": details}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    fields = ("corp_code", "corp_name", "year", "reprt_code", "fs_div", "action", "metric_code",
              "classification", "reason", "candidate_count", "evidence_path", "candidate_evidence")
    with paths["csv"].open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(details)
    lines = ["# 누락 재무지표 원인 진단", "", f"- 누락 경고 포함 작업: {summary['review_tasks_with_missing_metrics']}건",
             f"- 누락 지표 개별 항목: {summary['missing_metric_instances']}개", "", "## 분류", ""]
    lines += [f"- {name}: {count}개" for name, count in summary["classifications"].items()]
    lines += ["", "자동 수정 및 품질 승인은 수행하지 않았습니다.", ""]
    paths["md"].write_text("\n".join(lines), encoding="utf-8")
    return paths
