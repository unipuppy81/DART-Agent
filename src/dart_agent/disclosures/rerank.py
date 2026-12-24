"""로컬 llama.cpp 서버를 이용한 검색 후보 재정렬."""
from __future__ import annotations

import os
from typing import Any, Callable

from dart_agent.agent.llm_financial import LLMServiceError
from dart_agent.agent.local_llm_financial import _local_endpoint

RERANK_URL_DEFAULT = "http://127.0.0.1:8081"


def rerank_chunks(question: str, chunks: list[dict[str, Any]], *, base_url: str | None = None,
                  transport_post: Callable[..., Any] | None = None) -> list[dict[str, Any]]:
    """질문과의 관련 점수 순으로 후보를 다시 정렬."""
    if not chunks:
        return []
    if transport_post is None:
        import requests
        transport_post = requests.post
    endpoint = _local_endpoint(base_url or os.getenv("DART_RERANK_URL") or RERANK_URL_DEFAULT)
    documents = [f"{c['section_path']}\n{c['text']}" for c in chunks]
    try:
        response = transport_post(f"{endpoint}/v1/rerank",
                                  json={"query": question, "documents": documents}, timeout=(3, 120))
        response.raise_for_status()
        scores = {row["index"]: float(row["relevance_score"]) for row in response.json()["results"]}
    except Exception as exc:
        raise LLMServiceError("재정렬 요청에 실패했습니다.") from exc
    if set(scores) != set(range(len(chunks))):
        raise LLMServiceError("재정렬 응답이 후보 목록과 다릅니다.")
    return [chunks[i] for i in sorted(scores, key=lambda i: (-scores[i], i))]
