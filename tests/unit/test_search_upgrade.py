"""질문별 섹션 재정렬, 레이블 없는 기업 탐색, 이전 평가와의 호환성."""
from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path

import pytest

from dart_agent.disclosures.filing_rag import FilingRagError, save_index, search_chunks
from dart_agent.disclosures.hybrid_search import search_hybrid_chunks, search_hybrid_index
from dart_agent.disclosures.search_probes import (
    ProbeError, export_probe_review, load_probes, probe_markdown, run_probes,
)
from dart_agent.disclosures.retrieval_evaluation import (
    AVAILABLE_METHODS, METHODS, evaluate_benchmark, load_benchmark,
)

REC = "20260310002820"


def rows() -> list[dict]:
    documents = [
        ("II. 사업의 내용 / 1. 사업의 개요", "회사는 웨이퍼 원재료 공급사 관련 제품 생산을 하고 있습니다."),
        ("II. 사업의 내용 / 3. 원재료 및 생산설비", "회사는 웨이퍼 원재료 공급사 관련 제품 생산을 하고 있습니다."),
        ("I. 회사의 개요 / 회사의 연혁", "회사는 웨이퍼 원재료 공급사 관련 제품 생산을 하고 있습니다."),
        ("II. 사업의 내용 / 5. 위험관리 및 파생거래", "회사는 신용위험 유동성위험 시장위험을 관리하는 정책을 마련하였습니다."),
        ("(첨부)재 무 제 표 / 주석", "회사는 신용위험 유동성위험 시장위험을 관리하는 정책을 마련하였습니다."),
    ]
    return [{"text": body, "section_path": section, "chunk_id": str(i).zfill(64),
             "paragraph_no": i, "file_name": "main.xml", "rcept_no": REC,
             "source_sha256": "a"*64, "source_url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={REC}"}
            for i, (section, body) in enumerate(documents, 1)]


