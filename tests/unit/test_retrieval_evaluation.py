"""사업보고서 RAG 평가: 검색 품질 지표, 양성 레이블, 수기 판정, 보안 회귀 테스트."""
from __future__ import annotations

import copy
import csv
import importlib.util
import io
import json
import zipfile
from pathlib import Path

import pytest

from dart_agent.disclosures.filing_rag import load_manifests, save_index
from dart_agent.disclosures.judgment_pool import apply_judgments, build_pool, read_pool, write_pool
from dart_agent.disclosures.retrieval_evaluation import (
    EvaluationError, evaluate_benchmark, export_review_csv, load_benchmark, read_judgments, render_markdown,
)


R1 = "20260310002820"
R2 = "20260317000635"
XML = '''<?xml version="1.0" encoding="UTF-8"?><DOCUMENT><BODY>
<SECTION-1><TITLE>II. 사업의 내용</TITLE>
<SECTION-2><TITLE>1. 사업의 개요</TITLE>
<P>당사는 DRAM 반도체 사업을 영위하며 제품을 생산하고 글로벌 시장에 판매하고 있습니다.</P>
<P>회사 지역총괄 운영과 생산기지 연구개발 현황은 연례 사업보고서에 기재되어 있습니다.</P>
</SECTION-2>
<SECTION-2><TITLE>5. 위험관리 및 파생거래</TITLE>
<P>당사는 환율변동 시장위험 신용위험 유동성위험 등에 대한 위험관리 정책을 운영하고 있습니다.</P>
<P>외환관리부서의 담당자가 매일 자금유동성과 환율 변동 위험을 모니터링하고 있습니다.</P>
</SECTION-2></SECTION-1></BODY></DOCUMENT>'''


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        # 만든 시각이 달라도 같은 파일이 되게 고정
        entry = zipfile.ZipInfo('main.xml', date_time=(2026, 1, 1, 0, 0, 0))
        z.writestr(entry, XML.encode('utf-8'), compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def data(tmp_path: Path) -> dict:
    # 작은 가짜 원문으로 두 기업·두 주제를 테스트한다.
    for receipt, corp, name, stock in [(R1, '00126380', '삼성전자', '005930'),
                                       (R2, '00164779', 'SK하이닉스', '000660')]:
        save_index(tmp_path, _zip(), rcept_no=receipt, corp_code=corp,
                   corp_name=name, stock_code=stock, year=2025)
    cases = []
    for label, receipt, corp, name, stock in [
        ('SAM', R1, '00126380', '삼성전자', '005930'),
        ('SK', R2, '00164779', 'SK하이닉스', '000660')]:
        for topic, para, anchor, query in [
            ('business', 1, 'DRAM 반도체', '반도체 DRAM 제품 사업 내용'),
            ('risk', 3, '환율변동 시장위험', '위험관리 환율변동 시장위험')]:
            cases.append({"id": f"{label}-{topic}", "question": f"{name} 2025년 {query}",
                          "corp_code": corp, "stock_code": stock, "rcept_no": receipt,
                          "year": 2025, "topic": topic,
                          "positives": [{"file_name": "main.xml", "paragraph_no": para, "anchor": anchor}]})
    return {"schema_version": 1, "name": "단위 평가", "label_scope": "known_positives_only", "cases": cases}


def test_seed_json_is_structurally_valid():
    path = Path(__file__).resolve().parents[2] / 'benchmarks/filing_search_seed.json'
    suite = load_benchmark(path)
    assert len(suite['cases']) == 12
    assert {x['rcept_no'] for x in suite['cases']} == {R1, R2}


def test_offline_lexical_vs_section_aware(tmp_path):
    suite = data(tmp_path)
    result = evaluate_benchmark(tmp_path, suite, top_k=3)
    assert result['case_count'] == 4
    assert result['unique_indexed_receipts'] == 2
    assert set(result['summary']) == {'lexical', 'section_aware'}
    for summary in result['summary'].values():
        assert summary['hit_rate_at_k'] == 1.0
        assert 0 < summary['mrr_at_k'] <= 1
        assert summary['known_positive_recall_at_k'] == 1.0
        assert summary['reviewed_precision_at_k'] is None
        assert summary['fully_judged_cases'] == 0
    assert '미평가' in render_markdown(result)


def test_review_export_does_not_overwrite(tmp_path):
    result = evaluate_benchmark(tmp_path, data(tmp_path), top_k=3)
    review = tmp_path / 'review.csv'
    export_review_csv(result, review)
    with pytest.raises(FileExistsError):
        export_review_csv(result, review)
    with review.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert rows and all(row['relevant'] == '' for row in rows)
    assert {'case_id', 'rank', 'chunk_id', 'question', 'excerpt'} <= set(rows[0])


def test_full_review_precision_only_when_judged(tmp_path):
    result = evaluate_benchmark(tmp_path, data(tmp_path), top_k=3)
    review = tmp_path / 'review.csv'
    export_review_csv(result, review)
    with review.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        fields, rows = reader.fieldnames, list(reader)
    for row in rows:
        row['relevant'] = row['seed_positive']  # 예제 색인에서는 첫 문단 외 나머지는 무관하다고 가정
    with review.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    decisions = read_judgments(review)
    evaluated = evaluate_benchmark(tmp_path, data(tmp_path), top_k=3, judgments=decisions)
    for method in ('lexical', 'section_aware'):
        score = evaluated['summary'][method]
        assert score['fully_judged_cases'] == 4
        assert score['judgment_coverage'] == 1.0
        assert 0 < score['reviewed_precision_at_k'] <= 1


def test_partial_review_precision_is_not_implicitly_zero(tmp_path):
    suite = data(tmp_path)
    output = evaluate_benchmark(tmp_path, suite, top_k=3)
    first = output['cases'][0]
    judgments = {(first['id'], first['method'], 1): (first['results'][0]['chunk_id'],
                 int(first['results'][0]['seed_positive']))}
    checked = evaluate_benchmark(tmp_path, suite, top_k=3, judgments=judgments)
    assert checked['summary']['lexical']['fully_judged_cases'] == 0
    assert checked['summary']['lexical']['reviewed_precision_at_k'] is None


def test_partial_review_with_top1_computes_precision(tmp_path):
    suite = data(tmp_path)
    output = evaluate_benchmark(tmp_path, suite, top_k=1)
    first = output['cases'][0]
    judgments = {(first['id'], first['method'], 1): (first['results'][0]['chunk_id'],
                 int(first['results'][0]['seed_positive']))}
    checked = evaluate_benchmark(tmp_path, suite, top_k=1, judgments=judgments)
    assert checked['summary']['lexical']['fully_judged_cases'] == 1
    assert checked['summary']['section_aware']['reviewed_precision_at_k'] is None


def test_mismatched_anchor_fails_closed(tmp_path):
    suite = data(tmp_path)
    suite['cases'][0]['positives'][0]['anchor'] = '원문에 없는 조작된 정답'
    with pytest.raises(EvaluationError, match='앵커'):
        evaluate_benchmark(tmp_path, suite)


def test_missing_index_fails_closed(tmp_path):
    case = {"schema_version": 1, "name": "", "label_scope": "known_positives_only", "cases": [
        {"id": 'SAM-BUS', "question": '삼성전자 2025년 사업 내용',
         "corp_code": '00126380', "stock_code": '005930', "rcept_no": R1,
         "year": 2025, "topic": "business", "positives": [
             {"file_name": "main.xml", "paragraph_no": 1, "anchor": "DRAM 반도체"}]}]}
    with pytest.raises(EvaluationError, match='색인 없음'):
        evaluate_benchmark(tmp_path, case)


def test_tampered_raw_zip_fails_closed(tmp_path):
    suite = data(tmp_path)
    manifest = next(m for m in load_manifests(tmp_path) if m['rcept_no'] == R1)
    raw = tmp_path / 'raw/disclosure_documents' / R1 / (manifest['source_sha256'] + '.zip')
    raw.write_bytes(b'corrupted')
    with pytest.raises(EvaluationError, match='원본 검증'):
        evaluate_benchmark(tmp_path, suite)


def test_tampered_index_fails_closed(tmp_path):
    suite = data(tmp_path)
    manifest = next(m for m in load_manifests(tmp_path) if m['rcept_no'] == R1)
    index = tmp_path / 'curated/disclosure_chunks' / R1 / (manifest['source_sha256'] + '.jsonl')
    index.write_text('{}\n', encoding='utf-8')
    with pytest.raises(EvaluationError, match='색인·원본'):
        evaluate_benchmark(tmp_path, suite)


def test_stale_judgment_detected(tmp_path):
    suite = data(tmp_path)
    result = evaluate_benchmark(tmp_path, suite)
    first = result['cases'][0]
    j = {(first['id'], first['method'], 1): ('0' * 64, 1)}
    with pytest.raises(EvaluationError, match='순위'):
        evaluate_benchmark(tmp_path, suite, judgments=j)


def test_review_conflicts_with_gold_rejected(tmp_path):
    suite = data(tmp_path)
    result = evaluate_benchmark(tmp_path, suite)
    first = next(c for c in result['cases'] if any(x['seed_positive'] for x in c['results']))
    gold = next(x for x in first['results'] if x['seed_positive'])
    j = {(first['id'], first['method'], gold['rank']): (gold['chunk_id'], 0)}
    with pytest.raises(EvaluationError, match='양성 정답'):
        evaluate_benchmark(tmp_path, suite, judgments=j)


def test_extra_judgments_rejected(tmp_path):
    suite = data(tmp_path)
    with pytest.raises(EvaluationError, match='없는 문항'):
        evaluate_benchmark(tmp_path, suite, judgments={('UNKNOWN', 'lexical', 1): ('0'*64, 0)})


def test_invalid_dataset_rejected(tmp_path):
    obj = data(tmp_path)
    path = tmp_path / 'suite.json'
    obj['cases'].append(copy.deepcopy(obj['cases'][0]))
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding='utf-8')
    with pytest.raises(EvaluationError, match='중복'):
        load_benchmark(path)


