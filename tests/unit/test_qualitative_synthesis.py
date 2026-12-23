"""공시 섹션 랭킹과 원문 인용 검증: 모의 데이터로만 실행."""
from __future__ import annotations

import io
import json
import zipfile
from datetime import date
from decimal import Decimal

import pytest

from dart_agent.agent.qualitative_synthesis import (
    rank_topic_evidence, validate_literal_quotes, ollama_literal_quotes,
    build_literal_claims, build_qualitative_comparisons, audit_claims,
)
from dart_agent.agent.integrated_analysis import run_integrated_analysis
from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.disclosures.filing_rag import save_index


SHA = 'a' * 64
RECEIPT_A = '20260310002820'
RECEIPT_B = '20260317000635'


def row(section, text, number=1, *, receipt=RECEIPT_A, company='삼성전자', corp='00126380', topic='business'):
    return {
        'chunk_id': str(number).zfill(64), 'rcept_no': receipt, 'source_sha256': SHA,
        'source_url': 'https://dart.fss.or.kr/dsaf001/main.do?rcpNo=' + receipt,
        'section_path': section, 'text': text, 'file_name': receipt + '.xml',
        'paragraph_no': number, 'corp_code': corp, 'corp_name': company, 'stock_code': '005930',
        'excerpt': text, 'topic': topic, 'topic_name': '사업구조' if topic == 'business' else '위험요인',
        'evidence_id': 'E' + str(number).zfill(2),
    }


def test_business_prefers_business_over_history_and_financial_notes():
    history = row('I. 회사의 개요 / 2. 회사의 연혁',
                  '반도체 사업의 역사를 설명하며 과거 인수 사업부문을 정리합니다.', 1)
    notes = row('IV. 이사의 경영진단 / 4. 유동성 및 자금조달',
                '사업부문과 생산거점에 대해 자금 지출을 설명합니다.', 2)
    overview = row('II. 사업의 내용 / 1. 사업의 개요',
                   '당사는 반도체 사업부문에서 메모리 제품을 생산하고 고객에게 판매합니다.', 3)
    found = rank_topic_evidence([history, notes, overview], 'business')
    assert len(found) == 1
    assert found[0]['paragraph_no'] == 3
    assert found[0]['retrieval_rule'] == 'section_aware_exact_source'


def test_risk_prefers_official_risk_section_over_generic_forecast():
    forecast = row('II. 사업의 내용 / 7. 기타 참고사항',
                   '사업 분야의 향후 수요 약세와 위험 가능성을 전망합니다.', 1)
    notes = row('(첨부)연결재무제표 / 주석 / 재무위험관리',
                '회사는 금리위험과 신용위험을 감시하고 있습니다.', 2)
    official = row('II. 사업의 내용 / 5. 위험관리 및 파생거래',
                   '회사는 환율변동과 유동성위험을 모니터링하는 위험관리 정책을 운영합니다.', 3)
    found = rank_topic_evidence([forecast, notes, official], 'risk')
    assert [x['paragraph_no'] for x in found] == [3, 2]


def test_reranker_removes_repeated_near_duplicate():
    section = 'II. 사업의 내용 / 5. 위험관리 및 파생거래'
    text = '회사는 시장위험과 신용위험을 정기적으로 관리하며 유동성위험에 대비합니다.'
    assert len(rank_topic_evidence([row(section, text, 1), row(section, text, 2)], 'risk')) == 1


def test_offtopic_chunks_never_reclassified_by_common_keyword():
    found = rank_topic_evidence([row('IV. 영업양수도 및 재무현황',
                                     '사업부문에 대한 과거 인수 및 투자 활동입니다.', 1)], 'business')
    assert found == []


@pytest.mark.parametrize('topic', ['unknown', '', 'FINANCIAL'])
def test_unknown_topic_rejected(topic):
    with pytest.raises(ValueError):
        rank_topic_evidence([], topic)