def _archive() -> bytes:
    xml = """<?xml version="1.0" encoding="UTF-8"?><DOCUMENT><BODY>
    <SECTION-1><TITLE>II. 사업의 내용</TITLE>
    <SECTION-2><TITLE>1. 사업의 개요</TITLE>
    <P>회사는 웨이퍼 원재료 공급사 관련 제품 생산을 하고 있습니다.</P></SECTION-2>
    <SECTION-2><TITLE>5. 위험관리 및 파생거래</TITLE>
    <P>회사는 신용위험 유동성위험 시장위험을 관리하는 정책을 마련하였습니다.</P>
    </SECTION-2></SECTION-1></BODY></DOCUMENT>"""
    b = io.BytesIO()
    with zipfile.ZipFile(b, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('main.xml', xml)
    return b.getvalue()


def _indexed(tmp_path: Path) -> None:
    save_index(tmp_path, _archive(), rcept_no=REC, corp_code="00126380",
               corp_name="삼성전자", stock_code="005930", year=2025)


def test_hybrid_keeps_only_real_lexical_candidates():
    docs = rows()
    lexical = search_chunks(docs, "웨이퍼 원재료 공급사", top_k=8)
    hybrid = search_hybrid_chunks(docs, "웨이퍼 원재료 공급사", topic="business", top_k=5)
    assert {r['chunk_id'] for r in hybrid} == {r['chunk_id'] for r in lexical}
    assert all(item['retrieval_rule'] == 'lexical_query_aware_section_rerank_v1' for item in hybrid)
    assert hybrid[0]['section_path'].endswith('원재료 및 생산설비')
    assert hybrid[0]['section_bonus'] > hybrid[-1]['section_bonus']


def test_hybrid_risk_notes_not_excluded_by_hard_section_filter():
    results = search_hybrid_chunks(rows(), '시장위험 신용위험 유동성위험', topic='risk')
    assert any('주석' in r['section_path'] for r in results)
    assert results[0]['section_path'].endswith('위험관리 및 파생거래')


@pytest.mark.parametrize('topic,top_k', [('hacked', 5), ('business', 9), ('risk', 0)])
def test_bad_hybrid_configuration_rejected(topic, top_k):
    with pytest.raises(FilingRagError):
        search_hybrid_chunks(rows(), '위험관리', topic=topic, top_k=top_k)


def test_hybrid_index_grounded_and_rejects_wrong_year(tmp_path):
    _indexed(tmp_path)
    result = search_hybrid_index(tmp_path, '삼성전자 2025년 신용위험 위험관리', topic='risk')
    assert result['company'] == '삼성전자'
    assert result['matches'] and result['matches'][0]['rcept_no'] == REC
    assert result['generated_summary'] is False
    with pytest.raises(FilingRagError, match='연도'):
        search_hybrid_index(tmp_path, '삼성전자 2024년 신용위험 위험관리', topic='risk')


def test_hybrid_index_rejects_raw_archive_tampering(tmp_path):
    _indexed(tmp_path)
    m = next((tmp_path/'manifests/disclosure_documents').glob('*.json'))
    info = json.loads(m.read_text('utf8'))
    zip_path = tmp_path/'raw/disclosure_documents'/REC/(info['source_sha256']+'.zip')
    zip_path.write_bytes(b'bad')
    with pytest.raises(FilingRagError):
        search_hybrid_index(tmp_path, '삼성전자 2025년 신용위험 위험관리', topic='risk')


def test_old_suite_and_default_methods_not_changed(tmp_path):
    suite = {'schema_version': 1, 'label_scope': 'known_positives_only', 'cases': []}
    assert METHODS == ('lexical', 'section_aware')
    assert AVAILABLE_METHODS == ('lexical', 'section_aware', 'hybrid')
    path = Path(__file__).resolve().parents[2]/'benchmarks/filing_search_extended.json'
    extended = load_benchmark(path)
    assert len(extended['cases']) == 24
    assert len({case['rcept_no'] for case in extended['cases']}) == 2
    assert sum(x['cohort'] == 'paraphrase' for x in extended['cases']) == 12
    assert all(any(x['id'] == c['variant_of'] and x['positives'] == c['positives']
                   for x in extended['cases']) for c in extended['cases'] if c.get('variant_of'))


def test_evaluator_can_compare_hybrid_and_reports_cohorts(tmp_path):
    _indexed(tmp_path)
    case = {'id': 'SAM-BUS', 'corp_code': '00126380', 'stock_code': '005930',
            'rcept_no': REC, 'year': 2025, 'topic': 'business', 'cohort': 'seed',
            'question': '삼성전자 2025년 웨이퍼 원재료 공급사', 'positives': [
                {'file_name': 'main.xml', 'paragraph_no': 1, 'anchor': '웨이퍼 원재료'}]}
    suite = {'schema_version': 1, 'label_scope': 'known_positives_only', 'cases': [case]}
    result = evaluate_benchmark(tmp_path, suite, methods=('lexical','hybrid'), top_k=5)
    assert set(result['summary']) == {'lexical','hybrid'}
    assert result['cohorts']['seed']['hybrid']['cases'] == 1
    assert result['summary']['hybrid']['reviewed_precision_at_k'] is None


def test_probe_index_coverage_and_review_csv(tmp_path):
    _indexed(tmp_path)
    suite = {'schema_version': 1, 'label_scope': 'unlabeled_probes', 'companies': [
        {'corp_name': '삼성전자', 'stock_code': '005930', 'year': 2025},
        {'corp_name': '없는기업', 'stock_code': '999999', 'year': 2025}]}
    result = run_probes(tmp_path, suite)
    assert result['indexed_companies'] == 1
    assert result['queries'] == 4
    assert len(result['skipped']) == 1
    assert 'hit_rate_at_k' not in result
    assert '정답' in probe_markdown(result)
    review = tmp_path/'probe_review.csv'
    export_probe_review(result, review)
    assert next(csv.DictReader(review.open(encoding='utf-8-sig')))['relevant'] == ''
    with pytest.raises(FileExistsError):
        export_probe_review(result, review)


def test_probe_schema_rejects_duplicate_codes(tmp_path):
    path = tmp_path/'probes.json'
    path.write_text(json.dumps({'schema_version':1,'label_scope':'unlabeled_probes',
        'companies':[{'corp_name':'삼성전자','stock_code':'005930','year':2025},
                     {'corp_name':'다른회사','stock_code':'005930','year':2025}]}),encoding='utf8')
    with pytest.raises(ProbeError):
        load_probes(path)


def test_ten_collected_companies_are_present_in_probe_config():
    path = Path(__file__).resolve().parents[2]/'benchmarks/filing_search_probes.json'
    p = load_probes(path)
    assert len(p['companies']) == 10
    assert {'000020','000100','000150'} <= {x['stock_code'] for x in p['companies']}


def test_comparison_counts_nonregression_and_never_autoswitch(tmp_path):
    from dart_agent.disclosures.retrieval_evaluation import compare_search_methods, render_comparison_markdown
    _indexed(tmp_path)
    case = {'id': 'SAM-BUS', 'corp_code': '00126380', 'stock_code': '005930',
            'rcept_no': REC, 'year': 2025, 'topic': 'business',
            'question': '삼성전자 2025년 웨이퍼 원재료 공급사', 'positives': [
                {'file_name': 'main.xml', 'paragraph_no': 1, 'anchor': '웨이퍼 원재료'}]}
    suite = {'schema_version': 1, 'label_scope': 'known_positives_only', 'cases': [case]}
    result = evaluate_benchmark(tmp_path, suite, methods=('lexical','hybrid'))
    comparison = compare_search_methods(result)
    assert comparison['automatic_default_switch'] is False
    assert comparison['hit_delta_pct_points'] == 0
    assert '1위 결과 변경' in render_comparison_markdown(comparison)
    with pytest.raises(Exception, match='비교할 검색기'):
        compare_search_methods(result, candidate='section_aware')
