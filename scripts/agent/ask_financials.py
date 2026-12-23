"""한국어 재무 질문을 승인된 PostgreSQL 조회로 실행."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from dart_agent.agent.financial_query import QueryError, answer_question
from dart_agent.agent.llm_financial import LLMServiceError, answer_with_llm
from dart_agent.agent.local_llm_financial import answer_with_local_llm
from dart_agent.agent.postgres_financial import PostgresFinancialRepository


def main() -> int:
    """원본 데이터와 데이터베이스를 수정하지 않는다."""

    parser = argparse.ArgumentParser(description="재무 질의: 한국어 재무질의 MVP")
    parser.add_argument("question", nargs="+", help="예: 삼성전자 2025년 연결 매출액과 영업이익")
    parser.add_argument("--as-of", default="20261221", help="대상 상장기업 기준일")
    parser.add_argument("--year", type=int, default=2025, help="사업연도 기본값")
    parser.add_argument("--mode", choices=["local", "llm", "rules", "openai"], default="local",
                        help="질문 해석: 기본 local/llm(Ollama), rules(규칙), openai(선택)")
    parser.add_argument("--model", default=None, help="LLM 모델 (local: DART_OLLAMA_MODEL, openai: DART_LLM_MODEL)")
    args = parser.parse_args()
    load_dotenv(dotenv_path=Path.cwd() / ".env")
    url = os.getenv("DART_DATABASE_URL", "").strip()
    if not url:
        print("DART_DATABASE_URL 환경변수가 필요합니다.", file=sys.stderr)
        return 1

    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=8) as connection:
            connection.read_only = True
            repository = PostgresFinancialRepository(connection)
            if args.mode in ("local", "llm"):
                result = answer_with_local_llm(repository, " ".join(args.question),
                                               as_of=args.as_of, default_year=args.year, model=args.model)
            elif args.mode == "openai":
                result = answer_with_llm(repository, " ".join(args.question),
                                         as_of=args.as_of, default_year=args.year, model=args.model)
            else:
                result = answer_question(repository, " ".join(args.question),
                                         as_of=args.as_of, default_year=args.year)
            print(result["answer"])
    except (QueryError, LLMServiceError, psycopg.Error, ValueError) as exc:
        print(f"질의 실패: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
