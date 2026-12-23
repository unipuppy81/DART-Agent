"""품질 검토 CSV와 누락 진단기 간 연결 회귀 테스트."""
import importlib.util
from pathlib import Path
import pytest

CLI = Path(__file__).resolve().parents[2] / 'scripts/operations/diagnose_missing_financial_metrics.py'
spec = importlib.util.spec_from_file_location('diagnose_missing_financial_metrics_cli', CLI)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def make_row(action='REVIEW_WARNING', **overrides):
    return {'priority': 'P2', 'corp_code': '00123456', 'corp_name': '테스트',
            'year': '2025', 'reprt_code': '11011', 'fs_div': 'CFS',
            'action': action, 'issues': 'missing_metrics', **overrides}


def test_review_export_without_quality_status():
    rows = module.normalize_review_rows([make_row(), make_row('REVIEW_FAIL')])
    assert [row['quality_status'] for row in rows] == ['warning', 'fail']


def test_legacy_queue_with_quality_status():
    assert module.normalize_review_rows([make_row(quality_status='warning')])[0]['quality_status'] == 'warning'


def test_mismatch_rejected():
    with pytest.raises(module.DiagnosisInputError, match='불일치'):
        module.normalize_review_rows([make_row(quality_status='pass')])


def test_invalid_action_rejected():
    with pytest.raises(module.DiagnosisInputError, match='작업 상태'):
        module.normalize_review_rows([make_row(action='READY')])


def test_missing_required_field_rejected():
    row = make_row()
    del row['corp_code']
    with pytest.raises(module.DiagnosisInputError, match='corp_code'):
        module.normalize_review_rows([row])