def test_invalid_review_value_rejected(tmp_path):
    path = tmp_path / 'review.csv'
    path.write_text('case_id,method,rank,chunk_id,relevant\nTEST,lexical,1,' + '0'*64 + ',maybe\n', encoding='utf-8')
    with pytest.raises(EvaluationError, match='판정 값'):
        read_judgments(path)


def test_missing_company_in_question_rejected(tmp_path):
    suite = data(tmp_path)
    suite['cases'][0]['question'] = '2025년 반도체 사업 내용'
    with pytest.raises(EvaluationError, match='식별자'):
        evaluate_benchmark(tmp_path, suite)


def test_markdown_has_failures_and_breakdown(tmp_path):
    suite = data(tmp_path)
    suite['cases'][0]['question'] = '삼성전자 2025년 원문에서 찾기 어려운 모호한 단어해석'
    report = evaluate_benchmark(tmp_path, suite, top_k=2)
    md = render_markdown(report)
    assert '기업·주제별 진단' in md
    assert '실패·낮은 순위 사례' in md
    assert 'SAM-business' in md


def test_invalid_retrieval_configuration_rejected(tmp_path):
    suite = data(tmp_path)
    with pytest.raises(EvaluationError):
        evaluate_benchmark(tmp_path, suite, top_k=9)
    with pytest.raises(EvaluationError):
        evaluate_benchmark(tmp_path, suite, methods=('hacked',))