def sample_evidence():
    x = row('II. 사업의 내용 / 1. 사업의 개요',
            '회사는 반도체 사업부문에서 DRAM 및 NAND 메모리 제품을 생산하고 판매합니다.', 1)
    y = row('II. 사업의 내용 / 5. 위험관리 및 파생거래',
            '회사는 외화 자산 관련 환율 변동 위험 및 유동성위험을 관리합니다.', 2, topic='risk')
    return [x, y]


@pytest.mark.parametrize('proposal', [
    {'quotes': [{'evidence_id': 'E88', 'quote': '존재하지 않는 근거를 인용하는 가짜 정보입니다.'}]},
    {'quotes': [{'evidence_id': 'E01', 'quote': '회사는 전세계 시장점유율이 100%입니다.'}]},
    {'quotes': [{'evidence_id': 'E01', 'quote': '회사는 반도체 사업부문에서 DRAM 및 NAND 메모리 제품을 생산하고 판매합니다.', 'reason': '매수'}]},
    {'quotes': [{'evidence_id': 'E01', 'quote': '회사는 반도체 사업부문에서 DRAM 및 NAND 메모리 제품을 생산하고 판매합니다.'},
                {'evidence_id': 'E01', 'quote': '회사는 반도체 사업부문에서 DRAM 및 NAND 메모리 제품을 생산하고 판매합니다.'}]},
    {'quotes': [{'evidence_id': 'E02', 'quote': '주식 매수'}]},
    {'quote': '직접 출처 없음'},
    {'quotes': '없는 주장'},
])
def test_unsupported_llm_literal_quote_is_rejected(proposal):
    assert validate_literal_quotes(sample_evidence(), proposal) is None


def test_valid_quote_must_be_exact_original_substring():
    x = sample_evidence()[0]
    quote = '반도체 사업부문에서 DRAM 및 NAND 메모리 제품을 생산하고 판매합니다.'
    assert validate_literal_quotes([x], {'quotes': [{'evidence_id': 'E01', 'quote': quote}]}) == {'E01': quote}
    assert validate_literal_quotes([x], {'quotes': [{'evidence_id': 'E01', 'quote': quote.replace('및', '와')} ]}) is None


def test_claims_are_only_extracts_from_verified_evidence():
    evidence = sample_evidence()
    claims = build_literal_claims(evidence)
    assert len(claims) == 2
    assert all(c['verification'] == 'verbatim_substring' for c in claims)
    assert audit_claims(evidence, claims)['all_supported']
    assert all(c['quote'] in evidence[n]['excerpt'] for n, c in enumerate(claims))
    claims[0]['source_url'] = 'https://example.com'
    assert audit_claims(evidence, claims)['unsupported_claims'] == 1


def test_company_qualitative_comparison_does_not_claim_risk_ranking():
    a = row('II. 사업의 내용 / 5. 위험관리',
            '회사는 시장위험, 유동성위험 및 환율 변동을 관리합니다.', 1, topic='risk')
    b = row('II. 사업의 내용 / 5. 위험관리',
            '회사는 신용위험과 환율 변동을 관리하고 있습니다.', 2,
            company='SK하이닉스', corp='00164779', receipt=RECEIPT_B, topic='risk')
    compared = build_qualitative_comparisons([
        {'corp_code': '00126380', 'corp_name': '삼성전자'},
        {'corp_code': '00164779', 'corp_name': 'SK하이닉스'},
    ], [a, b], ['risk'])
    assert len(compared) == 1
    assert compared[0]['status'] == 'compared'
    assert compared[0]['risk_level_comparison'] is False
    assert compared[0]['shared_mentions'] == ['환율']
    assert compared[0]['basis'] == 'selected_excerpts_only'


