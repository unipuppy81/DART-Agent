"""전체 단위 테스트 + 24문항 검색 비교 + 신규 10기업 미판정 탐색을 한 번에 수행."""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def _execute(args: list[str], root: Path, timeout: int) -> int:
    try:
        return subprocess.run(args, cwd=root, timeout=timeout, check=False).returncode
    except subprocess.TimeoutExpired:
        print("검증 시간 제한을 초과했습니다.", file=sys.stderr)
        return 124


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="원문 검색 개선 종합 검증")
    parser.add_argument("--skip-tests", action="store_true", help="단위 테스트가 이미 끝난 경우에만 사용")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    commands = []
    if not args.skip_tests:
        commands.append(("전체 단위 테스트", [sys.executable, "-m", "pytest", "-q", "tests/unit"], 300))
    extended_review = root / "data/evaluation/filing_search_review_extended.csv"
    command = [sys.executable, "scripts/evaluation/evaluate_filing_search.py",
               "--benchmark", "benchmarks/filing_search_extended.json", "--methods",
               "lexical", "section_aware", "hybrid", "--output-dir",
               "data/reports/filing_search_quality/extended"]
    if not extended_review.exists():
        command += ["--review-out", "data/evaluation/filing_search_review_extended.csv"]
    commands.append(("24문항 기존·개선 검색기 비교", command, 150))
    probe_review = root / "data/evaluation/filing_search_probe_review.csv"
    command = [sys.executable, "scripts/evaluation/probe_filing_search.py", "--output-dir",
               "data/reports/filing_search_quality/probes"]
    if not probe_review.exists():
        command += ["--review-out", "data/evaluation/filing_search_probe_review.csv"]
    commands.append(("신규 수집 10개 기업 검색 탐색", command, 150))
    for idx, (label, cmd, timeout) in enumerate(commands, 1):
        print(f"[{idx}/{len(commands)}] {label}", flush=True)
        if _execute(cmd, root, timeout) != 0:
            print(f"실패: {label}", file=sys.stderr)
            return 1
    print("완료: 기존 일반 검색은 기본값으로 유지하며 개선 검색은 별도로 비교했습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
