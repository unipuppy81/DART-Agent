"""Install read-only company catalog for both external-HTML and inline-HTML web apps.

Does not overwrite existing chat logic; validates before writes and makes backups.
"""
from __future__ import annotations

import ast
import shutil
from pathlib import Path

MARKER = '# DART_COMPANY_CATALOG_EXTENSION'
API_SNIPPET = '''\n\n# DART_COMPANY_CATALOG_EXTENSION\nfrom dart_agent.agent.company_catalog_web import mount_catalog\nmount_catalog(app)\n'''
INLINE_SNIPPET = '''\n\n# DART_COMPANY_CATALOG_EXTENSION\nfrom dart_agent.agent.company_catalog_web import inject_catalog, mount_catalog\n_PAGE = inject_catalog(_PAGE)\nmount_catalog(app)\n'''


def install(root: Path) -> str:
    api = root / 'apps' / 'api' / 'financial_app.py'
    html = root / 'apps' / 'web' / 'index.html'
    if not api.is_file():
        raise FileNotFoundError(f'웹 앱을 찾지 못했습니다: {api}')
    original = api.read_text(encoding='utf-8')
    # The production chat app serves a dedicated HTML file; legacy prototypes use _PAGE.
    external = html.is_file() and 'PAGE.read_text(' in original
    if MARKER in original:
        if not external or 'id="dart-catalog"' in html.read_text(encoding='utf-8'):
            return '이미 설치되어 있습니다. 추가 수정하지 않았습니다.'
        raise ValueError('API에 기존 종목 현황 코드가 있지만 화면이 누락됐습니다. 변경하지 않았습니다.')
    try:
        tree = ast.parse(original)
        valid_app = any(isinstance(node, (ast.Assign, ast.AnnAssign)) and
            any(isinstance(target, ast.Name) and target.id == 'app' for target in (node.targets if isinstance(node, ast.Assign) else [node.target]))
            for node in tree.body)
        if not valid_app:
            raise ValueError('FastAPI 앱 변수(app)를 찾지 못했습니다.')
        if external:
            from dart_agent.agent.company_catalog_web import inject_catalog
            previous_html = html.read_text(encoding='utf-8')
            updated_html = inject_catalog(previous_html)
            snippet = API_SNIPPET
        elif '_PAGE' in original:
            updated_html = None
            snippet = INLINE_SNIPPET
        else:
            raise ValueError('외부 HTML 또는 _PAGE를 사용하는 웹 앱이 아닙니다.')
        updated_api = original + snippet
        ast.parse(updated_api)
    except (SyntaxError, UnicodeError) as exc:
        raise ValueError('웹 파일 문법 또는 인코딩 확인 실패') from exc

    # Back up first; apply only validated changes. Re-running is idempotent.
    backup_api = api.with_suffix('.py.bak_company_catalog')
    if not backup_api.exists():
        shutil.copy2(api, backup_api)
    if updated_html is not None and updated_html != previous_html:
        backup_html = html.with_suffix('.html.bak_company_catalog')
        if not backup_html.exists():
            shutil.copy2(html, backup_html)
        html.write_text(updated_html, encoding='utf-8')
    api.write_text(updated_api, encoding='utf-8')
    return '종목 현황판 설치 완료 (기존 웹 채팅 보존)'


if __name__ == '__main__':
    print(install(Path(__file__).resolve().parents[1]))
