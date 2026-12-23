"""모든 단위 테스트와 실제 정량·정성 종합분석을 한 번에 검증하는 로컬 명령.

API 키와 DB 접속정보는 실행 로그에 출력하지 않는다.
원문/DB를 수정하지 않고 보고서 두 개만 data/reports/에 저장한다.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


DEFAULT_QUESTION = "삼성전자와 SK하이닉스의 2025년 연결 수익성 재무건전성 사업구조 위험요인 종합 비교"


def _run(command: list[str], *, root: Path, timeout: int) -> int:
    try:
        result = subprocess.run(command, cwd=root, timeout=timeout, check=False)
        return result.returncode
    except subprocess.TimeoutExpired:
        print("검증 중 시간 제한에 도달했습니다.", file=sys.stderr)
        return 124


def _check_report(json_path: Path, *, require_both: bool) -> None:
    body = json.loads(json_path.read_text(encoding="utf-8"))
    audit = body.get("audit") or {}
    if audit.get("unsupported_claims") != 0 or audit.get("all_supported") is not True:
        raise ValueError("인용 출처 검증 실패")
    claims = body.get("claims", [])
    if (not isinstance(claims, list) or audit.get("checked_claims") != len(claims)
            or not all(item.get("verification") == "verbatim_substring" for item in claims)):
        raise ValueError("인용 출처 형식 또는 개수 불일치")
    coverage = body.get("coverage", [])
    if require_both and (len(coverage) != 2 or any(row.get("status") != "indexed" for row in coverage)):
        raise ValueError("두 기업의 검증된 사업보고서 원문 색인이 필요합니다.")
    if require_both and not claims:
        raise ValueError("두 기업을 대상으로 했지만 인용 가능한 공시 근거가 없습니다.")
    if not body.get("financial", {}).get("answer"):
        raise ValueError("정량 분석 결과가 없습니다.")
    print(f"검증 완료: 기업 {len(coverage)}개 / 인용 {audit['checked_claims']}개 / "
          f"공시 색인 정상 {sum(row.get('status') == 'indexed' for row in coverage)}개")


def main() -> int:
    parser = argparse.ArgumentParser(description="DART Agent 전체 테스트 + 종합 분석 검증")
    parser.add_argument("--question", default=DEFAULT_QUESTION, help="분석할 회사와 기준을 포함한 질문")
    parser.add_argument("--skip-tests", action="store_true", help="이미 테스트했을 때만 선택")
    parser.add_argument("--narrative", choices=("extractive", "local"), default="extractive")
    parser.add_argument("--allow-missing-index", action="store_true", help="색인 누락도 정상적인 제한으로 보고 검증")
    parser.add_argument("--output", type=Path, default=Path("data/reports/integrated_analysis/verified_comparison.md"))
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if not args.skip_tests:
        print("[1/2] 전체 단위 테스트", flush=True)
        if _run([sys.executable, "-m", "pytest", "-q", "tests/unit"], root=root, timeout=240) != 0:
            print("단위 테스트 실패: 분석 실행을 중단합니다.", file=sys.stderr)
            return 1
    md_path = (root / args.output) if not args.output.is_absolute() else args.output
    json_path = md_path.with_suffix(".json")
    print("[2/2] 실제 PostgreSQL + 공시 원문 종합분석", flush=True)
    result = _run([sys.executable, "scripts/agent/run_integrated_analysis.py", args.question,
                   "--mode", "rules", "--narrative", args.narrative,
                   "--output", str(md_path), "--json-output", str(json_path)], root=root, timeout=300)
    if result != 0:
        print("종합 분석 실행 실패: 위 오류를 확인하세요.", file=sys.stderr)
        return 1
    try:
        _check_report(json_path, require_both=not args.allow_missing_index)
    except (ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        print(f"검증 실패: {exc}", file=sys.stderr)
        return 1
    print("보고서:", md_path)
    print("근거·감사 JSON:", json_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
