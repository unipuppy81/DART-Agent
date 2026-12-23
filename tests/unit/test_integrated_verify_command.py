"""한 번에 실행하는 검증 명령이 인용 오류를 놓치지 않는지 검사."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


def load_verify():
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location('verify_test', root / 'tools' / 'verify_integrated_analysis.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_check_report_rejects_unsupported_claims(tmp_path):
    module = load_verify()
    file = tmp_path/'report.json'
    good = {
        'audit': {'all_supported':True, 'checked_claims':1, 'unsupported_claims':0},
        'claims':[{'verification':'verbatim_substring'}],
        'coverage':[{'status':'indexed'}, {'status':'indexed'}],
        'financial':{'answer':'검증된 숫자 결과'},
    }
    file.write_text(json.dumps(good), encoding='utf-8')
    module._check_report(file, require_both=True)
    good['audit']['unsupported_claims'] = 1
    file.write_text(json.dumps(good), encoding='utf-8')
    with pytest.raises(ValueError):
        module._check_report(file, require_both=True)


def test_check_report_requires_both_company_indexes(tmp_path):
    module = load_verify()
    file = tmp_path/'report.json'
    obj = {
        'audit':{'all_supported': True, 'unsupported_claims':0, 'checked_claims':0},
        'claims':[], 'coverage':[{'status':'indexed'}, {'status':'not_indexed'}],
        'financial':{'answer':'조회 완료'},
    }
    file.write_text(json.dumps(obj), encoding='utf-8')
    with pytest.raises(ValueError):
        module._check_report(file, require_both=True)
    module._check_report(file, require_both=False)
