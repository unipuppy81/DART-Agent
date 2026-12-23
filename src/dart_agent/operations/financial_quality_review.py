"""재무 데이터 운영 검토 대기열의 읽기 전용 원인 분석."""

from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REVIEW_ACTIONS = {"REVIEW_FAIL", "REVIEW_WARNING"}
REQUIRED = {"corp_code", "corp_name", "fs_div", "year", "reprt_code", "action", "quality_status", "issues"}
ISSUE_GUIDANCE = {
    "currency_mismatch": ("P1", "외화/통화 누락 원문 확인; KRW로 임의 환산 금지"),
    "standardized_empty": ("P1", "통화·계정 매핑 확인 후 재표준화 필요 여부 결정"),
    "ambiguous_account_mapping": ("P1", "원본 계정 ID·재무제표 구분 대조 후 매핑 수정 검토"),
    "balance_sheet_mismatch": ("P1", "자산=부채+자본 원문과 단위·부호를 대조"),
}


class ReviewInputError(ValueError):
    """작업 대기열 입력 오류."""


def load_review_queue(path: Path) -> list[dict[str, str]]:
    """재무 데이터 커버리지 작업 목록에서 승인되지 않은 건만 선별."""
    if not path.is_file():
        raise ReviewInputError(f"재무 데이터 운영 점검 CSV 없음: {path}")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not REQUIRED.issubset(set(reader.fieldnames or [])):
            raise ReviewInputError("필수 컬럼 누락: " + ", ".join(sorted(REQUIRED - set(reader.fieldnames or []))))
        rows = list(reader)
    seen: set[tuple[str, str, str, str]] = set()
    result: list[dict[str, str]] = []
    for row in rows:
        action = row["action"].strip()
        if action not in REVIEW_ACTIONS:
            continue
        status = row["quality_status"].strip()
        if status != ("fail" if action == "REVIEW_FAIL" else "warning"):
            raise ReviewInputError(f"작업/품질 상태 불일치: {row['corp_code']} {action}/{status}")
        key = (row["corp_code"], row["fs_div"], row["year"], row["reprt_code"])
        if key in seen:
            raise ReviewInputError(f"중복 검토 작업: {key}")
        if row["fs_div"] not in ("CFS", "OFS") or not row["year"].isdigit():
            raise ReviewInputError(f"재무제표 기준/사업연도 오류: {key}")
        seen.add(key)
        result.append(row)
    return result


def _manifest(path: Path, expected: dict[str, str]) -> tuple[list[dict[str, str]], str]:
    """검증 매니페스트의 개별 이슈와 입력 일치 여부 확인."""
    if not path.is_file():
        return [], "MISSING"
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], "INVALID"
    if not isinstance(obj, dict):
        return [], "INVALID"
    for field, value in expected.items():
        if str(obj.get(field)) != value:
            return [], "MISMATCH"
    issues = obj.get("issues", [])
    if not isinstance(issues, list):
        return [], "INVALID"
    found = []
    for entry in issues:
        if isinstance(entry, dict) and isinstance(entry.get("code"), str):
            found.append({"code": entry["code"], "severity": str(entry.get("severity", "")),
                          "detail": str(entry.get("detail", ""))[:1000]})
    return found, "OK"


