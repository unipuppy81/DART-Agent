"""대량 수집 안전성 및 하이브리드 기본값 회귀."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dart_agent.agent.financial_query import QueryError
from dart_agent.agent.integrated_analysis import _find_evidence, run_integrated_analysis


def load(name: str, relative: str):
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(name, root / relative)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def row(num: int):
    return {"corp_code": f"{num:08d}", "corp_name": f"기업{num}",
            "stock_code": f"{num:06d}", "rcept_no": f"20260301{num:06d}"}


def test_plan_respects_limit_and_sorted(tmp_path):
    mod = load("large_plan", "scripts/ingestion/collect_filing_archive_all.py")
    result = mod.plan_collection([row(3), row(1), row(2)], [], tmp_path, year=2025, max_companies=2)
    assert [x["stock_code"] for x in result["pending"]] == ["000001", "000002"]
    assert result["remaining_estimate"] == 1


def test_plan_ambiguous_receipt_rejected(tmp_path):
    mod = load("bad_plan", "scripts/ingestion/collect_filing_archive_all.py")
    a, b = row(1), row(1)
    b["rcept_no"] = "20260302000001"
    result = mod.plan_collection([a,b], [], tmp_path, year=2025, max_companies=10)
    assert result["ambiguous"] == 1 and not result["pending"]


def test_plan_existing_hash_mismatch_not_skipped(tmp_path):
    mod = load("bad_index", "scripts/ingestion/collect_filing_archive_all.py")
    entry = row(1)
    manifest = {**entry, "year": 2025, "status": "indexed", "source_sha256": "a"*64, "index_sha256": "b"*64}
    result = mod.plan_collection([entry], [manifest], tmp_path, year=2025, max_companies=1)
    assert result["skipped"] == 0 and len(result["pending"]) == 1


def test_ledger_append_only(tmp_path):
    mod = load("write_ledger", "scripts/ingestion/collect_filing_archive_all.py")
    path = tmp_path / "state" / "events.jsonl"
    mod.append_event(path, {"status": "success", "stock_code": "000001"})
    mod.append_event(path, {"status": "failed", "stock_code": "000002"})
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [x["status"] for x in events] == ["success", "failed"]
    assert all("time_utc" in x for x in events)


def test_default_preview_never_connects_opendart(monkeypatch, tmp_path):
    mod = load("preview", "scripts/ingestion/collect_filing_archive_all.py")
    import sys
    class DB:
        def __enter__(self): return self
        def __exit__(self, *args): pass
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=lambda *a, **kw: DB(), Error=type("DbError",(Exception,),{})))
    monkeypatch.setattr(mod, "fetch_pass_filings", lambda *a, **kw: [row(1)])
    monkeypatch.setenv("DART_DATABASE_URL", "unused")
    monkeypatch.setattr(mod, "DartClient", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("called")))
    assert mod.run(["--data-dir", str(tmp_path)]) == 0
    assert not (tmp_path / "operations").exists()


def test_retry_then_success(monkeypatch, tmp_path):
    mod = load("retries", "scripts/ingestion/collect_filing_archive_all.py")
    from dart_agent.clients.opendart import DartAPIError
    state = {"calls": 0}
    class Client:
        def __enter__(self): return self
        def __exit__(self, *args): pass
    def download(*args):
        state["calls"] += 1
        if state["calls"] == 1:
            raise DartAPIError("temporary")
        return b"archive"
    monkeypatch.setattr(mod, "get_document_archive", download)
    monkeypatch.setattr(mod, "save_index", lambda *args, **kw: {"chunk_count": 42})
    result = mod.collect_pending([row(1)], data_dir=tmp_path, year=2025, api_key="key", delay=.5,
                                 max_retries=1, ledger=tmp_path/"events.jsonl", client_factory=lambda k: Client(), sleep=lambda x: None)
    assert result["success"] == 1 and state["calls"] == 2
    events = [json.loads(x)["status"] for x in (tmp_path/"events.jsonl").read_text().splitlines()]
    assert events == ["retry", "success"]


def test_rate_limit_stops_other_requests(monkeypatch, tmp_path):
    mod = load("limit", "scripts/ingestion/collect_filing_archive_all.py")
    from dart_agent.clients.opendart import DartLimitError
    state = {"calls": 0}
    class Client:
        def __enter__(self): return self
        def __exit__(self, *args): pass
    def download(*args):
        state["calls"] += 1
        raise DartLimitError("limited")
    monkeypatch.setattr(mod, "get_document_archive", download)
    result = mod.collect_pending([row(1),row(2)], data_dir=tmp_path, year=2025, api_key="key", delay=.5,
                                 max_retries=2, ledger=tmp_path/"events.jsonl", client_factory=lambda k: Client(), sleep=lambda x: None)
    assert state["calls"] == 1 and result["rate_limited"] == 1 and result["stopped"] == 1


def test_default_topic_and_lexical_override():
    mod = load("search_cli", "scripts/agent/search_filing_documents.py")
    assert mod.infer_topic("삼성전자 위험관리") == "risk"
    assert mod.infer_topic("유한양행 주요 제품") == "business"


def test_integration_unknown_method_rejected_before_io():
    with pytest.raises(QueryError, match="검색 방식"):
        run_integrated_analysis(None, "삼성전자 2025년 사업구조", search_method="incorrect")


def test_direct_evidence_legacy_fallback():
    assert _find_evidence([], "business", question="사업구조", search_method="hybrid") == []
    assert _find_evidence([], "business", search_method="lexical") == []
