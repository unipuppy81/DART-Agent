"""공시 색인의 제한적 확대: 실제 DB·외부 API 접근 없이 검증."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

from dart_agent.disclosures.filing_rag import save_index


def load_batch():
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location('batch_test', root / 'scripts' / 'ingestion' / 'batch_collect_filing_documents.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def row(corp, stock, receipt, name='회사'):
    return {'corp_code':corp, 'corp_name':name, 'stock_code':stock, 'rcept_no':receipt}


def test_batch_only_accepts_unambiguous_pass_receipts():
    mod = load_batch()
    rows = [row('00000001','000001','20260301000001'),
            row('00000001','000001','20260301000001'),
            row('00000002','000002','20260301000002'),
            row('00000002','000002','20260301000003'),
            row('00000003','000003','not_a_receipt')]
    selected, ambiguous = mod.select_filings(rows)
    assert [x['stock_code'] for x in selected] == ['000001']
    assert ambiguous == 2


def test_batch_sorted_and_resume_by_stock_code():
    mod = load_batch()
    rows = [row('00000002','000002','20260301000002'), row('00000001','000001','20260301000001'),
            row('00000003','000003','20260301000003')]
    selected, ambiguous = mod.select_filings(rows, start_after='000001')
    assert ambiguous == 0
    assert [x['stock_code'] for x in selected] == ['000002', '000003']


def test_manifest_hash_and_identity_must_match(tmp_path):
    mod = load_batch()
    receipt = '20260301000001'
    sha = hashlib.sha256(b'test').hexdigest()
    ix = hashlib.sha256(b'[]\n').hexdigest()
    entry = row('00000001','000001',receipt)
    manifest = {**entry, 'year':2025,'status':'indexed','source_sha256':sha,'index_sha256':ix}
    assert mod._valid_index(tmp_path, manifest, entry, 2025) is False
    raw = tmp_path/'raw'/'disclosure_documents'/receipt/(sha+'.zip')
    index = tmp_path/'curated'/'disclosure_chunks'/receipt/(sha+'.jsonl')
    raw.parent.mkdir(parents=True)
    index.parent.mkdir(parents=True)
    raw.write_bytes(b'test')
    index.write_bytes(b'[]\n')
    assert mod._valid_index(tmp_path, manifest, entry, 2025)
    assert not mod._valid_index(tmp_path, manifest, row('00000002','000001',receipt), 2025)
    raw.write_bytes(b'changed')
    assert not mod._valid_index(tmp_path, manifest, entry, 2025)


def test_default_preview_does_not_require_network(monkeypatch, tmp_path):
    mod = load_batch()
    # 기본 동작은 DB 결과를 보되 API 호출 자체는 하지 않는다.
    class Ctx:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        @property
        def read_only(self): return True
        @read_only.setter
        def read_only(self, value): assert value is True
    import sys
    from types import SimpleNamespace
    monkeypatch.setitem(sys.modules, 'psycopg', SimpleNamespace(
        connect=lambda *a, **kw: Ctx(), Error=type('FakePsycopgError', (Exception,), {})))
    monkeypatch.setattr(mod, 'fetch_pass_filings', lambda *a, **kw: [row('00000001','000001','20260301000001')])
    monkeypatch.setenv('DART_DATABASE_URL', 'postgresql://unused')
    monkeypatch.delenv('OPENDART_API_KEY', raising=False)
    monkeypatch.delenv('DART_API_KEY', raising=False)
    monkeypatch.setattr(mod, 'DartClient', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('API called')))
    assert mod.run(['--data-dir', str(tmp_path), '--limit', '1']) == 0


def test_batch_rejects_invalid_limit(monkeypatch):
    mod = load_batch()
    import pytest
    with pytest.raises(SystemExit):
        mod.run(['--limit','51'])
    with pytest.raises(SystemExit):
        mod.run(['--delay','0'])
