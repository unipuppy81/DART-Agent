"""검색/인간판정/재무공시 분석/수집계획 통합 검증. OpenDART 원문 다운로드 없음."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def execute(root: Path, cmd: list[str], timeout: int) -> bool:
    try:
        return subprocess.run([sys.executable, *cmd], cwd=root, check=False, timeout=timeout).returncode == 0
    except subprocess.TimeoutExpired:
        print("명령 실행 시간 제한 초과", file=sys.stderr)
        return False


def verify_json(path: Path) -> None:
    result = json.loads(path.read_text(encoding="utf-8"))
    if result.get("search_method") != "hybrid":
        raise ValueError("종합분석에서 hybrid가 사용되지 않았습니다.")
    if not result.get("financial", {}).get("answer"):
        raise ValueError("정량 재무분석 결과 없음")
    if len(result.get("coverage", [])) != 2 or any(row["status"] != "indexed" for row in result["coverage"]):
        raise ValueError("두 기업 사업보고서 색인이 검증되지 않았습니다.")
    audit = result.get("audit", {})
    if not audit.get("all_supported") or audit.get("unsupported_claims") != 0:
        raise ValueError("공시 인용 검증 실패")
    if not result.get("claims"):
        raise ValueError("검증된 원문 인용이 없습니다.")
    if any(item.get("verification") != "verbatim_substring" for item in result["claims"]):
        raise ValueError("원문에 없는 인용이 포함됐습니다.")
    print("종합분석 검증: hybrid / 기업 2개 / 인용", len(result["claims"]), "건 / 문제 없음")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DART 빅스텝: 전체 테스트, 검색 평가, 종합분석, 수집 미리보기")
    parser.add_argument("--skip-tests", action="store_true")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    report = "data/reports/integrated_analysis/bigstep_comparison"
    steps: list[tuple[str, list[str], int]] = []
    if not args.skip_tests:
        steps.append(("전체 단위 테스트", ["-m", "pytest", "-q", "tests/unit"], 300))
    steps.append(("24문항 검색기 비교", ["scripts/evaluation/evaluate_filing_search.py", "--benchmark", "benchmarks/filing_search_extended.json", "--methods", "lexical", "section_aware", "hybrid", "--output-dir", "data/reports/filing_search_quality/bigstep"], 180))
    if (root / "data/evaluation/filing_search_review_extended.csv").exists():
        steps.append(("인간 판정 검색 품질 재평가", ["tools/evaluate_human_search.py"], 90))
    else:
        print("알림: 원본 검토 CSV가 없어 인간 판정 재평가는 생략됩니다.")
    steps.append(("신규 기업 검색 탐색", ["scripts/evaluation/probe_filing_search.py", "--output-dir", "data/reports/filing_search_quality/bigstep_probes"], 180))
    steps.extend([
        ("실제 DB + 원문 종합분석", ["scripts/agent/run_integrated_analysis.py",
         "삼성전자와 SK하이닉스의 2025년 연결 수익성 재무건전성 사업구조 위험요인 종합 비교",
         "--search-method", "hybrid", "--output", report + ".md", "--json-output", report + ".json"], 300),
        ("PASS 수집 대상 미리보기", ["scripts/ingestion/collect_filing_archive_all.py", "--max-companies", "50"], 120),
    ])
    for n, (label, cmd, timeout) in enumerate(steps, 1):
        print(f"[{n}/{len(steps)}] {label}", flush=True)
        if not execute(root, cmd, timeout):
            print(f"실패: {label}", file=sys.stderr)
            return 1
    try:
        verify_json(root / (report + ".json"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"결과 검증 실패: {exc}", file=sys.stderr)
        return 1
    print("모든 검증 완료. 실제 원문 다운로드는 실행하지 않았습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
