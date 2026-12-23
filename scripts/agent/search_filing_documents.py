"""로컬 사업보고서 검색: 기본 hybrid, --method lexical로 즉시 복귀."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from dart_agent.disclosures.filing_rag import FilingRagError, search_index
from dart_agent.disclosures.hybrid_search import search_hybrid_index


def infer_topic(question: str) -> str:
    """위험 키워드가 있는 질의만 risk로 분기하며 그 외에는 business."""
    if re.search(r"위험|리스크|환율|외환|이자율|금리|유동성|신용위험|헤지|헷지", question, re.I):
        return "risk"
    return "business"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenDART 공시 원문 검색 (기본 hybrid)")
    parser.add_argument("question", help='예: "삼성전자 2025년 주요 제품은?"')
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--method", choices=("lexical", "hybrid"), default="hybrid")
    parser.add_argument("--topic", choices=("business", "risk"), help="미지정 시 질문으로 자동 판별")
    args = parser.parse_args(argv)
    try:
        if args.method == "hybrid":
            result = search_hybrid_index(
                Path(args.data_dir), args.question, year=args.year, top_k=args.top_k,
                topic=args.topic or infer_topic(args.question),
            )
        else:
            result = search_index(Path(args.data_dir), args.question, year=args.year, top_k=args.top_k)
        print(result["answer"])
        return 0
    except FilingRagError as exc:
        print(f"공시 검색 실패: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
