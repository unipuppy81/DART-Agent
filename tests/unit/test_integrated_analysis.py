"""종합 재무·공시 분석: PASS 출처 격리, 근거 신뢰성, Ollama ID 제한, 설치 회귀."""
from __future__ import annotations

import importlib.util
import io
import json
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.agent.integrated_analysis import (
    _equivalent, _find_evidence, _llm_choose_evidence, _topics, run_integrated_analysis,
)
from dart_agent.agent.integrated_analysis_web import mount_integrated_analysis
from dart_agent.disclosures.filing_rag import save_index

COMPANIES = [Company("00126380", "삼성전자", "005930"), Company("00164779", "SK하이닉스", "000660")]
RECEIPTS = {"00126380": "20260310002820", "00164779": "20260317000635"}
AMOUNTS = {"00126380": {"revenue": 100, "operating_profit": 20, "net_income": 11,
                        "total_assets": 300, "total_liabilities": 100, "total_equity": 200,
                        "operating_cash_flow": 18},
           "00164779": {"revenue": 200, "operating_profit": 70, "net_income": 44,
                        "total_assets": 350, "total_liabilities": 140, "total_equity": 210,
                        "operating_cash_flow": 52}}


class Repo:
    def __init__(self, *, blocked=(), mixed_receipts=False):
        self.blocked = set(blocked)
        self.mixed_receipts = mixed_receipts
        self.financial_calls = 0

    def list_companies(self, as_of):
        assert as_of == date(2026, 12, 21)
        return COMPANIES

    def financials(self, request):
        self.financial_calls += 1
        rows = []
        for company in request.companies:
            if company.corp_code in self.blocked:
                continue
            for code in request.db_metrics:
                if code not in AMOUNTS[company.corp_code]:
                    continue
                receipt = RECEIPTS[company.corp_code]
                if self.mixed_receipts and code == "revenue":
                    receipt = "20260310009999"
                rows.append({"corp_code": company.corp_code, "metric_code": code,
                             "amount": Decimal(AMOUNTS[company.corp_code][code]),
                             "currency": "KRW", "fs_div": request.financial_basis,
                             "quality_status": "pass", "rcept_no": receipt,
                             "row_sha256": "a" * 64, "source_sha256": "b" * 64})
        return rows

    def quality_statuses(self, request):
        return {c.corp_code: "warning" if c.corp_code in self.blocked else "pass"
                for c in request.companies}


def make_archive(company: str) -> bytes:
    xml = f'''<?xml version="1.0" encoding="utf-8"?>
    <DOCUMENT><BODY>
    <SECTION-1><TITLE>II. 사업의 내용</TITLE>
      <SECTION-2><TITLE>1. 사업의 개요</TITLE>
      <P>{company}는 반도체와 디지털 기기 사업을 수행하며, 주요 제품으로 메모리 반도체 및 전자 제품을 생산하고 판매합니다.</P>
      <P>글로벌 생산기지를 운영하며 산업용 반도체 및 소비자 전자제품 공급을 담당하고 있습니다.</P>
      </SECTION-2>
      <SECTION-2><TITLE>5. 위험관리 및 파생거래</TITLE>
      <P>재무위험관리 정책은 시장위험, 신용위험, 유동성위험을 모니터링하고 관리하는 데 중점을 둡니다.</P>
      <P>재무위험관리 정책은 시장위험, 신용위험, 유동성위험을 모니터링하고 관리하는 데 중점을 둡니다.</P>
      <P>환율 변동과 원재료 가격 변동에 따른 위험을 주기적으로 점검하고 있습니다.</P>
      </SECTION-2>
    </SECTION-1>
    </BODY></DOCUMENT>'''
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('report.xml', xml.encode('utf-8'))
    return buf.getvalue()


@pytest.fixture
def indexed(tmp_path):
    for company in COMPANIES:
        save_index(tmp_path, make_archive(company.corp_name),
                   rcept_no=RECEIPTS[company.corp_code], corp_code=company.corp_code,
                   corp_name=company.corp_name, stock_code=company.stock_code, year=2025)
    return tmp_path


Q1 = '삼성전자 2025년 수익성과 사업구조 및 위험요인 분석'
Q2 = '삼성전자와 SK하이닉스 2025년 수익성과 사업구조 위험요인 비교'


