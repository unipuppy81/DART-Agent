"""기존 Ollama 로직을 보존하면서 명시적 재무질문 빠른 경로만 추가."""
from __future__ import annotations
import ast
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / 'src/dart_agent/agent/local_llm_financial.py'
MARKER = '    # Local explicit-metric fast path: validated deterministic query.\n'
ANCHOR = '''    try:
        base = datetime.strptime(as_of, "%Y%m%d").date()
'''
INSERT = '''    # Local explicit-metric fast path: validated deterministic query.
    # 원본 질문에 지표가 명시된 경우 추측이 필요 없으므로 Ollama 호출을 생략한다.
    # 의도적으로 주입한 transport나 model은 기존 테스트/호출 동작을 유지한다.
    if transport_post is None and transport_get is None and model is None:
        from dart_agent.agent.financial_query import ALIASES
        if any(alias in question for alias in ALIASES):
            result = answer_question(repository, question, as_of=as_of,
                                     default_year=default_year)
            result["interpreter"] = "deterministic_fast_path"
            return result
'''


def transform(source: str) -> str:
    if MARKER in source:
        return source
    func = source.find('def answer_with_local_llm(')
    if func < 0:
        raise ValueError('answer_with_local_llm 함수를 찾을 수 없습니다.')
    anchor = source.find(ANCHOR, func)
    if anchor < 0:
        raise ValueError('예상한 함수 구조가 아닙니다. 원본 파일을 수정하지 않았습니다.')
    result = source[:anchor] + INSERT + source[anchor:]
    ast.parse(result)
    return result


def main() -> int:
    if not TARGET.is_file():
        print(f'대상 파일 없음: {TARGET}', file=sys.stderr)
        return 1
    original = TARGET.read_text(encoding='utf-8')
    try:
        changed = transform(original)
    except (ValueError, SyntaxError) as error:
        print(f'적용 실패: {error}', file=sys.stderr)
        return 1
    if changed == original:
        print('이미 적용됨. 변경하지 않았습니다.')
        return 0
    backup = TARGET.with_suffix('.py.bak_local_question_fix')
    if not backup.exists():
        shutil.copy2(TARGET, backup)
    TARGET.write_text(changed, encoding='utf-8')
    print(f'수정 완료: {TARGET.relative_to(ROOT)}')
    print(f'원본 백업: {backup.relative_to(ROOT)}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
