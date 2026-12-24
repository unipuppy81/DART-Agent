import pytest
import requests

from dart_agent.agent.llm_financial import LLMServiceError
from dart_agent.disclosures.vector_search import (
    Embedder, combined_retriever, fuse_rankings, rank_by_vector, search_combined_chunks,
)


class _Response:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


def _transport(calls):
    def post(url, *, json, timeout):
        calls.append(json["input"])
        return _Response({"embeddings": [[float("사과" in t), float("은행" in t), 0.1]
                                         for t in json["input"]]})
    return post


def _chunks():
    return [{"section_path": "사업", "text": "사과 재배"}, {"section_path": "금융", "text": "은행 차입"}]


def test_ranks_closest_chunk_first_and_reuses_cache(tmp_path):
    calls = []
    embedder = Embedder("bge-m3", tmp_path / "v.sqlite", transport_post=_transport(calls))
    documents = embedder.documents(_chunks())
    assert rank_by_vector(embedder.query("은행"), documents, ["a", "b"], top_k=1) == ["b"]
    embedder.documents(_chunks())
    assert len(calls) == 2
    embedder.close()


def test_uses_model_specific_prompt(tmp_path):
    calls = []
    embedder = Embedder("embeddinggemma", tmp_path / "v.sqlite", transport_post=_transport(calls))
    embedder.query("은행")
    embedder.documents(_chunks()[:1])
    assert calls[0] == ["task: search result | query: 은행"]
    assert calls[1] == ["title: 사업 | text: 사과 재배"]
    embedder.close()


def test_rejects_remote_server(tmp_path):
    with pytest.raises(LLMServiceError):
        Embedder("bge-m3", tmp_path / "v.sqlite", base_url="http://example.com:11434",
                 transport_post=_transport([]))


def test_fusion_prefers_item_ranked_in_both():
    assert fuse_rankings([["a", "b"], ["b", "c"]], top_k=2) == ["b", "a"]


def test_fusion_weight_favors_stronger_ranking():
    rankings = [["a"], ["b"]]
    assert fuse_rankings(rankings, top_k=2, weights=[0.5, 1.0]) == ["b", "a"]
    assert fuse_rankings(rankings, top_k=2, weights=[0.0, 1.0]) == ["b"]


def _rows():
    return [{"chunk_id": cid, "section_path": "사업", "file_name": "main.xml", "paragraph_no": n,
             "rcept_no": "1", "source_url": "u", "source_sha256": "s", "text": text}
            for n, (cid, text) in enumerate([("a", "사과 재배 현황"), ("b", "은행 차입 현황")], 1)]


def test_combined_search_finds_chunk_without_shared_words(tmp_path):
    embedder = Embedder("bge-m3", tmp_path / "v.sqlite", transport_post=_transport([]))
    found = search_combined_chunks(_rows(), "은행에서 빌린 돈", embedder=embedder, top_k=2)
    assert found[0]["chunk_id"] == "b"
    assert found[0]["excerpt"] == "은행 차입 현황"
    embedder.close()


def test_retriever_falls_back_to_lexical_search(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(requests, "post", offline)
    found, method = combined_retriever(tmp_path)(_rows(), "은행 차입", top_k=2)
    assert method == "lexical"
    assert found[0]["chunk_id"] == "b"