def test_one_company_integrated_report_uses_real_receipt(indexed):
    repo = Repo()
    result = run_integrated_analysis(repo, Q1, data_dir=indexed)
    assert repo.financial_calls == 1
    assert result['financial']['report']['companies'][0]['ratios']['operating_margin_pct'] == '20.00'
    assert result['tool_calls']['filing_index_reads'] == 1
    assert result['coverage'][0]['status'] == 'indexed'
    assert result['evidence']
    assert all(e['rcept_no'] == RECEIPTS['00126380'] for e in result['evidence'])
    assert '## 1. 정량 재무분석' in result['answer']
    assert '## 2. 사업보고서 원문 근거' in result['answer']
    assert '공시: https://dart.fss.or.kr/' in result['answer']
    assert result['generated_qualitative_claims'] is False


def test_two_company_comparison_keeps_source_identity(indexed):
    result = run_integrated_analysis(Repo(), Q2, data_dir=indexed)
    assert result['tool_calls']['financial_analysis'] == 1
    assert result['tool_calls']['filing_index_reads'] == 2
    assert len(result['coverage']) == 2
    assert len(result['financial']['comparisons']) >= 1
    for row in result['evidence']:
        assert row['rcept_no'] == RECEIPTS[row['corp_code']]
        assert row['source_url'].endswith(row['rcept_no'])
        assert len(row['source_sha256']) == 64
        assert len(row['chunk_id']) == 64


def test_pass_absent_never_uses_disclosure_even_if_indexed(indexed):
    result = run_integrated_analysis(Repo(blocked={'00126380'}), Q1, data_dir=indexed)
    assert result['coverage'][0]['status'] == 'pass_unavailable'
    assert result['evidence'] == []
    assert '20.00%' not in result['answer']
    assert 'PASS 지표가 없습니다' in result['answer']


def test_missing_document_is_explicit_and_does_not_hide_financial(tmp_path):
    result = run_integrated_analysis(Repo(), Q1, data_dir=tmp_path)
    assert result['coverage'][0]['status'] == 'not_indexed'
    assert result['evidence'] == []
    assert '영업이익률: 20.00%' in result['answer']
    assert '원문 근거 조회 불가' in result['answer']


def test_mismatched_receipts_never_mix(indexed):
    result = run_integrated_analysis(Repo(mixed_receipts=True), Q1, data_dir=indexed)
    assert result['coverage'][0]['status'] == 'ambiguous_receipt'
    assert result['evidence'] == []
    assert '원본 공시 접수번호가 서로 다릅니다' in result['answer']


def test_tampered_index_rejected_and_financial_still_available(indexed):
    manifest = indexed / 'manifests' / 'disclosure_documents' / '20260310002820.json'
    meta = json.loads(manifest.read_text(encoding='utf-8'))
    target = indexed / 'curated' / 'disclosure_chunks' / meta['rcept_no'] / (meta['source_sha256'] + '.jsonl')
    target.write_text('{"corrupted":true}\n', encoding='utf-8')
    result = run_integrated_analysis(Repo(), Q1, data_dir=indexed)
    assert result['coverage'][0]['status'] == 'invalid_index'
    assert result['evidence'] == []
    assert '영업이익률: 20.00%' in result['answer']


def test_tampered_company_identity_in_index_rejected_even_with_new_hash(indexed):
    import hashlib
    manifest = indexed / 'manifests' / 'disclosure_documents' / '20260310002820.json'
    meta = json.loads(manifest.read_text(encoding='utf-8'))
    target = indexed / 'curated' / 'disclosure_chunks' / meta['rcept_no'] / (meta['source_sha256'] + '.jsonl')
    lines = [json.loads(line) for line in target.read_text(encoding='utf-8').splitlines()]
    lines[0]['corp_code'] = '99999999'
    raw = ('\n'.join(json.dumps(l,ensure_ascii=False,sort_keys=True) for l in lines) + '\n').encode('utf-8')
    target.write_bytes(raw)
    meta['index_sha256'] = hashlib.sha256(raw).hexdigest()
    manifest.write_text(json.dumps(meta,ensure_ascii=False), encoding='utf-8')
    result = run_integrated_analysis(Repo(), Q1, data_dir=indexed)
    assert result['coverage'][0]['status'] == 'invalid_index'


def test_deduplicate_repeated_risk_sentences(indexed):
    result = run_integrated_analysis(Repo(), Q1, data_dir=indexed)
    seen = [r['excerpt'] for r in result['evidence'] if r['topic'] == 'risk']
    assert len(seen) <= 2
    assert len(set(seen)) == len(seen)


@pytest.mark.parametrize('q,expected', [
    ('삼성전자 2025년 사업구조 분석', ('business',)),
    ('삼성전자 2025년 위험요인 분석', ('risk',)),
    ('삼성전자 2025년 수익성 종합 분석', ('business','risk')),
])
def test_topic_selection(q, expected):
    assert _topics(q) == expected


