"""기존 UI/서버를 통째로 교체하지 않고 종합 분석 기능만 안전하게 설치."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


API_MARKER = "mount_integrated_analysis(app)"
WEB_MARKER = '<option value="integrated">종합 분석 Agent</option>'
ENDPOINT_MARKER = "'/api/v1/integrated-analysis'"

API_OLD = "mount_filing_search(app)"
API_NEW = '''mount_filing_search(app)

# PASS 재무지표 + 동일 사업보고서 근거 결합 분석
from dart_agent.agent.integrated_analysis_web import mount_integrated_analysis
mount_integrated_analysis(app)'''
WEB_OLD = '<option value="filing">공시 원문 검색</option>'
WEB_NEW = WEB_OLD + WEB_MARKER
JS_OLD = "mode.value === 'filing' ? '/api/v1/filing-search' : '/api/v1/financial-chat'"
JS_NEW = "mode.value === 'integrated' ? '/api/v1/integrated-analysis' : (" + JS_OLD + ")"


def _replace_if_missing(content: str, old: str, new: str, label: str) -> str:
    if new in content:
        return content
    if content.count(old) != 1:
        raise ValueError(f"{label}: 기존 웹 코드의 설치 지점이 일치하지 않습니다. 파일을 수정하지 않았습니다.")
    return content.replace(old, new, 1)


def _write_atomic(path: Path, content: str) -> None:
    temp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent,
                                         prefix=".integrated_", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(content)
        os.replace(temp, path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def install(root: Path) -> str:
    api = root / "apps" / "api" / "financial_app.py"
    web = root / "apps" / "web" / "index.html"
    api_before = api.read_text(encoding="utf-8")
    web_before = web.read_text(encoding="utf-8")

    # 둘 다 변경 가능할 때만 백업 및 수정한다. RAG 설치 후 실행해야 한다.
    api_after = _replace_if_missing(api_before, API_OLD, API_NEW, "API")
    web_after = _replace_if_missing(web_before, WEB_OLD, WEB_NEW, "화면 모드")
    web_after = _replace_if_missing(web_after, JS_OLD, JS_NEW, "화면 API")

    if api_after == api_before and web_after == web_before:
        return "종합 분석 Agent 설치 상태 확인: 이미 적용됨"
    backup_dir = root / "data" / "backups" / "integrated_analysis"
    backup_dir.mkdir(parents=True, exist_ok=True)
    for path, before in ((api, api_before), (web, web_before)):
        if path == api and api_after == api_before:
            continue
        if path == web and web_after == web_before:
            continue
        backup = backup_dir / ("financial_app.py" if path == api else "index.html")
        if not backup.exists():
            _write_atomic(backup, before)
    try:
        if api_after != api_before:
            _write_atomic(api, api_after)
        if web_after != web_before:
            _write_atomic(web, web_after)
    except OSError:
        # 한 파일만 적용된 상태를 방지한다. 원본은 data/backups에 보존된다.
        if api_after != api_before:
            _write_atomic(api, api_before)
        if web_after != web_before:
            _write_atomic(web, web_before)
        raise
    return "종합 분석 Agent CLI·웹 연결 설치 완료 (기존 웹 채팅·검색 유지)"


if __name__ == "__main__":
    print(install(Path(__file__).resolve().parents[1]))
