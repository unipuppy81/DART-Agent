import pytest

from dart_agent.agent.llm_financial import LLMServiceError
from dart_agent.disclosures.rerank import rerank_chunks

CHUNKS = [{"section_path": "금융", "text": "은행 차입"}, {"section_path": "사업", "text": "사과 재배"}]


class _Response:
    def __init__(self, results):
        self._results = results

    def raise_for_status(self):
        pass

    def json(self):
        return {"results": self._results}


def _transport(results):
    return lambda url, *, json, timeout: _Response(results)


def test_orders_chunks_by_score():
    post = _transport([{"index": 1, "relevance_score": 0.7}, {"index": 0, "relevance_score": -3.0}])
    assert rerank_chunks("사과", CHUNKS, transport_post=post) == [CHUNKS[1], CHUNKS[0]]


def test_rejects_partial_response():
    with pytest.raises(LLMServiceError):
        rerank_chunks("사과", CHUNKS, transport_post=_transport([{"index": 0, "relevance_score": 1.0}]))


def test_rejects_remote_server():
    with pytest.raises(LLMServiceError):
        rerank_chunks("사과", CHUNKS, base_url="http://example.com:8081", transport_post=_transport([]))