def test_similar_quotes_deduplicated():
    a = '회사는 시장위험과 신용위험에 대한 정기적인 점검 체계를 구축하여 운영하고 있습니다.'
    assert _equivalent(a, a)
    assert not _equivalent(a, '해당 기업은 반도체 생산 공정 전반의 설비 투자 확대를 추진하고 있습니다.')


def test_invalid_questions_blocked_before_search(indexed):
    for q in ('삼성전자 2025년 주가 전망', '삼성전자 2025년 매수 추천',
              '삼성전자 2024년 2025년 종합 분석'):
        with pytest.raises(QueryError):
            run_integrated_analysis(Repo(), q, data_dir=indexed)


def test_local_model_valid_ids_only(indexed):
    candidates = [dict(e) for e in run_integrated_analysis(Repo(), Q1, data_dir=indexed)['evidence']]
    class FakeResponse:
        def __init__(self, body): self.body=body
        def raise_for_status(self): pass
        def json(self): return self.body
    get = lambda *a, **kw: FakeResponse({'models':[{'name':'qwen3:4b-instruct'}]})
    chosen = [c['evidence_id'] for c in candidates[:2]]
    post = lambda *a, **kw: FakeResponse({'done':True,'message':{'content':json.dumps({'evidence_ids':chosen})}})
    assert _llm_choose_evidence(candidates,transport_get=get,transport_post=post) == chosen


def test_local_model_rejects_unknown_ids(indexed):
    candidates = [dict(e) for e in run_integrated_analysis(Repo(), Q1, data_dir=indexed)['evidence']]
    class FakeResponse:
        def __init__(self, body): self.body=body
        def raise_for_status(self): pass
        def json(self): return self.body
    get = lambda *a, **kw: FakeResponse({'models':[{'name':'qwen3:4b-instruct'}]})
    post = lambda *a, **kw: FakeResponse({'done':True,'message':{'content':'{"evidence_ids":["FABRICATED"]}'}})
    assert _llm_choose_evidence(candidates,transport_get=get,transport_post=post) is None


def test_optional_llm_failure_falls_back_without_inventing_text(indexed):
    result = run_integrated_analysis(Repo(), Q1, data_dir=indexed, use_llm=True,
                                     transport_get=lambda *a,**kw: (_ for _ in ()).throw(OSError('offline')))
    assert result['llm_evidence_selection'] == 'fallback'
    assert result['evidence']
    assert result['tool_calls']['llm_evidence_selection'] == 1
    assert result['generated_qualitative_claims'] is False


def test_web_route_idempotent_and_requires_db(monkeypatch, indexed):
    app = FastAPI()
    mount_integrated_analysis(app, data_dir=indexed)
    mount_integrated_analysis(app, data_dir=indexed)
    assert len([r for r in app.routes if getattr(r,'path','')=='/api/v1/integrated-analysis']) == 1
    monkeypatch.delenv('DART_DATABASE_URL', raising=False)
    monkeypatch.chdir(indexed)
    with TestClient(app) as client:
        result = client.post('/api/v1/integrated-analysis',json={'question':Q1,'mode':'integrated'})
        assert result.status_code == 503
        assert 'DART_DATABASE_URL' in result.json()['detail']
        invalid = client.post('/api/v1/integrated-analysis',json={'question':'ab'})
        assert invalid.status_code == 422
        invalid_mode = client.post('/api/v1/integrated-analysis',json={'question':Q1,'mode':'openai'})
        assert invalid_mode.status_code == 422


def load_installer():
    path=Path(__file__).resolve().parents[2] / 'tools' / 'install_integrated_analysis.py'
    spec=importlib.util.spec_from_file_location('integrated_install_test', path)
    assert spec and spec.loader
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare_web(tmp_path):
    api=tmp_path/'apps'/'api'/'financial_app.py'
    web=tmp_path/'apps'/'web'/'index.html'
    api.parent.mkdir(parents=True)
    web.parent.mkdir(parents=True)
    api.write_text('# existing\nmount_catalog(app)\nmount_filing_search(app)\n',encoding='utf-8')
    web.write_text('<select><option value="filing">공시 원문 검색</option></select>\n'
                   "const response = await fetch(mode.value === 'filing' ? '/api/v1/filing-search' : '/api/v1/financial-chat', {\n"
                   'keep web features\n',encoding='utf-8')
    return api,web


