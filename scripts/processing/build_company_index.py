"""주제별 기업 찾기용 사업 설명 색인 생성. 다시 실행하면 새 문단만 추가."""
from __future__ import annotations

import argparse
from pathlib import Path

from dart_agent.disclosures.company_index import build_index


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="기업 찾기 색인 생성")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--year", type=int, default=2025)
    args = parser.parse_args(argv)
    total = build_index(args.data_dir, year=args.year,
                        progress=lambda done, size: print(f"{done}/{size}", flush=True))
    print(f"색인 문단: {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