def test_no_hit_has_zero_recall_and_mrr(tmp_path):
    suite = data(tmp_path)
    suite['cases'] = suite['cases'][:1]
    suite['cases'][0]['question'] = '삼성전자 2025년 알려지지않은 고유한드문명칭'
    result = evaluate_benchmark(tmp_path, suite, top_k=3, methods=('lexical',))
    score = result['summary']['lexical']
    assert score['hit_rate_at_k'] == 0
    assert score['mrr_at_k'] == 0
    assert score['known_positive_recall_at_k'] == 0
    assert score['failures'] == 1


def test_multiple_known_positives_recall(tmp_path):
    suite = data(tmp_path)
    case = suite['cases'][0]
    case['positives'].append({'file_name': 'main.xml', 'paragraph_no': 2, 'anchor': '지역총괄 운영'})
    result = evaluate_benchmark(tmp_path, suite, top_k=1, methods=('lexical',))
    assert result['cases'][0]['gold_count'] == 2
    assert result['cases'][0]['known_positive_recall_at_k'] <= 0.5


def test_same_receipt_inconsistent_company_rejected(tmp_path):
    suite = data(tmp_path)
    suite['cases'][1]['stock_code'] = '000660'
    with pytest.raises(EvaluationError, match='식별 불일치'):
        evaluate_benchmark(tmp_path, suite)


def test_judgment_duplicate_rank_rejected(tmp_path):
    path = tmp_path / 'review.csv'
    path.write_text('case_id,method,rank,chunk_id,relevant\n'
                    + f'SAM,lexical,1,{"a"*64},0\n'
                    + f'SAM,lexical,1,{"a"*64},1\n', encoding='utf-8')
    with pytest.raises(EvaluationError, match='중복'):
        read_judgments(path)


