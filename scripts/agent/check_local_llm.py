"""Ollama 서버 및 로컬 모델 설치 상태 확인."""

from __future__ import annotations

import argparse
import sys

from dart_agent.agent.llm_financial import LLMServiceError
from dart_agent.agent.local_llm_financial import check_local_model


def main() -> int:
    """질문이나 DB 연결 없이 로컬 모델 상태 점검."""

    parser = argparse.ArgumentParser(description="Ollama 로컬 모델 연결 점검")
    parser.add_argument("--model", default=None, help="DART_OLLAMA_MODEL보다 우선")
    args = parser.parse_args()
    try:
        endpoint, name = check_local_model(model=args.model)
    except LLMServiceError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    print(f"[PASS] Ollama 연결: {endpoint}")
    print(f"[PASS] 로컬 모델 설치: {name}")
    print("참고: 실제 문장 생성 및 PostgreSQL 조회는 별도 검증이 필요합니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
