"""검증된 재무제표 + 동일 공시 원문 근거 종합 분석 CLI."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from dart_agent.agent.financial_query import QueryError
from dart_agent.agent.integrated_analysis import run_integrated_analysis
from dart_agent.agent.postgres_financial import PostgresFinancialRepository
from dart_agent.disclosures.filing_rag import FilingRagError


def main() -> int:
    parser = argparse.ArgumentParser(description="DART 정량·공시 근거 결합 분석 (DB 읽기 전용)")
    parser.add_argument("question", nargs="+", help="예: 삼성전자와 SK하이닉스 2025년 수익성 사업구조 위험요인 비교")
    parser.add_argument("--mode", choices=("rules", "local"), default="rules",
                        help="rules: 빠른 근거 추출(기본), local: Qwen3가 근거 ID만 선택")
    parser.add_argument("--narrative", choices=("extractive", "local"), default="extractive",
                        help="extractive: 원문 직접 인용(기본); local: Qwen3 인용 구절 선택 후 정확한 부분문자열 검증")
    parser.add_argument("--search-method", choices=("hybrid", "lexical"), default="hybrid",
                        help="공시 검색 기본 hybrid, 이전 방식은 lexical")
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--as-of", default="20261221")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--output", type=Path, default=None, help="UTF-8 Markdown 보고서 저장")
    parser.add_argument("--json-output", type=Path, default=None, help="근거 ID·해시 포함 JSON 저장")
    args = parser.parse_args()
    load_dotenv(Path.cwd() / ".env")
    url = os.getenv("DART_DATABASE_URL", "").strip()
    if not url:
        print("DART_DATABASE_URL 환경변수가 없습니다.", file=sys.stderr)
        return 1
    try:
        import psycopg

        class PassRepository(PostgresFinancialRepository):
            def financials(self, request):
                return [r for r in super().financials(request) if r.get("quality_status") == "pass"]

        with psycopg.connect(url, connect_timeout=8) as connection:
            connection.read_only = True
            result = run_integrated_analysis(
                PassRepository(connection), " ".join(args.question),
                data_dir=args.data_dir, as_of=args.as_of, default_year=args.year,
                use_llm=args.mode == "local", narrative_mode=args.narrative,
                search_method=args.search_method,
            )
        print(result["answer"])
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(result["answer"], encoding="utf-8")
            print("보고서:", args.output)
        if args.json_output:
            args.json_output.parent.mkdir(parents=True, exist_ok=True)
            args.json_output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("근거 JSON:", args.json_output)
        return 0
    except (QueryError, FilingRagError, psycopg.Error, ValueError, OSError) as exc:
        # DB 내부와 접속정보가 화면에 노출되지 않도록 DB 오류는 일반화한다.
        if isinstance(exc, psycopg.Error):
            print("분석 실패: PostgreSQL 연결 또는 조회 실패", file=sys.stderr)
        else:
            print("분석 실패:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
