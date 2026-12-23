"""기존 DART 웹 채팅을 보존하며 분석 Agent 옵션만 추가하는 로컬 패치."""
from __future__ import annotations
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "apps/api/financial_app.py"
WEB = ROOT / "apps/web/index.html"


def replace_once(text: str, old: str, new: str, target: Path) -> str:
    if new in text:
        return text
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"호환되는 삽입 위치를 찾지 못했습니다: {target.name} ({count})")
    return text.replace(old, new, 1)


def patch_api(source: str) -> str:
    if "return run_analysis_agent(repository, body.question" in source and "result = run_analysis_agent(repository, expanded" in source:
        return source
    if "run_analysis_agent" not in source:
        marker = "from dart_agent.agent.postgres_financial import PostgresFinancialRepository"
        source = replace_once(source, marker, marker + "\nfrom dart_agent.agent.analysis_orchestrator import run_analysis_agent", API)
    source = replace_once(source, 'Literal["local", "rules"]', 'Literal["local", "rules", "analysis"]', API)
    # 기존 단일 질문 API는 유지하며 분석 모드만 추가한다.
    source = replace_once(source, '            if body.mode == "local":\n                return answer_with_local_llm(repository, body.question,',
        '            if body.mode == "analysis":\n'
        '                return run_analysis_agent(repository, body.question, as_of=body.as_of,\n'
        '                                          default_year=body.default_year, use_llm=True)\n'
        '            if body.mode == "local":\n                return answer_with_local_llm(repository, body.question,', API)
    # financial_chat 역시 동일한 분기. 결과는 채팅 렌더링 가능 JSON.
    anchor = '            if body.mode == "local":\n                result = answer_with_local_llm(repository, expanded,'
    expansion = ('            if body.mode == "analysis":\n'
                 '                result = run_analysis_agent(repository, expanded, as_of=body.as_of,\n'
                 '                                            default_year=body.default_year, use_llm=True)\n'
                 '                # 분석 결과에는 확정된 기업·연도·재무기준이 있으나 기본 문맥 객체와\n'
                 '                # 다른 구조이므로 기존 문맥을 변경하지 않는다.\n'
                 '                return {**result, "session_id": body.session_id,\n'
                 '                        "resolved_question": expanded, "context_applied": expanded != body.question.strip()}\n'
                 '            if body.mode == "local":\n                result = answer_with_local_llm(repository, expanded,')
    source = replace_once(source, anchor, expansion, API)
    return source


def patch_html(source: str) -> str:
    if 'value="analysis"' in source:
        return source
    marker = '<option value="rules">규칙 기반</option>'
    return replace_once(source, marker, marker + '<option value="analysis">재무분석 Agent</option>', WEB)


def main() -> int:
    if not API.is_file() or not WEB.is_file():
        print("웹 채팅 파일이 없습니다. 기존 웹 채팅 패치 적용 여부를 확인하세요.", file=sys.stderr)
        return 1
    try:
        api_old = API.read_text(encoding="utf-8")
        web_old = WEB.read_text(encoding="utf-8")
        api_new = patch_api(api_old)
        web_new = patch_html(web_old)
        compile(api_new, str(API), "exec")
    except (RuntimeError, SyntaxError, UnicodeError) as exc:
        print(f"호환성 검사 실패: {exc}", file=sys.stderr)
        return 1
    if api_new != api_old:
        API.with_suffix('.py.bak_analysis_agent').write_text(api_old, encoding="utf-8")
        API.write_text(api_new, encoding="utf-8")
    if web_new != web_old:
        WEB.with_suffix('.html.bak_analysis_agent').write_text(web_old, encoding="utf-8")
        WEB.write_text(web_new, encoding="utf-8")
    print("재무분석 Agent 웹 채팅 연결 완료 (기존 기능 보존)")
    return 0


if __name__ == '__main__':
    sys.exit(main())