def test_cli_creates_report_and_review_once(tmp_path, monkeypatch, capsys):
    suite = data(tmp_path)
    bench_path = tmp_path / 'gold.json'
    bench_path.write_text(json.dumps(suite, ensure_ascii=False), encoding='utf-8')
    import importlib.util
    path = Path(__file__).resolve().parents[2] / 'scripts/evaluation/evaluate_filing_search.py'
    spec = importlib.util.spec_from_file_location('eval_cli_test', path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    output_dir = tmp_path / 'reports'
    review = tmp_path / 'review.csv'
    args = ['--benchmark', str(bench_path), '--data-dir', str(tmp_path),
            '--output-dir', str(output_dir), '--top-k', '3', '--review-out', str(review)]
    assert module.main(args) == 0
    assert (output_dir / 'evaluation.md').exists()
    assert (output_dir / 'evaluation.json').exists()
    assert review.exists()
    assert module.main(args) == 1  # 검토 CSV 자동 덮어쓰기 금지
    assert '평가 완료' in capsys.readouterr().out
    args = args[:-2]
    assert module.main(args) == 0


def test_label_scope_prevents_silent_full_recall_claim(tmp_path):
    suite = data(tmp_path)
    suite['label_scope'] = 'all_relevant'
    p = tmp_path / 'benchmark.json'
    p.write_text(json.dumps(suite, ensure_ascii=False), encoding='utf-8')
    with pytest.raises(EvaluationError, match='스키마'):
        load_benchmark(p)


def test_invalid_metrics_top_k_and_methods(tmp_path):
    suite = data(tmp_path)
    with pytest.raises(EvaluationError):
        evaluate_benchmark(tmp_path, suite, top_k=0)
    with pytest.raises(EvaluationError):
        evaluate_benchmark(tmp_path, suite, methods=())
    with pytest.raises(EvaluationError):
        evaluate_benchmark(tmp_path, suite, methods=('lexical', 'lexical'))


# 판정표 생성과 평가셋 반영 테스트

def test_pool_round_trip(tmp_path):
    suite = data(tmp_path)
    rows = build_pool(tmp_path, suite)
    assert len({(r["case_id"], r["chunk_id"]) for r in rows}) == len(rows)
    sheet = tmp_path / "pool.csv"
    write_pool(rows, sheet)
    with pytest.raises(FileExistsError):
        write_pool(rows, sheet)
    judged = read_pool(sheet)
    for row in judged:
        row["relevant"] = "1"
    result, report = apply_judgments(suite, judged, "테스트")
    assert len(result["cases"]) == len(suite["cases"]) and not report["unjudged"]
    evaluate_benchmark(tmp_path, result, top_k=3)


def test_unjudged_and_negative_cases_are_excluded(tmp_path):
    suite = data(tmp_path)
    rows = build_pool(tmp_path, suite)
    first, second = suite["cases"][0]["id"], suite["cases"][1]["id"]
    for row in rows:
        row["relevant"] = "" if row["case_id"] == first else "0" if row["case_id"] == second else "1"
    result, report = apply_judgments(suite, rows, "테스트")
    assert report["unjudged"] == [first] and report["no_positive"] == [second]
    assert len(result["cases"]) == len(suite["cases"]) - 2
    rows[0]["relevant"] = "yes"
    with pytest.raises(EvaluationError):
        apply_judgments(suite, rows, "테스트")


# 표본 검수표 추출과 일치율 계산 테스트

PATH = Path(__file__).resolve().parents[2] / "scripts" / "evaluation" / "sample_agreement.py"
spec = importlib.util.spec_from_file_location("sample_agreement", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def _rows():
    return [{"case_id": f"C{i % 5}", "chunk_id": str(i), "question": "질문", "text": "본문",
             "section_path": "절", "ai_label": "1" if i < 10 else "0", "basis": "AI 직접 판정"}
            for i in range(30)]


def test_sample_is_blind_and_balanced():
    sheet, key = module.draw_sample(_rows(), 5, seed=1)
    assert [k["ai_label"] for k in key].count("1") == 5 and len(sheet) == 10
    assert all("ai_label" not in row and row["human_label"] == "" for row in sheet)


def test_agreement_requires_all_labels_and_scores():
    sheet, key = module.draw_sample(_rows(), 5, seed=1)
    with pytest.raises(ValueError):
        module.agreement(sheet, key)
    answers = {k["sample_id"]: k["ai_label"] for k in key}
    for row in sheet:
        row["human_label"] = answers[row["sample_id"]]
    result = module.agreement(sheet, key)
    assert result["weighted"] == pytest.approx(1.0) and result["kappa"] == pytest.approx(1.0)
