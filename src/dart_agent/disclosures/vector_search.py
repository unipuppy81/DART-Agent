"""Ollama 로컬 임베딩 기반 벡터 검색과 순위 결합."""
from __future__ import annotations

import hashlib
import logging
import math
import sqlite3
from array import array
from pathlib import Path
from typing import Any, Callable, Sequence

from dart_agent.agent.llm_financial import LLMServiceError
from dart_agent.agent.local_llm_financial import _local_endpoint, _local_model
from dart_agent.disclosures.filing_rag import _snippet, _tokens, search_chunks

logger = logging.getLogger(__name__)
# 모델별 (질문, 문단) 입력 형식
PROMPTS = {"embeddinggemma": ("task: search result | query: {text}", "title: {title} | text: {text}")}
DEFAULT_PROMPT = ("{text}", "{title}\n{text}")
BATCH_SIZE = 32
# 모델 서버가 멈춰도 질문 하나에 오래 기다리지 않음
QUERY_TIMEOUT = 30
BATCH_TIMEOUT = 300
RRF_K = 60

# 튜닝 문항으로 고른 결합 설정
SEARCH_MODEL = "bge-m3"
LEXICAL_WEIGHT = 0.75
COMBINED_RRF_K = 10
LEXICAL_DEPTH = 8
VECTOR_DEPTH = 20
FIELDS = ("chunk_id", "section_path", "file_name", "paragraph_no", "rcept_no",
          "source_url", "source_sha256")


def _normalize(vector: Sequence[float]) -> array:
    norm = math.sqrt(sum(v * v for v in vector))
    if not norm:
        raise LLMServiceError("임베딩 벡터의 크기가 0입니다.")
    return array("f", (v / norm for v in vector))


class Embedder:
    """임베딩 생성과 SQLite 캐시."""

    def __init__(self, model: str, cache_path: Path, *, base_url: str | None = None,
                 transport_post: Callable[..., Any] | None = None) -> None:
        if transport_post is None:
            import requests
            transport_post = requests.post
        self.model = _local_model(model)
        self.endpoint = _local_endpoint(base_url)
        self._post = transport_post
        self._query_prompt, self._doc_prompt = PROMPTS.get(self.model.split(":")[0], DEFAULT_PROMPT)
        cache_path = Path(cache_path)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(cache_path)
        self._db.execute("CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, vector BLOB)")

    def close(self) -> None:
        self._db.close()

    def _request(self, texts: list[str]) -> list[array]:
        try:
            response = self._post(f"{self.endpoint}/api/embed",
                                  json={"model": self.model, "input": texts},
                                  timeout=(3, QUERY_TIMEOUT if len(texts) == 1 else BATCH_TIMEOUT))
            response.raise_for_status()
            vectors = response.json()["embeddings"]
        except Exception as exc:
            raise LLMServiceError(f"임베딩 요청에 실패했습니다: {self.model}") from exc
        if len(vectors) != len(texts):
            raise LLMServiceError("임베딩 응답의 개수가 입력과 다릅니다.")
        return [_normalize(v) for v in vectors]

    def _embed(self, inputs: list[str]) -> list[array]:
        keys = [hashlib.sha256(text.encode("utf-8")).hexdigest() for text in inputs]
        found: dict[str, array] = {}
        for key in set(keys):
            row = self._db.execute("SELECT vector FROM vectors WHERE key = ?", (key,)).fetchone()
            if row:
                found[key] = array("f", row[0])
        missing = list({k: t for k, t in zip(keys, inputs) if k not in found}.items())
        for start in range(0, len(missing), BATCH_SIZE):
            batch = missing[start:start + BATCH_SIZE]
            for (key, _), vector in zip(batch, self._request([t for _, t in batch])):
                found[key] = vector
                self._db.execute("INSERT OR REPLACE INTO vectors VALUES (?, ?)", (key, vector.tobytes()))
            self._db.commit()
        return [found[key] for key in keys]

    def query(self, text: str) -> array:
        return self._embed([self._query_prompt.format(text=text)])[0]

    def documents(self, chunks: list[dict[str, Any]]) -> list[array]:
        return self._embed([self._doc_prompt.format(title=c["section_path"], text=c["text"])
                            for c in chunks])


def rank_by_vector(query: array, documents: list[array], chunk_ids: list[str],
                   *, top_k: int) -> list[str]:
    """정규화 벡터의 내적 순위."""
    scored = sorted(((sum(map(float.__mul__, query, doc)), cid)
                     for doc, cid in zip(documents, chunk_ids)),
                    key=lambda item: (-item[0], item[1]))
    return [cid for _, cid in scored[:top_k]]


def fuse_rankings(rankings: list[list[str]], *, top_k: int, k: int = RRF_K,
                  weights: list[float] | None = None) -> list[str]:
    """가중 순위 역수 합(RRF) 결합."""
    scores: dict[str, float] = {}
    for ranking, weight in zip(rankings, weights or [1.0] * len(rankings), strict=True):
        if not weight:
            continue
        for rank, cid in enumerate(ranking, 1):
            scores[cid] = scores.get(cid, 0.0) + weight / (k + rank)
    return sorted(scores, key=lambda cid: (-scores[cid], cid))[:top_k]


def search_combined_chunks(chunks: list[dict[str, Any]], question: str, *, embedder: Embedder,
                           top_k: int = 5) -> list[dict[str, Any]]:
    """단어 검색과 벡터 검색의 가중 결합."""
    lexical = [item["chunk_id"] for item in search_chunks(chunks, question, top_k=LEXICAL_DEPTH)]
    if not chunks:
        return []
    by_id = {chunk["chunk_id"]: chunk for chunk in chunks}
    vector = rank_by_vector(embedder.query(question), embedder.documents(chunks),
                            [chunk["chunk_id"] for chunk in chunks], top_k=VECTOR_DEPTH)
    found = fuse_rankings([lexical, vector], top_k=top_k, k=COMBINED_RRF_K,
                          weights=[LEXICAL_WEIGHT, 1.0])
    terms = _tokens(question)
    results = []
    for chunk_id in found:
        row = by_id[chunk_id]
        text = row["text"]
        # 겹치는 낱말이 없으면 답 위치를 알 수 없어 문단 전체를 표시
        matched = any(term in text.lower() for term in terms)
        results.append({**{key: row[key] for key in FIELDS},
                        "excerpt": _snippet(text, terms) if matched else text})
    return results


def combined_retriever(data_dir: Path) -> Callable[..., tuple[list[dict[str, Any]], str]]:
    """결합 검색기. 임베딩을 쓸 수 없으면 단어 검색으로 대체."""
    cache_path = Path(data_dir) / "curated" / "embeddings" / f"{SEARCH_MODEL}.sqlite"

    def retrieve(chunks: list[dict[str, Any]], question: str, *,
                 top_k: int = 5) -> tuple[list[dict[str, Any]], str]:
        try:
            embedder = Embedder(SEARCH_MODEL, cache_path)
            try:
                return search_combined_chunks(chunks, question, embedder=embedder,
                                              top_k=top_k), "combined"
            finally:
                embedder.close()
        except (LLMServiceError, sqlite3.Error, OSError) as exc:
            logger.warning("벡터 검색 대체: %s", exc)
            return search_chunks(chunks, question, top_k=top_k), "lexical"

    return retrieve