def test_missing_company_evidence_does_not_imply_absence_of_risk():
    coverage = [{'corp_code': '00126380', 'corp_name': '삼성전자'},
                {'corp_code': '00164779', 'corp_name': 'SK하이닉스'}]
    result = build_qualitative_comparisons(coverage, [sample_evidence()[1]], ['risk'])
    assert result[0]['status'] == 'evidence_incomplete'
    assert result[0]['second_mentions'] == {}


class Response:
    def __init__(self, body): self.body = body
    def raise_for_status(self): pass
    def json(self): return self.body


def local_get(*args, **kwargs):
    return Response({'models': [{'name': 'qwen3:4b-instruct'}]})


def test_qwen_literal_selection_payload_and_validation():
    evidence = sample_evidence()[:1]
    quote = '반도체 사업부문에서 DRAM 및 NAND 메모리 제품을 생산하고 판매합니다.'
    captured = {}
    def post(*args, **kwargs):
        captured.update({'args': args, **kwargs})
        return Response({'done': True, 'message': {'content': json.dumps({
            'quotes': [{'evidence_id': 'E01', 'quote': quote}]
        }, ensure_ascii=False)}})
    assert ollama_literal_quotes(evidence, transport_get=local_get, transport_post=post) == {'E01': quote}
    assert captured['args'][0] == 'http://127.0.0.1:11434/api/chat'
    assert captured['json']['stream'] is False
    assert captured['json']['think'] is False
    assert 'Authorization' not in captured.get('headers', {})


def test_qwen_hallucinated_quote_falls_back():
    evidence = sample_evidence()[:1]
    post = lambda *a, **k: Response({'done': True, 'message': {'content': json.dumps({
        'quotes': [{'evidence_id': 'E01', 'quote': '존재하지 않는 새로운 공시 내용을 생성했습니다.'}]
    }, ensure_ascii=False)}})
    assert ollama_literal_quotes(evidence, transport_get=local_get, transport_post=post) is None


class FakeRepo:
    COMPANIES = [Company('00126380', '삼성전자', '005930'), Company('00164779', 'SK하이닉스', '000660')]
    def list_companies(self, as_of):
        assert as_of == date(2026, 12, 21)
        return self.COMPANIES
    def financials(self, request):
        output = []
        for company in request.companies:
            for metric in request.db_metrics:
                if metric not in ('revenue', 'operating_profit', 'net_income', 'total_assets', 'total_liabilities', 'total_equity', 'operating_cash_flow'):
                    continue
                output.append({
                    'corp_code': company.corp_code, 'metric_code': metric, 'amount': Decimal('100'),
                    'currency': 'KRW', 'fs_div': request.financial_basis, 'quality_status': 'pass',
                    'rcept_no': RECEIPT_A if company.corp_code == '00126380' else RECEIPT_B,
                    'row_sha256': SHA, 'source_sha256': 'b' * 64,
                })
        return output
    def quality_statuses(self, request):
        return {x.corp_code: 'pass' for x in request.companies}


def archive():
    xml = '''<?xml version="1.0" encoding="utf-8"?>
    <DOCUMENT><BODY><SECTION-1><TITLE>II. 사업의 내용</TITLE>
     <SECTION-2><TITLE>1. 사업의 개요</TITLE>
     <P>당사는 반도체 사업부문에서 DRAM과 NAND 제품을 개발하고 판매하고 있습니다.</P>
     <P>생산시설에서 메모리 반도체 제품을 제조하여 전 세계 고객에게 판매합니다.</P>
     </SECTION-2>
     <SECTION-2><TITLE>5. 위험관리 및 파생거래</TITLE>
     <P>회사는 외화표시 자산의 환율변동위험과 유동성위험을 관리하고 있습니다.</P>
     </SECTION-2></SECTION-1></BODY></DOCUMENT>'''
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as f:
        f.writestr('filing.xml', xml.encode('utf-8'))
    return stream.getvalue()


