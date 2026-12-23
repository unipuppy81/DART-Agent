"""기존 FastAPI/웹 UI의 작은 고정 지점만 수정하고 백업. 반복 실행은 무변경."""
from __future__ import annotations

from pathlib import Path


def _edit(path: Path, *, old: str, new: str) -> str:
    content = path.read_text(encoding="utf-8")
    if new in content:
        return "already"
    if content.count(old) != 1:
        raise ValueError(f"{path}: 예상한 웹 코드가 아닙니다. 덮어쓰지 않았습니다.")
    backup = path.with_name(path.name + ".bak_filing_rag")
    if not backup.exists():
        backup.write_text(content, encoding="utf-8")
    path.write_text(content.replace(old, new), encoding="utf-8")
    return "updated"


def install(root: Path) -> str:
    api = root / "apps" / "api" / "financial_app.py"
    web = root / "apps" / "web" / "index.html"
    original_api = api.read_text(encoding="utf-8")
    original_web = web.read_text(encoding="utf-8")
    api_old = 'mount_catalog(app)'
    api_new = '''mount_catalog(app)

# 공시 본문 근거 검색 (재무 수치와 별도의 색인)
from dart_agent.disclosures.filing_web import mount_filing_search
mount_filing_search(app)'''
    web_old = '<option value="analysis">재무분석 Agent</option>'
    web_new = '<option value="analysis">재무분석 Agent</option><option value="filing">공시 원문 검색</option>'
    js_old = "const response = await fetch('/api/v1/financial-chat', {"
    js_new = "const response = await fetch(mode.value === 'filing' ? '/api/v1/filing-search' : '/api/v1/financial-chat', {"
    # 세 위치 모두 변환 가능한지 선검사해 중간 설치를 피한다.
    for content, old, new, target in [(original_api, api_old, api_new, "API"),
                                      (original_web, web_old, web_new, "UI"),
                                      (original_web, js_old, js_new, "JS")]:
        if new not in content and content.count(old) != 1:
            raise ValueError(f"{target}의 기존 코드 구조가 예상과 다릅니다. 변경하지 않았습니다.")
    _edit(api, old=api_old, new=api_new)
    _edit(web, old=web_old, new=web_new)
    _edit(web, old=js_old, new=js_new)
    return "공시 원문 검색 모드 설치 완료 (기존 금융 분석 API 보존)"


if __name__ == "__main__":
    print(install(Path(__file__).resolve().parents[1]))
