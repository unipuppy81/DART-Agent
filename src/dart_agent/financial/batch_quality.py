"""배치 수집 재무제표 표준화·정합성 검증"""

from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dart_agent.core.hashing import sha256
from dart_agent.financial.account_mapping import MAPPING_VERSION
from dart_agent.financial.standardization import STANDARD_COLUMNS, standardize_annual_financials
from dart_agent.financial.validation import validate_annual_financials
from dart_agent.processing.full_financials import normalize_full_financials
from dart_agent.storage.files import write_csv, write_json


PIPELINE_VERSION = "1"


def _read_csv(path: Path) -> list[dict[str, str]]:
    """CSV 행 조회"""

    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def _read_json(path: Path) -> dict[str, Any] | None:
    """기존 처리 기록 조회"""

    if not path.is_file():
        return None
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return result if isinstance(result, dict) else None


def _paths(data_dir: Path, company: dict[str, str], year: int,
           report_code: str, basis: str) -> dict[str, Path]:
    """기업별 재무·검증 파일 경로"""

    relative = Path(str(year)) / report_code / company["corp_code"] / basis
    return {
        "full": data_dir / "curated" / "full_financials" / relative.with_suffix(".csv"),
        "standard": data_dir / "curated" / "standardized_financials" / relative.with_suffix(".csv"),
        "standard_manifest": data_dir / "manifests" / "standardized_financials" / relative.with_suffix(".json"),
        "validation": data_dir / "manifests" / "financial_validation" / relative.with_suffix(".json"),
        "source_manifest": data_dir / "manifests" / "full_financials" / relative.with_suffix(".json"),
        "raw_dir": data_dir / "raw" / "full_financials" / str(year) / report_code / company["corp_code"] / basis,
    }


def _current(data_dir: Path, company: dict[str, str], year: int,
             report_code: str, basis: str) -> bool:
    """표준화·검증 완료 기록의 입력 버전 확인"""

    paths = _paths(data_dir, company, year, report_code, basis)
    source = _read_json(paths["source_manifest"])
    report = _read_json(paths["validation"])
    if not source or not report:
        return False
    source_digest = source.get("source_sha256", "")
    raw_path = paths["raw_dir"] / f"{source_digest}.json"
    if not raw_path.is_file() or sha256(raw_path.read_bytes()) != source_digest:
        return False
    if source.get("status") == "no_data":
        return (report.get("status") == "no_data"
                and report.get("source_sha256") == source.get("source_sha256"))
    if source.get("status") != "ok" or report.get("status") not in ("pass", "warning"):
        return False
    if not paths["full"].is_file() or not paths["standard"].is_file():
        return False
    if report.get("pipeline_version") != PIPELINE_VERSION or report.get("mapping_version") != MAPPING_VERSION:
        return False
    if report.get("source_sha256") != source.get("source_sha256"):
        return False
    return (report.get("source_csv_sha256") == sha256(paths["full"].read_bytes())
            and report.get("standardized_csv_sha256") == sha256(paths["standard"].read_bytes()))


def _failed_same_input(data_dir: Path, company: dict[str, str], year: int,
                       report_code: str, basis: str) -> bool:
    """동일 입력의 검증 실패 반복 여부"""

    paths = _paths(data_dir, company, year, report_code, basis)
    source = _read_json(paths["source_manifest"])
    report = _read_json(paths["validation"])
    return bool(
        source and report and source.get("status") == "ok"
        and report.get("status") == "fail"
        and report.get("pipeline_version") == PIPELINE_VERSION
        and report.get("mapping_version") == MAPPING_VERSION
        and report.get("source_sha256") == source.get("source_sha256")
        and paths["full"].is_file()
        and report.get("source_csv_sha256") == sha256(paths["full"].read_bytes())
    )


