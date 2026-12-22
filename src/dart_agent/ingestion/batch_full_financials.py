"""기업별 전체 재무제표 배치 수집·재개"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from dart_agent.clients.opendart import DartAPIError, DartClient, DartLimitError
from dart_agent.ingestion.full_financials import _load_full_response, _save_full_financials
from dart_agent.storage.files import find_cached_original, write_json


REPORT_CODES = {"11011", "11012", "11013", "11014"}
REQUIRED_COLUMNS = {
    "base_date", "corp_code", "corp_name", "market", "stock_code",
    "company_status", "source_sha256",
}
ALLOWED_STATUSES = {"READY_CONFIRMED", "READY_PROVISIONAL"}
ALLOWED_MARKETS = {"KOSPI", "KOSDAQ"}
SHA256_RE = re.compile(r"[a-fA-F0-9]{64}\Z")


def _utc_now() -> str:
    """UTC 처리 시각"""

    return datetime.now(timezone.utc).isoformat()


def _batch_dir(data_dir: Path, base_date: str, year: int, report_code: str) -> Path:
    """배치 실행 기록 경로"""

    return data_dir / "manifests" / "batch_full_financials" / base_date / str(year) / report_code


def _task_path(data_dir: Path, base_date: str, year: int, report_code: str,
               corp_code: str, basis: str) -> Path:
    """개별 작업 상태 경로"""

    return _batch_dir(data_dir, base_date, year, report_code) / "tasks" / corp_code / f"{basis}.json"


def _read_json(path: Path) -> dict[str, Any] | None:
    """JSON 파일 조회"""

    if not path.is_file():
        return None
    try:
        with path.open(encoding="utf-8") as handle:
            result = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None
    return result if isinstance(result, dict) else None


def load_collection_queue(data_dir: Path, base_date: str) -> list[dict[str, str]]:
    """잠정 기업이 포함된 검증된 수집 목록 조회"""

    if not re.fullmatch(r"[0-9]{8}", base_date):
        raise ValueError("기준일은 YYYYMMDD 형식이어야 합니다.")
    selection = data_dir / "manifests" / "listings" / base_date / "selection"
    summary = _read_json(selection / "selection_summary.json")
    if not summary or summary.get("base_date") != base_date:
        raise ValueError("상장기업 선정 보고서가 없거나 기준일이 다릅니다.")
    if summary.get("queue_includes_provisional") is not True:
        raise ValueError("잠정 기업 수집 대기열이 아닙니다. --include-provisional로 다시 생성하세요.")
    queue_path = selection / "company_collection_queue.csv"
    if not queue_path.is_file():
        raise FileNotFoundError(f"수집 대기열 없음: {queue_path}")
    with queue_path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not REQUIRED_COLUMNS.issubset(set(reader.fieldnames or [])):
            raise ValueError("수집 대기열 필수 컬럼 누락")
        rows = list(reader)
    if not rows or summary.get("queue_count") != len(rows):
        raise ValueError("수집 대기열 건수와 선정 보고서가 다릅니다.")

    seen: set[str] = set()
    for row in rows:
        corp_code = row["corp_code"]
        if row["base_date"] != base_date:
            raise ValueError(f"수집 대기열 기준일 불일치: {corp_code}")
        if not re.fullmatch(r"[0-9]{8}", corp_code):
            raise ValueError(f"기업 고유번호 형식 오류: {corp_code!r}")
        if corp_code in seen:
            raise ValueError(f"동일 기업 중복: {corp_code}")
        seen.add(corp_code)
        if row["market"] not in ALLOWED_MARKETS:
            raise ValueError(f"지원하지 않는 시장: {row['market']}")
        if row["company_status"] not in ALLOWED_STATUSES:
            raise ValueError(f"보류·제외 대상 포함: {corp_code}")
        if not re.fullmatch(r"[0-9A-Z]{6}", row["stock_code"]):
            raise ValueError(f"종목코드 형식 오류: {corp_code}")
        hashes = row["source_sha256"].split(",")
        if not hashes or any(not SHA256_RE.fullmatch(digest) for digest in hashes):
            raise ValueError(f"출처 해시 형식 오류: {corp_code}")
    return rows


def _completed(data_dir: Path, company: dict[str, str], year: int,
               report_code: str, basis: str) -> bool:
    """기존 수집 완료 기록과 저장 파일 확인"""

    corp_code = company["corp_code"]
    relative = Path(str(year)) / report_code / corp_code / basis
    manifest = _read_json(data_dir / "manifests" / "full_financials" / relative.with_suffix(".json"))
    if not manifest or manifest.get("status") not in {"ok", "no_data"}:
        return False
    if (manifest.get("corp_code"), manifest.get("bsns_year"), manifest.get("reprt_code"),
            manifest.get("fs_div")) != (corp_code, year, report_code, basis):
        return False
    digest = manifest.get("source_sha256", "")
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
        return False
    if manifest["status"] == "ok" and (
        not isinstance(manifest.get("raw_count"), int)
        or not isinstance(manifest.get("curated_count"), int)
        or manifest["raw_count"] <= 0
        or manifest["curated_count"] <= 0
    ):
        return False
    raw = data_dir / "raw" / "full_financials" / str(year) / report_code / corp_code / basis / f"{digest}.json"
    return (
        raw.is_file()
        and (data_dir / "staging" / "full_financials" / relative.with_suffix(".csv")).is_file()
        and (data_dir / "curated" / "full_financials" / relative.with_suffix(".csv")).is_file()
    )


def _save_task(data_dir: Path, base_date: str, year: int, report_code: str,
               company: dict[str, str], basis: str, *, status: str,
               attempts: int, detail: str = "", source_sha256: str = "") -> None:
    """개별 요청 체크포인트 저장"""

    write_json(
        _task_path(data_dir, base_date, year, report_code, company["corp_code"], basis),
        {
            "base_date": base_date,
            "corp_code": company["corp_code"],
            "corp_name": company["corp_name"],
            "bsns_year": year,
            "reprt_code": report_code,
            "fs_div": basis,
            "status": status,
            "attempts": attempts,
            "detail": detail,
            "source_sha256": source_sha256,
            "updated_at_utc": _utc_now(),
        },
    )


def _uncompleted_count(data_dir: Path, rows: list[dict[str, str]], year: int,
                       report_code: str, bases: tuple[str, ...]) -> int:
    """미완료 작업 수 집계"""

    return sum(
        1 for row in rows for basis in bases
        if not _completed(data_dir, row, year, report_code, basis)
    )


def collect_batch(
    data_dir: Path,
    base_date: str,
    year: int,
    report_code: str,
    bases: tuple[str, ...],
    *,
    max_companies: int = 20,
    max_api_calls: int = 40,
    delay_seconds: float = 0.7,
    max_attempts: int = 3,
    retry_failed: bool = False,
    execute: bool = False,
    client: DartClient | None = None,
) -> dict[str, Any]:
    """배치 수집·중단·재개 처리"""

    if not 2015 <= year <= 2100 or report_code not in REPORT_CODES:
        raise ValueError("사업연도 또는 보고서 코드 오류")
    if not bases or len(set(bases)) != len(bases) or set(bases) - {"CFS", "OFS"}:
        raise ValueError("재무기준은 중복 없는 CFS/OFS여야 합니다.")
    if max_companies < 1 or max_api_calls < 1 or max_attempts < 1 or delay_seconds < 0:
        raise ValueError("배치 처리 한도 또는 호출 간격 오류")
    if execute and client is None:
        raise ValueError("실행 모드에 OpenDART 클라이언트가 필요합니다.")

    rows = load_collection_queue(data_dir, base_date)
    total_tasks = len(rows) * len(bases)
    pending_before = _uncompleted_count(data_dir, rows, year, report_code, bases)
    stats: Counter[str] = Counter()
    stop_reason = "NONE"
    touched_companies = 0
    preview: list[dict[str, str]] = []
    completed_tasks: list[tuple[str, str]] = []

    for company in rows:
        pending_bases = [basis for basis in bases if not _completed(
            data_dir, company, year, report_code, basis
        )]
        if not pending_bases:
            continue

        executable_bases: list[tuple[str, int]] = []
        for basis in pending_bases:
            state = _read_json(_task_path(
                data_dir, base_date, year, report_code, company["corp_code"], basis
            )) or {}
            attempts = int(state.get("attempts", 0))
            if state.get("status") == "FAILED" and attempts >= max_attempts and not retry_failed:
                stats["retry_exhausted"] += 1
                continue
            executable_bases.append((basis, attempts))
        if not executable_bases:
            continue
        if touched_companies >= max_companies:
            stop_reason = "COMPANY_BUDGET"
            break
        touched_companies += 1

        for basis, attempts in executable_bases:
            category = f"full_financials/{year}/{report_code}/{company['corp_code']}/{basis}"
            needs_api = find_cached_original(data_dir, category, "json") is None
            if needs_api and stats["api_calls"] >= max_api_calls:
                stop_reason = "API_BUDGET"
                break
            if not execute:
                stats["preview_tasks"] += 1
                if needs_api:
                    stats["api_calls"] += 1
                if len(preview) < 8:
                    preview.append({
                        "corp_code": company["corp_code"], "corp_name": company["corp_name"],
                        "basis": basis, "source": "API" if needs_api else "CACHE",
                    })
                continue

            if needs_api:
                stats["api_calls"] += 1
            try:
                response, digest, mode = _load_full_response(
                    client, data_dir, company["corp_code"], year, report_code, basis, False
                )
                result = _save_full_financials(
                    data_dir, company, year, report_code, basis, response, digest, mode
                )
                if result["status"] == "ok" and result["curated_count"] == 0:
                    raise ValueError("정상 응답에 유효한 정제 행이 없습니다.")
                status = "DONE" if result["status"] == "ok" else "NO_DATA"
                completed_tasks.append((company["corp_code"], basis))
                _save_task(
                    data_dir, base_date, year, report_code, company, basis,
                    status=status, attempts=attempts + 1, source_sha256=digest,
                )
                stats["success" if status == "DONE" else "no_data"] += 1
                stats["cache_used" if mode == "cache" else "api_success"] += 1
                print(
                    f"{company['corp_name']}({company['stock_code']}) {basis}: "
                    f"{result['status']}, 원본 {result['raw_count']}행, "
                    f"정제 {result['curated_count']}행, {mode}", flush=True,
                )
            except KeyboardInterrupt:
                _save_task(
                    data_dir, base_date, year, report_code, company, basis,
                    status="INTERRUPTED", attempts=attempts,
                )
                stop_reason = "USER_INTERRUPT"
                stats["interrupted"] += 1
                break
            except DartLimitError as exc:
                _save_task(
                    data_dir, base_date, year, report_code, company, basis,
                    status="LIMIT_STOP", attempts=attempts, detail=str(exc),
                )
                stop_reason = "RATE_LIMIT"
                stats["rate_limit_stops"] += 1
                break
            except (DartAPIError, OSError, ValueError) as exc:
                _save_task(
                    data_dir, base_date, year, report_code, company, basis,
                    status="FAILED", attempts=attempts + 1, detail=f"{type(exc).__name__}: {exc}",
                )
                stats["failed"] += 1
                print(f"{company['corp_code']} {basis} 실패: {exc}", file=sys.stderr, flush=True)
            finally:
                if needs_api and delay_seconds > 0 and stop_reason not in {"RATE_LIMIT", "USER_INTERRUPT"}:
                    try:
                        time.sleep(delay_seconds)
                    except KeyboardInterrupt:
                        stop_reason = "USER_INTERRUPT"
                        stats["interrupted"] += 1
        if stop_reason != "NONE":
            break

    remaining = _uncompleted_count(data_dir, rows, year, report_code, bases)
    report = {
        "base_date": base_date,
        "bsns_year": year,
        "reprt_code": report_code,
        "fs_div": list(bases),
        "mode": "EXECUTE" if execute else "PREVIEW",
        "collection_policy": "READY_CONFIRMED 및 READY_PROVISIONAL만 사용",
        "queue_companies": len(rows),
        "queue_sha256": hashlib.sha256((
            data_dir / "manifests" / "listings" / base_date / "selection" / "company_collection_queue.csv"
        ).read_bytes()).hexdigest(),
        "total_tasks": total_tasks,
        "pending_before": pending_before,
        "pending_after": remaining if execute else pending_before,
        "touched_companies": touched_companies,
        "max_companies": max_companies,
        "max_api_calls": max_api_calls,
        "max_attempts": max_attempts,
        "stop_reason": stop_reason,
        "counts": dict(sorted(stats.items())),
        "preview": preview,
        "completed_tasks": completed_tasks,
        "executed_at_utc": _utc_now(),
    }
    if execute:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        output = _batch_dir(data_dir, base_date, year, report_code) / "runs" / f"{run_id}.json"
        write_json(output, report)
        report["report_path"] = str(output)
    return report


def run(argv: list[str] | None = None) -> int:
    """수집 대기열 배치 실행"""

    parser = argparse.ArgumentParser(description="OpenDART 전체 재무제표 기업별 배치 수집")
    parser.add_argument("--as-of", required=True, help="상장기업 기준일 YYYYMMDD")
    parser.add_argument("--year", required=True, type=int, help="사업연도")
    parser.add_argument("--report-code", default="11011", choices=sorted(REPORT_CODES))
    parser.add_argument("--fs-div", nargs="+", choices=("CFS", "OFS"), default=["CFS", "OFS"])
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--max-companies", type=int, default=20, help="이번 실행의 최대 미완료 기업 수")
    parser.add_argument("--max-api-calls", type=int, default=40, help="이번 실행의 최대 신규 API 요청 수")
    parser.add_argument("--delay-seconds", type=float, default=0.7, help="API 요청 간 대기 초")
    parser.add_argument("--max-attempts", type=int, default=3, help="일반 실패 재시도 누적 한도")
    parser.add_argument("--retry-failed", action="store_true", help="재시도 한도 도달 항목 다시 시도")
    parser.add_argument("--execute", action="store_true", help="실제 수집 실행, 기본은 미리보기")
    parser.add_argument("--max-quality-companies", type=int, default=None, help="표준화·검증 최대 기업 수")
    parser.add_argument("--retry-quality", action="store_true", help="기존 검증 실패 항목 재검사")
    args = parser.parse_args(argv)

    options = dict(
        data_dir=args.data_dir, base_date=args.as_of, year=args.year,
        report_code=args.report_code, bases=tuple(dict.fromkeys(args.fs_div)),
        max_companies=args.max_companies, max_api_calls=args.max_api_calls,
        delay_seconds=args.delay_seconds, max_attempts=args.max_attempts,
        retry_failed=args.retry_failed, execute=args.execute,
    )
    try:
        if args.execute:
            load_dotenv(dotenv_path=Path.cwd() / ".env")
            api_key = (os.getenv("OPENDART_API_KEY") or os.getenv("DART_API_KEY") or "").strip()
            if not api_key:
                raise ValueError("OpenDART API 키가 없습니다. .env 파일을 확인하세요.")
            with DartClient(api_key) as client:
                result = collect_batch(**options, client=client)
        else:
            result = collect_batch(**options)
    except (ValueError, OSError, csv.Error) as exc:
        print(f"재무제표 배치 수집 중단: {exc}", file=sys.stderr)
        return 1

    label = "수집" if args.execute else "미리보기"
    print(
        f"{label}: 전체 기업 {result['queue_companies']}개, 작업 {result['total_tasks']}건, "
        f"미완료 {result['pending_after']}건, 이번 실행 대상 기업 {result['touched_companies']}개"
    )
    print(f"처리 통계: {result['counts']}, 중단 사유: {result['stop_reason']}")
    for item in result["preview"]:
        print(f"[예정] {item['corp_name']}({item['corp_code']}) {item['basis']} {item['source']}")
    if result.get("report_path"):
        print(f"실행 기록: {result['report_path']}")
    quality = None
    if args.execute:
        from dart_agent.financial.batch_quality import process_quality_batch

        try:
            quality = process_quality_batch(
                args.data_dir, args.as_of, args.year, args.report_code,
                tuple(dict.fromkeys(args.fs_div)),
                max_companies=(args.max_companies if args.max_quality_companies is None
                               else args.max_quality_companies),
                preferred_tasks=result["completed_tasks"],
                retry_failed=args.retry_quality, execute=True,
            )
        except (ValueError, OSError, csv.Error) as exc:
            print(f"표준화·검증 실행 중단: {exc}", file=sys.stderr)
            return 1
        print(f"표준화·검증 통계: {quality['counts']}, 대상 기업 {quality['touched_companies']}개")
    if result["stop_reason"] == "USER_INTERRUPT":
        return 130
    if result["stop_reason"] == "RATE_LIMIT":
        return 2
    if quality and quality["counts"].get("quality_failed"):
        return 1
    return 1 if result["counts"].get("failed") or result["counts"].get("retry_exhausted") else 0


def main() -> None:
    """CLI 실행"""

    sys.exit(run())


if __name__ == "__main__":
    main()
