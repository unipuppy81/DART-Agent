"""한 번에 전체 단위 테스트 + 실제 로컬 공시 색인 품질 측정."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    commands = (
        [sys.executable, "-m", "pytest", "-q", "tests/unit"],
        [sys.executable, "scripts/evaluation/evaluate_filing_search.py", "--review-out",
         "data/evaluation/filing_search_review.csv"],
    )
    for number, command in enumerate(commands, 1):
        print(f"[{number}/2] " + ("전체 단위 테스트" if number == 1 else "공시 검색 품질 평가"), flush=True)
        # 판정용 CSV는 이미 만들어져 있을 수 있다. 자동 실행은 보존한다.
        if number == 2 and (root / "data/evaluation/filing_search_review.csv").exists():
            command = command[:2]
        if subprocess.run(command, cwd=root, check=False).returncode != 0:
            print("실패 단계:", number, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
