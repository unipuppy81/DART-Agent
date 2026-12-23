"""사업보고서 여러 회차 수집을 유한한 범위에서 순차 실행한다.

기본 미리보기, --execute 없이는 다운로드를 시작하지 않는다.
API 한도/실패/중단 시 다음 회차로 진행하지 않는다.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
CHILD = ROOT / "scripts" / "ingestion" / "collect_filing_archive_all.py"


def build_commands(*, batches: int, batch_size: int, execute: bool,
                   year: int = 2025, as_of: str = "20261221", delay: float = 1.5) -> list[list[str]]:
    if not 1 <= batches <= 10 or not 1 <= batch_size <= 500 or batches * batch_size > 2500:
        raise ValueError("최대 10회, 회당 500기업, 총 2500기업 이하")
    if not 0.5 <= delay <= 10 or not 2015 <= year <= 2100:
        raise ValueError("연도 또는 요청 간격 오류")
    base = [sys.executable, str(CHILD), "--max-companies", str(batch_size),
            "--year", str(year), "--as-of", as_of, "--delay", str(delay)]
    if execute:
        base.append("--execute")
    return [base.copy() for _ in range(batches if execute else 1)]


def run_batches(commands: list[list[str]], *, runner: Callable[..., object] = subprocess.run,
                log_path: Path | None = None) -> tuple[int, list[dict]]:
    results: list[dict] = []
    for index, command in enumerate(commands, 1):
        print(f"[{index}/{len(commands)}] {'실제 수집' if '--execute' in command else '미리보기'}", flush=True)
        try:
            completed = runner(command, check=False, cwd=ROOT)
            code = int(completed.returncode)
        except KeyboardInterrupt:
            print("사용자 중단: 다음 회차를 실행하지 않습니다.", file=sys.stderr)
            return 130, results
        except OSError:
            print("자식 프로세스 실행 실패", file=sys.stderr)
            return 1, results
        row = {"time_utc": datetime.now(timezone.utc).isoformat(),
               "batch": index, "exit_code": code, "max_companies": int(command[command.index("--max-companies") + 1])}
        results.append(row)
        if log_path:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8", newline="\n") as out:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
        if code != 0:
            print(f"수집 회차 {index} 실패/호출 제한: 종료코드 {code}. 다음 회차 중지.", file=sys.stderr)
            return code, results
    return 0, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenDART 사업보고서 제한적 연속 수집 (기본 미리보기)")
    parser.add_argument("--execute", action="store_true", help="실제 API 다운로드")
    parser.add_argument("--batches", type=int, default=3, help="최대 실행 회차, 1~10")
    parser.add_argument("--batch-size", type=int, default=100, help="회차당 최대 기업, 1~500")
    parser.add_argument("--delay", type=float, default=1.5, help="API 요청 간 초, 0.5~10")
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--as-of", default="20261221")
    args = parser.parse_args(argv)
    try:
        commands = build_commands(batches=args.batches, batch_size=args.batch_size,
                                  execute=args.execute, year=args.year,
                                  as_of=args.as_of, delay=args.delay)
    except ValueError as exc:
        parser.error(str(exc))
    if args.execute:
        print(f"최대 {args.batches * args.batch_size}개를 {args.batches}회로 나눠 수집합니다. 기존 색인은 건너뜁니다.")
    else:
        print("미리보기 한 번만 실행합니다. 실제 수집에는 --execute 필요.")
    code, rows = run_batches(commands, log_path=ROOT / "data" / "operations" / "filing_collection" / "batch_sessions.jsonl" if args.execute else None)
    print(f"완료 회차: {len(rows)} / {len(commands)}, 종료 코드: {code}")
    return code


if __name__ == "__main__":
    sys.exit(main())