def test_installer_install_twice_preserves_existing_features(tmp_path):
    module=load_installer()
    api,web=prepare_web(tmp_path)
    assert '완료' in module.install(tmp_path)
    saved_api=api.read_bytes()
    saved_web=web.read_bytes()
    assert '이미 적용' in module.install(tmp_path)
    assert api.read_bytes() == saved_api
    assert web.read_bytes() == saved_web
    assert web.read_text(encoding='utf-8').count('integrated-analysis') == 1
    assert 'keep web features' in web.read_text(encoding='utf-8')
    assert 'mount_catalog(app)' in api.read_text(encoding='utf-8')
    assert (tmp_path/'data'/'backups'/'integrated_analysis'/'financial_app.py').exists()


def test_installer_rejects_before_changes_when_web_anchor_missing(tmp_path):
    module=load_installer()
    api,web=prepare_web(tmp_path)
    web.write_text('not a normal web ui',encoding='utf-8')
    before=api.read_bytes()
    with pytest.raises(ValueError):
        module.install(tmp_path)
    assert api.read_bytes() == before
    assert not (tmp_path/'data'/'backups'/'integrated_analysis'/'financial_app.py').exists()


def test_installer_rejects_before_changes_when_api_anchor_missing(tmp_path):
    module=load_installer()
    api,web=prepare_web(tmp_path)
    api.write_text('app = FastAPI()\n',encoding='utf-8')
    before=web.read_bytes()
    with pytest.raises(ValueError):
        module.install(tmp_path)
    assert web.read_bytes() == before


def test_report_printable_utf8_and_json_serializable(indexed,tmp_path):
    result=run_integrated_analysis(Repo(),Q2,data_dir=indexed)
    path=tmp_path/'report.md'
    path.write_text(result['answer'],encoding='utf-8')
    assert '사업보고서 원문 근거' in path.read_text(encoding='utf-8')
    assert json.loads(json.dumps(result,ensure_ascii=False))['evidence']
    assert all(item['corp_name'] in result['answer'] for item in result['coverage'])


def test_evidence_has_max_two_per_company_per_topic(indexed):
    result=run_integrated_analysis(Repo(),Q2,data_dir=indexed)
    n={}
    for item in result['evidence']:
        key=(item['corp_code'],item['topic'])
        n[key]=n.get(key,0)+1
    assert n and max(n.values())<=2


def test_question_with_filing_body_phrase_is_supported(indexed):
    result=run_integrated_analysis(Repo(),'삼성전자 2025년 공시 본문에서 사업구조와 위험요인 분석',data_dir=indexed)
    assert result['coverage'][0]['status']=='indexed'


def test_llm_cannot_output_text_as_citation(indexed):
    evidence=run_integrated_analysis(Repo(),Q1,data_dir=indexed)['evidence']
    class FakeResponse:
        def __init__(self, body):self.body=body
        def raise_for_status(self):pass
        def json(self):return self.body
    get=lambda *a,**kw: FakeResponse({'models':[{'name':'qwen3:4b-instruct'}]})
    post=lambda *a,**kw: FakeResponse({'done':True,'message':{'content':json.dumps({
        'evidence_ids':[evidence[0]['evidence_id']], 'recommendation':'buy'})}})
    assert _llm_choose_evidence(evidence,transport_get=get,transport_post=post) is None


def test_missing_original_zip_does_not_use_index(indexed):
    receipt = RECEIPTS["00126380"]
    for path in (indexed/"raw"/"disclosure_documents"/receipt).glob("*.zip"):
        path.unlink()
    output = run_integrated_analysis(Repo(), Q1, data_dir=indexed)
    assert output["coverage"][0]["status"] == "invalid_index"
    assert not output["evidence"]


def test_corrupted_original_zip_is_rejected(indexed):
    receipt = RECEIPTS["00126380"]
    for path in (indexed/"raw"/"disclosure_documents"/receipt).glob("*.zip"):
        path.write_bytes(b"changed")
    output = run_integrated_analysis(Repo(), Q1, data_dir=indexed)
    assert output["coverage"][0]["status"] == "invalid_index"
    assert output["tool_calls"]["filing_index_reads"] == 0


def test_web_session_id_validation(monkeypatch,indexed):
    app=FastAPI()
    mount_integrated_analysis(app,data_dir=indexed)
    monkeypatch.delenv('DART_DATABASE_URL',raising=False)
    with TestClient(app) as client:
        bad=client.post('/api/v1/integrated-analysis',json={
            'question':Q1,'session_id':'../../secrets'})
        assert bad.status_code==422
