"""전체 단위 테스트 + 실제 원문/재무 분석 검증 + 수집 미리보기.

실제 OpenDART 다운로드는 하지 않는다.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / 'data' / 'reports' / 'integrated_analysis' / 'evidence_upgrade.md'
AUDIT = REPORT.with_suffix('.json')
QUESTION = '삼성전자와 SK하이닉스의 2025년 연결 수익성, 재무건전성, 사업구조, 위험요인 종합 비교'


def main() -> int:
    steps = [
        ('[1/3] 전체 단위 테스트', [sys.executable, '-m', 'pytest', '-q', 'tests/unit']),
        ('[2/3] 실제 DB + 공시 근거 종합분석', [
            sys.executable, 'scripts/agent/run_integrated_analysis.py', QUESTION,
            '--search-method', 'hybrid', '--output', str(REPORT), '--json-output', str(AUDIT)]),
        ('[3/3] 추가 수집 대상 미리보기', [
            sys.executable, 'scripts/ingestion/run_filing_collection_batches.py',
            '--batches', '3', '--batch-size', '100']),
    ]
    for title, command in steps:
        print(title, flush=True)
        status = subprocess.run(command, cwd=ROOT, check=False)
        if status.returncode:
            print(f'검증 중단: {title}, 종료 코드 {status.returncode}', file=sys.stderr)
            return status.returncode
        if command[1].endswith('run_integrated_analysis.py'):
            result = json.loads(AUDIT.read_text(encoding='utf-8'))
            assert result['audit']['all_supported'], '원문 인용 근거 검증 실패'
            assert result['search_method'] == 'hybrid'
            assert len(result['financial']['report']['companies']) == 2
            for company in result['financial']['report']['companies']:
                if any(x['corp_code'] == company['corp_code'] and x['topic'] == 'business' for x in result['evidence']):
                    selected = [x for x in result['evidence'] if x['corp_code'] == company['corp_code'] and x['topic'] == 'business']
                    print('사업 근거 선택:', company['corp_name'], ' / '.join(x['section_path'] for x in selected))
            print('인용 감사:', result['audit']['checked_claims'], '건 / 이상 없음', flush=True)
    print('통합 검증 성공. 실제 다운로드는 실행하지 않았습니다.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
