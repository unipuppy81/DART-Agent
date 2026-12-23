"""로컬 Ollama 선택형 재무분석 Agent CLI (읽기 전용)."""
from __future__ import annotations
import argparse
import os
import sys
from pathlib import Path
from dotenv import load_dotenv
from dart_agent.agent.analysis_orchestrator import run_analysis_agent
from dart_agent.agent.financial_query import QueryError
from dart_agent.agent.postgres_financial import PostgresFinancialRepository


def main() -> int:
    parser = argparse.ArgumentParser(description="PASS 재무분석 Agent")
    parser.add_argument("question", nargs="+", help="예: 삼성전자와 SK하이닉스 2025년 수익성과 재무건전성 비교")
    parser.add_argument("--mode", choices=("local", "rules"), default="local")
    parser.add_argument("--as-of", default="20261221")
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--output", type=Path, default=None, help="분석 보고서를 UTF-8 Markdown 파일로 저장")
    args = parser.parse_args()
    load_dotenv(Path.cwd() / ".env")
    url = os.getenv("DART_DATABASE_URL", "").strip()
    if not url:
        print("DART_DATABASE_URL 환경변수를 설정하세요.", file=sys.stderr)
        return 1
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=8) as conn:
            conn.read_only = True
            # CLI도 웹과 동일하게 PASS 이외의 행을 필터링한다.
            class PassRepository(PostgresFinancialRepository):
                def financials(self, request):
                    return [r for r in super().financials(request) if r.get("quality_status") == "pass"]
            result = run_analysis_agent(PassRepository(conn), " ".join(args.question),
                                        as_of=args.as_of, default_year=args.year, use_llm=args.mode == "local")
        print(result["answer"])
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text("# DART 재무분석 보고서\n\n" + result["answer"] + "\n", encoding="utf-8")
            print(f"보고서: {args.output}")
        return 0
    except (QueryError, psycopg.Error, ValueError) as exc:
        print(f"분석 실패: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
