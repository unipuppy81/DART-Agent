"""재무 데이터 운영 상장기업 커버리지·데이터 품질·DB 게시 상태 점검."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


REPORT_CODE = "11011"
BASES = ("CFS", "OFS")
VALID_MARKETS = {"KOSPI", "KOSDAQ"}
READY_STATUSES = {"READY_CONFIRMED", "READY_PROVISIONAL"}
QUALITY_STATUSES = {"pass", "warning", "fail", "no_data"}
HASH_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
QUEUE_COLUMNS = {"base_date", "corp_code", "corp_name", "market", "stock_code", "company_status"}
MASTER_COLUMNS = {"base_date", "corp_code", "market", "primary_stock_code", "company_status"}
LINK_COLUMNS = {"base_date", "corp_code", "market", "stock_code", "match_status"}


class CoverageError(ValueError):
    """필수 입력/교차 검증 실패."""


@dataclass(frozen=True)
class DatabaseRecord:
    """DB 품질 상태와 게시 가능한 지표 수."""

    status: str
    validation_sha256: str
    metric_count: int
    queryable_count: int
    warning_approved: bool = False


def _read_csv(path: Path, required: set[str]) -> list[dict[str, str]]:
    """CSV 헤더와 입력 파일 존재 확인."""

    if not path.is_file():
        raise CoverageError(f"입력 CSV 없음: {path}")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not required.issubset(set(reader.fieldnames or [])):
            raise CoverageError(f"필수 CSV 컬럼 누락: {path}")
        return list(reader)


def _read_json(path: Path) -> dict[str, Any] | None:
    """누락 및 손상된 매니페스트를 구분."""

    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"_invalid": True}
    return data if isinstance(data, dict) else {"_invalid": True}


def _sha256(path: Path) -> str:
    """파일 SHA-256 스트리밍 계산."""

    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _bytes_under(path: Path) -> int:
    """선택한 기간의 저장 공간만 실측."""

    if not path.exists():
        return 0
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def load_market_selection(data_dir: Path, as_of: str) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """KRX 기업마스터·종목매핑·수집 대기열을 서로 대조."""

    try:
        datetime.strptime(as_of, "%Y%m%d")
    except ValueError as exc:
        raise CoverageError("기준일은 YYYYMMDD 형식이어야 함") from exc
    listing = data_dir / "curated" / "listings" / as_of
    selection = data_dir / "manifests" / "listings" / as_of / "selection"
    queue = _read_csv(selection / "company_collection_queue.csv", QUEUE_COLUMNS)
    master = _read_csv(listing / "company_master.csv", MASTER_COLUMNS)
    links = _read_csv(listing / "company_links.csv", LINK_COLUMNS)
    summary = _read_json(selection / "selection_summary.json")
    if not summary or summary.get("_invalid") or summary.get("base_date") != as_of:
        raise CoverageError("수집 대상 선정 보고서 누락·손상·기준일 불일치")
    if summary.get("queue_includes_provisional") is not True:
        raise CoverageError("잠정 기업 포함 수집 대기열과 기준이 다름")
    if summary.get("queue_count") != len(queue):
        raise CoverageError("선정 보고서와 대기열 기업 수 불일치")
    if not queue:
        raise CoverageError("수집 기업 대기열이 비어 있음")
    by_corp: dict[str, dict[str, str]] = {}
    for row in master:
        code = row["corp_code"]
        if not re.fullmatch(r"[0-9]{8}", code) or code in by_corp or row["base_date"] != as_of:
            raise CoverageError(f"기업마스터 기업 코드 중복·형식·기준일 오류: {code}")
        by_corp[code] = row
    link_keys: set[tuple[str, str, str]] = set()
    seen_stocks: set[tuple[str, str]] = set()
    market_securities: Counter[str] = Counter()
    for row in links:
        if row["base_date"] != as_of or row["market"] not in VALID_MARKETS:
            raise CoverageError("KRX 종목 매핑 기준일·시장 오류")
        stock_key = (row["market"], row["stock_code"])
        if stock_key in seen_stocks:
            raise CoverageError(f"KRX 종목 매핑 중복: {stock_key}")
        seen_stocks.add(stock_key)
        market_securities[row["market"]] += 1
        link_keys.add((row["corp_code"], *stock_key))
    queue_codes: set[str] = set()
    queue_stocks: set[tuple[str, str]] = set()
    queue_markets: Counter[str] = Counter()
    queue_statuses: Counter[str] = Counter()
    for row in queue:
        code, stock = row["corp_code"], row["stock_code"]
        if (not re.fullmatch(r"[0-9]{8}", code)
                or not re.fullmatch(r"[0-9A-Z]{6}", stock)
                or code in queue_codes or (row["market"], stock) in queue_stocks
                or row["base_date"] != as_of or row["market"] not in VALID_MARKETS
                or row["company_status"] not in READY_STATUSES):
            raise CoverageError(f"대기열 기업·종목 중복 또는 형식 오류: {code}")
        source = by_corp.get(code)
        if source is None or any((
            source["market"] != row["market"],
            source["primary_stock_code"] != stock,
            source["company_status"] != row["company_status"],
        )):
            raise CoverageError(f"대기열과 기업마스터 불일치: {code}")
        if (code, row["market"], stock) not in link_keys:
            raise CoverageError(f"KRX 종목 매핑에서 찾을 수 없는 대상: {code}/{stock}")
        queue_codes.add(code)
        queue_stocks.add((row["market"], stock))
        queue_markets[row["market"]] += 1
        queue_statuses[row["company_status"]] += 1
    for row in master:
        if row["company_status"] in READY_STATUSES and row["corp_code"] not in queue_codes:
            raise CoverageError(f"선정 완료 기업이 수집 대기열에서 누락: {row['corp_code']}")
    market_info: dict[str, Any] = {
        "queue_companies": len(queue),
        "master_companies": len(master),
        "krx_security_rows": dict(sorted(market_securities.items())),
        "queue_by_market": dict(sorted(queue_markets.items())),
        "queue_by_status": dict(sorted(queue_statuses.items())),
        "master_by_status": dict(sorted(Counter(row["company_status"] for row in master).items())),
        "queue_sha256": _sha256(selection / "company_collection_queue.csv"),
        "company_master_sha256": _sha256(listing / "company_master.csv"),
        "krx_links_sha256": _sha256(listing / "company_links.csv"),
        "provisional_included": True,
    }
    return queue, market_info


def _task_paths(data_dir: Path, as_of: str, year: int, report_code: str,
                corp_code: str, basis: str) -> dict[str, Path]:
    """기존 수집·검증 파일 규약 사용."""

    relative = Path(str(year)) / report_code / corp_code / basis
    return {
        "source": data_dir / "manifests" / "full_financials" / relative.with_suffix(".json"),
        "validation": data_dir / "manifests" / "financial_validation" / relative.with_suffix(".json"),
        "checkpoint": data_dir / "manifests" / "batch_full_financials" / as_of / str(year) / report_code / "tasks" / corp_code / f"{basis}.json",
        "raw_dir": data_dir / "raw" / "full_financials" / str(year) / report_code / corp_code / basis,
        "staging": data_dir / "staging" / "full_financials" / relative.with_suffix(".csv"),
        "curated": data_dir / "curated" / "full_financials" / relative.with_suffix(".csv"),
        "standard": data_dir / "curated" / "standardized_financials" / relative.with_suffix(".csv"),
    }


def scan_coverage(data_dir: Path, as_of: str, year: int,
                  db_records: dict[tuple[str, str], DatabaseRecord],
                  *, report_code: str = REPORT_CODE, verify_hashes: bool = False,
                  measured_db_bytes: int | None = None,
                  query_latency_ms: list[float] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """수집·검증·적재 전 단계의 기업별 상태와 복구 작업 분류."""

    if report_code != REPORT_CODE or not 2015 <= year <= 2100:
        raise CoverageError("현재는 11011 연간 사업보고서와 유효 사업연도만 지원")
    queue, market_info = load_market_selection(data_dir, as_of)
    expected = {(row["corp_code"], basis) for row in queue for basis in BASES}
    if any(key[1] not in BASES for key in db_records):
        raise CoverageError("DB에 알 수 없는 재무제표 기준 존재")
    db_extras = sorted(set(db_records) - expected)
    records: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    problems: Counter[str] = Counter()
    actions: Counter[str] = Counter()
    by_market: dict[str, Counter[str]] = {market: Counter() for market in sorted(VALID_MARKETS)}

    for company in queue:
        for basis in BASES:
            corp_code = company["corp_code"]
            paths = _task_paths(data_dir, as_of, year, report_code, corp_code, basis)
            source = _read_json(paths["source"])
            validation = _read_json(paths["validation"])
            checkpoint = _read_json(paths["checkpoint"])
            problems_here: list[str] = []
            checkpoint_status = (checkpoint or {}).get("status", "MISSING")
            source_status = (source or {}).get("status", "missing")
            quality_status = (validation or {}).get("status", "missing")
            digest = (source or {}).get("source_sha256")
            valid_source = bool(source and not source.get("_invalid")
                                and source_status in {"ok", "no_data"}
                                and source.get("corp_code") == corp_code
                                and source.get("bsns_year") == year
                                and source.get("reprt_code") == report_code
                                and source.get("fs_div") == basis
                                and isinstance(digest, str) and HASH_PATTERN.fullmatch(digest))
            raw = paths["raw_dir"] / f"{digest}.json" if valid_source else None
            complete = bool(valid_source and raw and raw.is_file()
                            and paths["staging"].is_file() and paths["curated"].is_file())
            if source and source.get("_invalid"):
                problems_here.append("source_manifest_invalid")
            elif source and not valid_source:
                problems_here.append("source_manifest_inconsistent")
            elif complete and verify_hashes and raw and _sha256(raw) != digest:
                complete = False
                problems_here.append("raw_sha256_mismatch")
            elif valid_source and not complete:
                problems_here.append("source_files_missing")

            validation_sha = None
            quality_valid = bool(complete and validation and not validation.get("_invalid")
                                 and quality_status in QUALITY_STATUSES
                                 and validation.get("corp_code") == corp_code
                                 and validation.get("bsns_year") == year
                                 and validation.get("reprt_code") == report_code
                                 and validation.get("fs_div") == basis
                                 and validation.get("source_sha256") == digest
                                 and (source_status == "no_data") == (quality_status == "no_data"))
            if complete and validation and not quality_valid:
                problems_here.append("validation_manifest_inconsistent")
            if quality_valid:
                validation_sha = _sha256(paths["validation"])
                if quality_status in {"pass", "warning"}:
                    if validation.get("published") is not True or not paths["standard"].is_file():
                        quality_valid = False
                        problems_here.append("standardized_file_missing")
                    elif verify_hashes and _sha256(paths["standard"]) != validation.get("standardized_csv_sha256"):
                        quality_valid = False
                        problems_here.append("standardized_sha256_mismatch")
                elif validation.get("published") is True:
                    quality_valid = False
                    problems_here.append("unpublishable_status_published")
            issues = (validation or {}).get("issues", [])
            if not isinstance(issues, list):
                issues = []
            issue_codes = [issue["code"] for issue in issues
                           if isinstance(issue, dict) and isinstance(issue.get("code"), str)]
            for issue in issue_codes:
                counts[f"issue:{issue}"] += 1
            db = db_records.get((corp_code, basis))
            if not complete:
                action = "INSPECT_SOURCE" if source else "COLLECT"
            elif not quality_valid:
                action = "INSPECT_QUALITY" if validation else "VALIDATE"
            elif db is None:
                action = "LOAD_DB"
            elif db.status != quality_status or db.validation_sha256 != validation_sha:
                problems_here.append("db_quality_hash_or_status_mismatch")
                action = "RELOAD_DB"
            elif quality_status == "fail":
                action = "REVIEW_FAIL"
            elif quality_status == "no_data":
                action = "NO_DATA"
            elif quality_status == "warning" and not db.warning_approved:
                action = "REVIEW_WARNING"
            elif db.queryable_count == 0:
                problems_here.append("queryable_metrics_empty")
                action = "INSPECT_QUERYABLE"
            else:
                action = "READY"

            if db is not None and db.status in {"fail", "no_data"} and (db.metric_count or db.queryable_count):
                problems_here.append("quarantined_metrics_visible")
                action = "INSPECT_DB"
            if db is not None and db.queryable_count > db.metric_count:
                problems_here.append("queryable_exceeds_stored")
                action = "INSPECT_DB"
            if (db is not None and db.status == "warning" and not db.warning_approved
                    and db.queryable_count > 0):
                problems_here.append("unapproved_warning_visible")
                action = "INSPECT_DB"
            for problem in set(problems_here):
                problems[problem] += 1
            actions[action] += 1
            by_market[company["market"]]["expected_tasks"] += 1
            by_market[company["market"]]["collected"] += int(complete)
            by_market[company["market"]]["validated"] += int(quality_valid)
            by_market[company["market"]]["db_recorded"] += int(db is not None)
            by_market[company["market"]]["queryable_tasks"] += int(action == "READY")
            by_market[company["market"]][f"quality_{quality_status}"] += 1
            counts[f"source:{source_status}"] += 1
            counts[f"quality:{quality_status}"] += 1
            counts["collected"] += int(complete)
            counts["validated"] += int(quality_valid)
            counts["db_recorded"] += int(db is not None)
            counts["queryable_tasks"] += int(action == "READY")
            counts["stored_metrics"] += db.metric_count if db else 0
            counts["queryable_metrics"] += db.queryable_count if db else 0
            records.append({
                "corp_code": corp_code, "corp_name": company["corp_name"],
                "stock_code": company["stock_code"], "market": company["market"],
                "company_status": company["company_status"], "year": year,
                "reprt_code": report_code, "fs_div": basis,
                "checkpoint_status": checkpoint_status,
                "source_status": source_status, "source_complete": complete,
                "quality_status": quality_status, "quality_valid": quality_valid,
                "db_status": db.status if db else "missing",
                "db_metric_count": db.metric_count if db else 0,
                "queryable_metric_count": db.queryable_count if db else 0,
                "warning_approved": db.warning_approved if db else False,
                "action": action, "issues": ",".join(sorted(set(issue_codes))),
                "problems": ",".join(sorted(set(problems_here))),
            })
    raw_bytes = _bytes_under(data_dir / "raw" / "full_financials" / str(year) / report_code)
    curated_bytes = _bytes_under(data_dir / "curated" / "full_financials" / str(year) / report_code)
    standard_bytes = _bytes_under(data_dir / "curated" / "standardized_financials" / str(year) / report_code)
    task_count = len(expected)
    duration_samples = sorted(query_latency_ms or [])
    result: dict[str, Any] = {
        "as_of": as_of, "year": year, "report_code": report_code,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "db_read_only": True, "verify_hashes": verify_hashes,
        "market": market_info, "expected_tasks": task_count,
        "by_market": {market: dict(sorted(values.items())) for market, values in by_market.items()},
        "counts": dict(sorted(counts.items())),
        "actions": dict(sorted(actions.items())),
        "problems": dict(sorted(problems.items())),
        "extra_db_tasks": [{"corp_code": corp, "fs_div": fs} for corp, fs in db_extras],
        "storage_bytes": {"raw": raw_bytes, "curated": curated_bytes,
                          "standardized": standard_bytes, "postgres_tables": measured_db_bytes},
        "db_sample_query_latency_ms": duration_samples,
        "coverage_pct": {name: round(counts[name] / task_count * 100, 2)
                         for name in ("collected", "validated", "db_recorded", "queryable_tasks")},
        "requires_attention": bool(problems or db_extras or any(actions[k] for k in (
            "COLLECT", "INSPECT_SOURCE", "VALIDATE", "INSPECT_QUALITY", "LOAD_DB",
            "RELOAD_DB", "INSPECT_DB", "INSPECT_QUERYABLE", "REVIEW_FAIL", "REVIEW_WARNING"))),
    }
    return result, records


def write_reports(output_dir: Path, report: dict[str, Any],
                  records: list[dict[str, Any]]) -> dict[str, Path]:
    """전체 상태·복구 작업 목록·요약 보고서 저장."""

    if not records:
        raise CoverageError("저장할 작업 행 없음")
    output_dir.mkdir(parents=True, exist_ok=True)
    run_stamp = datetime.fromisoformat(report["generated_at_utc"]).strftime("%Y%m%dT%H%M%S%fZ")
    stem = f"financial_coverage_{report['as_of']}_{report['year']}_{run_stamp}"
    outputs = {ext: output_dir / f"{stem}.{ext}" for ext in ("json", "csv", "md")}
    retry_path = output_dir / f"{stem}_work_queue.csv"
    outputs["work_queue"] = retry_path
    outputs["json"].write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    fields = list(records[0])
    _write_csv(outputs["csv"], fields, records)
    _write_csv(retry_path, fields, [row for row in records if row["action"] not in {"READY", "NO_DATA"}])
    market = report["market"]
    counts, actions = report["counts"], report["actions"]
    lines = [
        "# 재무 데이터 운영 전수 커버리지 점검", "",
        f"- 기준일: {report['as_of']} / 사업연도: {report['year']} / 보고서: {report['report_code']}",
        f"- 수집 대상 기업: {market['queue_companies']}개 (KOSPI {market['queue_by_market'].get('KOSPI', 0)} / KOSDAQ {market['queue_by_market'].get('KOSDAQ', 0)})",
        f"- 기업마스터: {market['master_companies']}개 / KRX 매핑 종목: {sum(market['krx_security_rows'].values())}개 (분모가 다름)",
        f"- 기대 작업: {report['expected_tasks']}건 (기업 × CFS/OFS)",
        f"- 수집 완료: {counts['collected']}건 ({report['coverage_pct']['collected']}%)",
        f"- 품질 검증 기록: {counts['validated']}건 ({report['coverage_pct']['validated']}%)",
        f"- PostgreSQL 상태 적재: {counts['db_recorded']}건 ({report['coverage_pct']['db_recorded']}%)",
        f"- 조회 가능 작업: {counts['queryable_tasks']}건 ({report['coverage_pct']['queryable_tasks']}%)",
        f"- 보관 지표 {counts['stored_metrics']}행 / 조회 가능 지표 {counts['queryable_metrics']}행",
        "", "## 품질 상태", "",
    ]
    for status in ("pass", "warning", "fail", "no_data", "missing"):
        lines.append(f"- {status}: {counts.get('quality:' + status, 0)}건")
    lines.extend(["", "## 시장별 작업 현황", ""])
    for market, m in report["by_market"].items():
        lines.append(f"- {market}: 대상 {m.get('expected_tasks', 0)}건 / 수집 {m.get('collected', 0)}건 / 검증 {m.get('validated', 0)}건 / DB {m.get('db_recorded', 0)}건 / 조회 {m.get('queryable_tasks', 0)}건")
    lines.extend(["", "## 조치 구분", ""])
    for status, total in sorted(actions.items()):
        lines.append(f"- {status}: {total}건")
    lines.extend(["", "## 이상 감지", ""])
    for status, total in sorted(report["problems"].items()):
        lines.append(f"- {status}: {total}건")
    lines.append(f"- DB 기대 범위 밖 작업: {len(report['extra_db_tasks'])}건")
    lines.extend(["", "## 저장 공간", ""])
    for name, total in report["storage_bytes"].items():
        lines.append(f"- {name}: {total:,} bytes" if total is not None else f"- {name}: 미측정")
    if report["db_sample_query_latency_ms"]:
        samples = report["db_sample_query_latency_ms"]
        lines.extend(["", f"- 읽기 전용 표본 쿼리 {len(samples)}회: 최소 {samples[0]:.2f} ms / 최대 {samples[-1]:.2f} ms"])
    lines.extend([
        "", "## 복구 원칙", "",
        "- COLLECT: 기존 배치의 미리보기 후 Checkpoint 재개. API 제한시 실행 중단.",
        "- VALIDATE: 수집 완료 건만 표준화·품질 검증 재실행.",
        "- LOAD_DB / RELOAD_DB: 기존 품질 게이트 적재기 사용. 적재 전 검증 보고서 해시 재확인.",
        "- REVIEW_FAIL: 계정 매핑·통화·정합성 검토. 재수집 성공으로 간주하지 않음.",
        "- REVIEW_WARNING: 검토·승인 전 사용자 조회 제외.",
        "- NO_DATA: OpenDART 미제공으로 별도 집계. 무한 재시도하지 않음.",
        "- work_queue.csv는 검토용이며 자동 API 호출 명령 파일이 아님.",
        "- 이 보고서의 커버리지는 선정된 기업 대기열 기준이고 KRX 전 종목 대비 비율이 아님.",
        "",
    ])
    outputs["md"].write_text("\n".join(lines), encoding="utf-8")
    return outputs


def _write_csv(path: Path, fields: list[str], rows: Iterable[dict[str, Any]]) -> None:
    """Excel에서도 열리는 UTF-8 CSV 저장."""

    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