@pytest.fixture
def indexes(tmp_path):
    for c, receipt in [('00126380', RECEIPT_A), ('00164779', RECEIPT_B)]:
        company = '삼성전자' if c == '00126380' else 'SK하이닉스'
        stock = '005930' if c == '00126380' else '000660'
        save_index(tmp_path, archive(), rcept_no=receipt, corp_code=c, corp_name=company,
                   stock_code=stock, year=2025)
    return tmp_path


def test_integrated_report_has_verified_claims_and_side_by_side_mentions(indexes):
    result = run_integrated_analysis(FakeRepo(),
        '삼성전자와 SK하이닉스의 2025년 연결 수익성과 사업구조 위험요인 종합 비교',
        data_dir=indexes)
    assert result['coverage'][0]['status'] == 'indexed'
    assert result['audit']['all_supported']
    assert len(result['claims']) >= 2
    assert result['qualitative_comparisons']
    assert result['generated_qualitative_claims'] is False
    assert '## 3. 근거에 연결된 정성 확인 사항' in result['answer']
    assert '## 4. 기업 간 공시 표현 비교' in result['answer']
    assert '## 5. 출처·주장 검증' in result['answer']
    assert '## 6. 분석 제한' in result['answer']
    assert all(c['quote'] in next(e['excerpt'] for e in result['evidence'] if e['evidence_id'] == c['evidence_id'])
               for c in result['claims'])


def test_integrated_local_narrative_fallback_never_writes_fabrication(indexes):
    bad_reply = lambda *a, **k: Response({'done': True, 'message': {'content': json.dumps({
        'quotes': [{'evidence_id': 'E01', 'quote': '이 기업은 위험이 전혀 없고 주가가 상승합니다.'}]
    }, ensure_ascii=False)}})
    result = run_integrated_analysis(FakeRepo(), '삼성전자 2025년 사업구조 위험요인 분석',
        data_dir=indexes, narrative_mode='local', transport_get=local_get, transport_post=bad_reply)
    assert result['quote_mode'] == 'deterministic_literal_quote'
    assert '주가가 상승' not in result['answer']
    assert result['tool_calls']['llm_quote_selection'] == 1
    assert result['audit']['all_supported']


def test_integrated_invalid_narrative_mode_rejected_without_db(indexes):
    with pytest.raises(QueryError, match='정성 인용 모드'):
        run_integrated_analysis(FakeRepo(), '삼성전자 2025년 사업구조 위험요인 분석',
                                data_dir=indexes, narrative_mode='unrestricted')


def test_index_text_tampering_rejected_even_if_manifest_checksum_changed(indexes):
    """인덱스 파일 해시만 재계산해도 문단의 chunk_id가 원문 내용에 묶여 있어야 한다."""
    import hashlib
    mpath = indexes / 'manifests' / 'disclosure_documents' / (RECEIPT_A + '.json')
    manifest = json.loads(mpath.read_text(encoding='utf-8'))
    jpath = indexes / 'curated' / 'disclosure_chunks' / RECEIPT_A / (manifest['source_sha256'] + '.jsonl')
    rows = [json.loads(line) for line in jpath.read_text(encoding='utf-8').splitlines()]
    rows[0]['text'] += ' 확인되지 않은 문장이 주입됐습니다.'
    blob = ('\n'.join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows) + '\n').encode('utf-8')
    jpath.write_bytes(blob)
    manifest['index_sha256'] = hashlib.sha256(blob).hexdigest()
    mpath.write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
    result = run_integrated_analysis(FakeRepo(), '삼성전자 2025년 사업구조 위험요인 분석', data_dir=indexes)
    assert result['coverage'][0]['status'] == 'invalid_index'
    assert not result['evidence']


def test_both_mode_and_narrative_reject_invalid_request(indexes):
    from dart_agent.agent.integrated_analysis_web import IntegratedAnalysisBody
    import pydantic
    with pytest.raises(pydantic.ValidationError):
        IntegratedAnalysisBody(question='삼성전자 2025년 사업구조 분석', narrative_mode='unrestricted')