def process_financial_quality(data_dir: Path, company: dict[str, str],
                              year: int, report_code: str, basis: str) -> dict[str, Any]:
    """수집 완료 재무제표의 표준화·검증 및 결과 게시"""

    if report_code != "11011":
        raise ValueError("표준화·정합성 검증은 연간 사업보고서(11011)만 지원")
    paths = _paths(data_dir, company, year, report_code, basis)
    source = _read_json(paths["source_manifest"])
    if not source or source.get("status") not in ("ok", "no_data"):
        raise ValueError("완료된 전체 재무제표 수집 기록 없음")
    if (source.get("corp_code"), source.get("bsns_year"), source.get("reprt_code"), source.get("fs_div")) != (
            company["corp_code"], year, report_code, basis):
        raise ValueError("수집 기록의 기업·기간·재무기준 불일치")

    raw_path = paths["raw_dir"] / f"{source.get('source_sha256', '')}.json"
    if not raw_path.is_file():
        raise FileNotFoundError(f"OpenDART 원본 JSON 없음: {raw_path}")
    raw_bytes = raw_path.read_bytes()
    if sha256(raw_bytes) != source.get("source_sha256"):
        raise ValueError("OpenDART 원본 JSON 해시 불일치")

    metadata = {
        "pipeline_version": PIPELINE_VERSION,
        "mapping_version": MAPPING_VERSION,
        "source_sha256": source.get("source_sha256"),
        "processed_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    if source["status"] == "no_data":
        report = {
            **metadata, "status": "no_data", "corp_code": company["corp_code"],
            "bsns_year": year, "reprt_code": report_code, "fs_div": basis,
            "reason": "OpenDART 013: 수집 자료 없음", "error_count": 0, "warning_count": 0,
            "published": False,
        }
        write_json(paths["validation"], report)
        return report

    if not paths["full"].is_file():
        raise FileNotFoundError(f"전체 재무제표 CSV 없음: {paths['full']}")
    source_csv_sha256 = sha256(paths["full"].read_bytes())
    rows = _read_csv(paths["full"])
    try:
        raw_payload = json.loads(raw_bytes)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("OpenDART 원본 JSON 파싱 실패") from exc
    if not isinstance(raw_payload, dict) or raw_payload.get("status") != "000" or not isinstance(raw_payload.get("list"), list):
        raise ValueError("OpenDART 원본 JSON 정상 응답 아님")
    _, reconstructed = normalize_full_financials(
        raw_payload["list"], company, year, report_code, basis, source["source_sha256"]
    )
    if rows != reconstructed:
        raise ValueError("전체 재무제표 CSV가 OpenDART 원본 재정규화 결과와 불일치")

    standardized, mapping = standardize_annual_financials(
        rows, company=company, year=year, report_code=report_code, financial_basis=basis
    )
    verification = validate_annual_financials(
        rows, standardized, company=company, year=year,
        report_code=report_code, financial_basis=basis, raw_dir=paths["raw_dir"],
    )
    report = {**verification, **metadata, "source_csv_sha256": source_csv_sha256,
              "published": verification["status"] in ("pass", "warning")}

    if report["published"]:
        # 검증된 결과만 분석용 파일로 게시
        write_csv(paths["standard"], STANDARD_COLUMNS, standardized)
        report["standardized_csv_sha256"] = sha256(paths["standard"].read_bytes())
        write_json(paths["standard_manifest"], mapping)
    write_json(paths["validation"], report)
    return report


def process_quality_batch(
    data_dir: Path, base_date: str, year: int, report_code: str,
    bases: tuple[str, ...], *, max_companies: int = 20,
    preferred_tasks: list[tuple[str, str]] | None = None,
    retry_failed: bool = False, execute: bool = False,
) -> dict[str, Any]:
    """완료된 수집 데이터의 표준화·검증 배치"""

    from dart_agent.ingestion.batch_full_financials import _completed, load_collection_queue

    if max_companies < 1:
        raise ValueError("표준화 대상 기업 수는 1 이상")
    rows = load_collection_queue(data_dir, base_date)
    companies = {row["corp_code"]: row for row in rows}
    tasks = [(row["corp_code"], basis) for row in rows for basis in bases]
    preferred = [key for key in (preferred_tasks or []) if key in tasks]
    ordered = list(dict.fromkeys(preferred + tasks))
    stats: Counter[str] = Counter()
    touched: set[str] = set()
    previews: list[dict[str, str]] = []

    if report_code != "11011":
        return {"status": "unsupported_report", "counts": {"unsupported_report": len(tasks)},
                "touched_companies": 0, "preview": []}

    for corp_code, basis in ordered:
        company = companies[corp_code]
        if not _completed(data_dir, company, year, report_code, basis):
            continue
        if _current(data_dir, company, year, report_code, basis):
            continue
        if not retry_failed and _failed_same_input(data_dir, company, year, report_code, basis):
            stats["previously_failed"] += 1
            continue
        if corp_code not in touched and len(touched) >= max_companies:
            break
        touched.add(corp_code)
        if not execute:
            stats["preview_tasks"] += 1
            if len(previews) < 8:
                previews.append({"corp_code": corp_code, "corp_name": company["corp_name"], "fs_div": basis})
            continue
        try:
            report = process_financial_quality(data_dir, company, year, report_code, basis)
            if report["status"] == "no_data":
                stats["quality_no_data"] += 1
            elif report["status"] == "pass":
                stats["quality_pass"] += 1
            elif report["status"] == "warning":
                stats["quality_warning"] += 1
            else:
                stats["quality_failed"] += 1
            print(
                f"{company['corp_name']}({company['stock_code']}) {basis}: "
                f"표준화·검증 {report['status']}, "
                f"오류 {report.get('error_count', 0)}건, 경고 {report.get('warning_count', 0)}건",
                flush=True,
            )
        except (ValueError, OSError, csv.Error, TypeError, KeyError) as exc:
            # 정제 데이터는 그대로 두고 재실행 가능한 오류 기록만 생성
            paths = _paths(data_dir, company, year, report_code, basis)
            source = _read_json(paths["source_manifest"]) or {}
            report = {
                "status": "fail", "pipeline_version": PIPELINE_VERSION,
                "mapping_version": MAPPING_VERSION, "source_sha256": source.get("source_sha256"),
                "corp_code": corp_code, "bsns_year": year,
                "reprt_code": report_code, "fs_div": basis,
                "source_csv_sha256": sha256(paths["full"].read_bytes()) if paths["full"].is_file() else None,
                "error_count": 1, "warning_count": 0,
                "issues": [{"severity": "error", "code": "pipeline_error", "detail": str(exc)}],
                "published": False,
                "processed_at_utc": datetime.now(timezone.utc).isoformat(),
            }
            write_json(paths["validation"], report)
            stats["quality_failed"] += 1
            print(f"{corp_code} {basis} 표준화·검증 실패: {exc}", flush=True)

    return {
        "status": "EXECUTE" if execute else "PREVIEW", "counts": dict(sorted(stats.items())),
        "touched_companies": len(touched), "preview": previews,
    }