def build_review(data_dir: Path, rows: list[dict[str, str]], *, progress=None) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """매니페스트와 재무 데이터 커버리지 분류를 결합해 검토 목록 생성."""
    detailed = []
    issue_counts: Counter[str] = Counter()
    action_counts: Counter[str] = Counter()
    evidence_counts: Counter[str] = Counter()
    for index, row in enumerate(rows, 1):
        action_counts[row["action"]] += 1
        path = (data_dir / "manifests" / "financial_validation" / row["year"] /
                row["reprt_code"] / row["corp_code"] / f"{row['fs_div']}.json")
        expected = {"corp_code": row["corp_code"], "fs_div": row["fs_div"],
                    "bsns_year": row["year"], "reprt_code": row["reprt_code"],
                    "status": row["quality_status"]}
        evidence, evidence_status = _manifest(path, expected)
        evidence_counts[evidence_status] += 1
        # 재무 데이터 커버리지 CSV의 이슈와 실제 검증 매니페스트 이슈가 일치하는지 확인.
        listed = {v.strip() for v in row["issues"].split(",") if v.strip()}
        actual = {v["code"] for v in evidence}
        if evidence_status == "OK" and listed != actual:
            evidence_status = "ISSUE_MISMATCH"
            evidence_counts["OK"] -= 1
            evidence_counts[evidence_status] += 1
        codes = sorted(actual if evidence_status == "OK" else listed)
        for code in codes:
            issue_counts[code] += 1
        if evidence_status != "OK":
            priority, guidance = "P0", "증거 파일 누락·손상·불일치: 검토 전 원본 경로 확인"
        elif row["action"] == "REVIEW_FAIL":
            priority = "P1"
            guidance = "; ".join(dict.fromkeys(ISSUE_GUIDANCE.get(code, ("P1", "원본과 검증 규칙 대조"))[1] for code in codes))
        else:
            priority = "P2"
            guidance = "경고 원인 확인 후 승인 여부 별도 결정; 자동 승인 금지"
        detailed.append({
            "priority": priority, "action": row["action"], "corp_code": row["corp_code"],
            "corp_name": row["corp_name"], "market": row.get("market", ""),
            "stock_code": row.get("stock_code", ""), "year": row["year"],
            "reprt_code": row["reprt_code"], "fs_div": row["fs_div"],
            "issues": ",".join(codes), "evidence_status": evidence_status,
            "manifest_path": str(path), "review_guidance": guidance,
            "decision": "PENDING", "reviewer_note": "",
            "evidence_details": json.dumps(evidence, ensure_ascii=False),
        })
        if progress is not None and (index % 25 == 0 or index == len(rows)):
            progress(index, len(rows))
    detailed.sort(key=lambda r: (r["priority"], r["action"], r["corp_code"], r["fs_div"]))
    summary: dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "read_only": True, "review_tasks": len(rows),
        "review_companies": len({r["corp_code"] for r in rows}),
        "actions": dict(sorted(action_counts.items())),
        "issue_counts": dict(sorted(issue_counts.items())),
        "evidence_status": dict(sorted((k, v) for k, v in evidence_counts.items() if v)),
        "priorities": dict(sorted(Counter(r["priority"] for r in detailed).items())),
        "reviewed_tasks": 0,
        "note": "증거 분석 목록이며 품질 상태 변경·자동 승인·재수집을 수행하지 않음",
    }
    return summary, detailed


def write_review(out_dir: Path, summary: dict[str, Any], rows: list[dict[str, str]]) -> dict[str, Path]:
    """검토 요약·작업 목록·증거 상세 저장."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromisoformat(summary["generated_at_utc"]).strftime("%Y%m%dT%H%M%SZ")
    prefix = f"financial_quality_review_{stamp}"
    result = {suffix: out_dir / f"{prefix}.{suffix}" for suffix in ("json", "csv", "md")}
    result["json"].write_text(json.dumps({"summary": summary, "cases": rows}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    csv_rows = [{k: v for k, v in row.items() if k != "evidence_details"} for row in rows]
    fields = list(csv_rows[0]) if csv_rows else ["priority", "action", "corp_code", "decision", "reviewer_note"]
    with result["csv"].open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(csv_rows)
    lines = ["# 재무 데이터 품질 검토 품질 검토 대기열", "", f"- 검토 작업: {summary['review_tasks']}건 / 기업 {summary['review_companies']}개",
             f"- 작업 상태: {summary['actions']}", f"- 우선순위: {summary['priorities']}",
             f"- 증거 파일 상태: {summary['evidence_status']}", "", "## 오류 유형별 발생 수", ""]
    lines += [f"- {code}: {count}건" for code, count in summary["issue_counts"].items()]
    lines += ["", "## 처리 원칙", "", "- P0: 증거 파일 무결성 먼저 확인",
              "- P1: fail 원문·계정 매핑·통화·검증 로직 검토",
              "- P2: warning 근거 확인 후 승인 여부 판단",
              "- 원본 수치 변경, 품질 승인, PostgreSQL 갱신은 수행하지 않음",
              "- CSV의 decision은 PENDING 상태이며 검토 완료가 아님", ""]
    result["md"].write_text("\n".join(lines), encoding="utf-8")
    return result
