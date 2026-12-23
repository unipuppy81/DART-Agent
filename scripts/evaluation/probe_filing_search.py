"""기존 색인 10개 기업의 레이블 없는 검색 탐색 실행."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dart_agent.disclosures.search_probes import ProbeError, load_probes, run_probes, export_probe_review, probe_markdown


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="신규 기업 원문 검색 결과 탐색 및 검토 CSV")
    p.add_argument("--probes", type=Path, default=Path("benchmarks/filing_search_probes.json"))
    p.add_argument("--data-dir", type=Path, default=Path("data"))
    p.add_argument("--output-dir", type=Path, default=Path("data/reports/filing_search_quality"))
    p.add_argument("--review-out", type=Path, default=None)
    args = p.parse_args(argv)
    try:
        output = run_probes(args.data_dir, load_probes(args.probes))
        args.output_dir.mkdir(parents=True, exist_ok=True)
        if args.review_out:
            export_probe_review(output, args.review_out)
        j = args.output_dir / "probes.json"
        m = args.output_dir / "probes.md"
        j.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        m.write_text(probe_markdown(output), encoding="utf-8")
    except (ProbeError, OSError, FileExistsError) as exc:
        print(f"공시 탐색 평가 실패: {exc}", file=sys.stderr)
        return 1
    print(f"신규 기업 탐색: {output['indexed_companies']}/{output['requested_companies']}개 색인, 질문·검색기 {output['queries']}건 (관련성 점수 아님)")
    print("상세:", m)
    if args.review_out:
        print("검토 CSV:", args.review_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
