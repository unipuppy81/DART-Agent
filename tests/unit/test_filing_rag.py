"""OpenDART 사업보고서 원문 수집·문단 검색 (네트워크·실제 DB 없음)."""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from dart_agent.clients.opendart import DartLimitError, DartAPIError
from dart_agent.disclosures.filing_rag import (
    FilingRagError, _zip_members, get_document_archive, load_manifests,
    parse_archive, resolve_company, save_index, search_index, search_chunks,
)

RECEIPT = "20260310002820"
CORP = "00126380"
SAMPLE = '''<?xml version="1.0" encoding="UTF-8"?>
<DOCUMENT><BODY><SECTION-1><TITLE>I. 사업의 내용</TITLE>
<P>당사는 반도체와 전자제품 사업을 영위하고 있으며 주요 제품으로 메모리 반도체를 생산합니다.</P>
<P>글로벌 시장에서 공급망 변화에 대응하고 품질 관리를 지속하고 있습니다.</P>
<TABLE><TR><TD>조작 가능성이 있는 표 데이터 숫자 99999999999</TD></TR></TABLE>
<SECTION-2><TITLE>II. 위험 요인</TITLE>
<P>환율 변동과 원재료 가격 변화는 당사의 사업 운영에 영향을 미칠 수 있습니다.</P>
<P>주요 사업 위험으로 공급 차질과 수요 감소 가능성을 고려하고 있습니다.</P>
</SECTION-2></SECTION-1></BODY></DOCUMENT>'''


def sample_zip(content=SAMPLE.encode("utf-8"), *, name="main.xml") -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as out:
        out.writestr(name, content)
    return stream.getvalue()


def parse(zip_data=None):
    return parse_archive(zip_data if zip_data is not None else sample_zip(),
                         rcept_no=RECEIPT, corp_code=CORP,
                         corp_name="삼성전자", stock_code="005930", year=2025)


def test_parse_provenance_and_table_exclusion():
    chunks, meta = parse()
    assert len(chunks) >= 4
    assert meta["chunk_count"] == len(chunks)
    assert "사업의 내용" in chunks[0]["section_path"]
    assert any("위험 요인" in p["section_path"] for p in chunks)
    assert all("99999999999" not in p["text"] for p in chunks)
    assert all(p["source_url"].endswith(RECEIPT) for p in chunks)
    assert all(p["source_sha256"] == meta["source_sha256"] for p in chunks)


def test_source_integrity_and_repeat_index(tmp_path):
    raw = sample_zip()
    first = save_index(tmp_path, raw, rcept_no=RECEIPT,
                       corp_code=CORP, corp_name="삼성전자", stock_code="005930", year=2025)
    other = save_index(tmp_path, raw, rcept_no=RECEIPT,
                       corp_code=CORP, corp_name="삼성전자", stock_code="005930", year=2025)
    assert first["source_sha256"] == other["source_sha256"]
    assert len(load_manifests(tmp_path)) == 1
    assert len(list((tmp_path / "raw").rglob("*.zip"))) == 1
    assert len(list((tmp_path / "curated").rglob("*.jsonl"))) == 1
    result = search_index(tmp_path, "삼성전자 2025년 사업 위험과 원재료 가격", top_k=2)
    assert result["matches"] and result["source_count"] == 1
    assert "20260310002820" in result["answer"]
    assert not result["generated_summary"]


def test_search_refuses_unindexed_or_ambiguous(tmp_path):
    with pytest.raises(FilingRagError, match="색인된 공시"):
        search_index(tmp_path, "삼성전자 2025년 주요 사업은?")
    raw = sample_zip()
    save_index(tmp_path, raw, rcept_no=RECEIPT,
               corp_code=CORP, corp_name="삼성전자", stock_code="005930", year=2025)
    assert resolve_company("005930 2025년 사업 내용", load_manifests(tmp_path))
    with pytest.raises(FilingRagError, match="색인된 공시"):
        search_index(tmp_path, "SK하이닉스 2025년 사업 위험은?")
    with pytest.raises(FilingRagError, match="색인된 공시"):
        search_index(tmp_path, "삼성전자 2024년 사업 위험은?", year=2024)
    with pytest.raises(FilingRagError, match="사업연도"):
        search_index(tmp_path, "삼성전자 2024년 사업 위험은?", year=2025)


def test_tampered_index_rejected(tmp_path):
    manifest = save_index(tmp_path, sample_zip(), rcept_no=RECEIPT,
                          corp_code=CORP, corp_name="삼성전자", stock_code="005930", year=2025)
    index = tmp_path / "curated" / "disclosure_chunks" / RECEIPT / (manifest["source_sha256"] + ".jsonl")
    index.write_text('{"faked":true}\n', encoding="utf-8")
    with pytest.raises(FilingRagError, match="해시"):
        search_index(tmp_path, "삼성전자 2025년 사업 내용은?")


def test_error_zip_and_api_limit():
    with pytest.raises(FilingRagError, match="ZIP"):
        parse(b"notzip")
    with pytest.raises(DartLimitError):
        parse(b"<result><status>020</status><message>Limit</message></result>")
    with pytest.raises(DartAPIError, match="013"):
        parse(b"<result><status>013</status></result>")


def test_zip_traversal_rejected():
    with pytest.raises(FilingRagError, match="경로"):
        parse(sample_zip(name="../secret.xml"))
    with pytest.raises(FilingRagError, match="경로"):
        parse(sample_zip(name="C:\\secret.xml"))


def test_invalid_identity_rejected():
    with pytest.raises(FilingRagError, match="접수번호"):
        parse_archive(sample_zip(), rcept_no="../../passwd", corp_code=CORP,
                      corp_name="삼성전자", stock_code="005930", year=2025)
    with pytest.raises(FilingRagError, match="종목코드"):
        parse_archive(sample_zip(), rcept_no=RECEIPT, corp_code=CORP,
                      corp_name="삼성전자", stock_code="../../", year=2025)


def test_korean_encoding_cp949():
    source = SAMPLE.replace('encoding="UTF-8"', 'encoding="euc-kr"').encode("cp949")
    rows, _ = parse(sample_zip(source))
    assert any("반도체" in r["text"] for r in rows)


def test_score_and_strict_question_limits():
    rows, _ = parse()
    ranked = search_chunks(rows, "환율 변동과 원재료 가격의 위험", top_k=2)
    assert ranked and "위험" in ranked[0]["section_path"]
    assert ranked[0]["score"] > 0
    assert len(ranked[0]["excerpt"]) <= 272
    with pytest.raises(FilingRagError, match="질문"):
        search_chunks(rows, "가격", top_k=9)


def test_fetch_document_reuses_existing_client_transport():
    class Client:
        def _get(self, endpoint, params):
            assert endpoint == "document.xml"
            assert params == {"rcept_no": RECEIPT}
            return sample_zip()
    assert get_document_archive(Client(), RECEIPT) == sample_zip()
    with pytest.raises(FilingRagError):
        get_document_archive(Client(), "bad")


def test_load_manifest_invalid_data_ignored(tmp_path):
    folder = tmp_path / "manifests" / "disclosure_documents"
    folder.mkdir(parents=True)
    (folder / (RECEIPT + ".json")).write_text('{"rcept_no":"NOT_A_RECEIPT"}', encoding="utf-8")
    assert load_manifests(tmp_path) == []


def test_short_company_name_inside_word_is_not_a_company():
    manifests = [{"corp_name": n, "corp_code": c, "stock_code": s, "year": 2025, "rcept_no": c}
                 for n, c, s in (("원", "1", "205500"), ("농심", "2", "004370"), ("농심홀딩스", "3", "072710"))]
    assert [m["corp_name"] for m in resolve_company("농심은 원재료를 어디서 사 와?", manifests)] == ["농심"]
    assert [m["corp_name"] for m in resolve_company("농심홀딩스 원재료는?", manifests)] == ["농심홀딩스"]


def test_web_route_without_db_or_ollama(tmp_path, monkeypatch):
    import requests

    def offline(*args, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(requests, "post", offline)
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from dart_agent.disclosures.filing_web import mount_filing_search
    app = FastAPI()
    mount_filing_search(app, data_dir=tmp_path)
    mount_filing_search(app, data_dir=tmp_path)
    assert len([r for r in app.routes if getattr(r, 'path', None) == '/api/v1/filing-search']) == 1
    with TestClient(app) as client:
        not_indexed = client.post('/api/v1/filing-search', json={'question':'삼성전자 2025년 사업 내용'})
        assert not_indexed.status_code == 400
        save_index(tmp_path, sample_zip(), rcept_no=RECEIPT,
                   corp_code=CORP, corp_name='삼성전자', stock_code='005930', year=2025)
        yes = client.post('/api/v1/filing-search', json={'question':'삼성전자 2025년 주요 사업 내용'})
        assert yes.status_code == 200
        assert yes.json()['matches']
        assert yes.json()['retrieval_method'] == 'lexical'
        assert '단어 검색 결과' in yes.json()['answer']


def test_install_is_idempotent_and_does_not_replace_existing_chat(tmp_path):
    import importlib.util
    loader_path = Path(__file__).resolve().parents[2] / 'tools' / 'install_filing_rag.py'
    spec = importlib.util.spec_from_file_location('install_filing_rag_test', loader_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / 'apps' / 'api').mkdir(parents=True)
    (tmp_path / 'apps' / 'web').mkdir(parents=True)
    api = tmp_path / 'apps' / 'api' / 'financial_app.py'
    web = tmp_path / 'apps' / 'web' / 'index.html'
    api.write_text('# API\nmount_catalog(app)\n# stable\n', encoding='utf-8')
    web.write_text('<select><option value="analysis">재무분석 Agent</option></select>\n'
                   "const response = await fetch('/api/v1/financial-chat', {\n"
                   '# stable web\n', encoding='utf-8')
    assert '완료' in module.install(tmp_path)
    assert '완료' in module.install(tmp_path)
    assert api.read_text(encoding='utf-8').count('mount_filing_search(app)') == 1
    assert web.read_text(encoding='utf-8').count('value="filing"') == 1
    assert '# stable' in api.read_text(encoding='utf-8')
    assert '# stable web' in web.read_text(encoding='utf-8')
    assert (tmp_path / 'apps' / 'api' / 'financial_app.py.bak_filing_rag').exists()


def test_db_read_only_query_uses_pass_filter(monkeypatch):
    import sys
    from types import SimpleNamespace
    monkeypatch.setitem(sys.modules, "psycopg.rows", SimpleNamespace(dict_row=object()))
    # 외부 DB 연결 없이 사용 조건을 확인한다.
    import importlib.util
    path = Path(__file__).resolve().parents[2] / 'scripts' / 'ingestion' / 'collect_filing_documents.py'
    spec = importlib.util.spec_from_file_location('collect_filing_test', path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    class Cursor:
        def __enter__(self): return self
        def __exit__(self, *args): return None
        def execute(self, sql, params):
            assert "quality_status = 'pass'" in sql
            assert 'ANY(%s::text[])' in sql
            assert params[2] == ['005930']
        def fetchall(self):
            return [{'corp_code': CORP, 'corp_name':'삼성전자','stock_code':'005930','rcept_no':RECEIPT}]
    class Connection:
        def cursor(self, **kwargs):return Cursor()
    got = module.eligible_filings(Connection(), ['005930'])
    assert got[0]['rcept_no'] == RECEIPT
