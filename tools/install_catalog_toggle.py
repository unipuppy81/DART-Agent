"""Make the existing catalog an opt-in, collapsible help panel.

Only changes catalog markup and the existing injection function; leaves chat and DB alone.
"""
from __future__ import annotations

import ast
import re
import shutil
from pathlib import Path

from dart_agent.agent.catalog_toggle import make_collapsible

def install(root: Path) -> str:
    module = root / 'src/dart_agent/agent/company_catalog_web.py'
    if not module.is_file():
        raise FileNotFoundError(f'종목 현황판 설치 파일이 없습니다: {module}')
    original = module.read_text(encoding='utf-8')
    if 'def inject_catalog(' not in original:
        raise ValueError('종목 현황판 버전이 호환되지 않습니다. 파일을 변경하지 않았습니다.')
    html = root / 'apps/web/index.html'
    old_html = html.read_text(encoding='utf-8') if html.is_file() else None
    # In inline-HTML mode, catalog is inserted dynamically by inject_catalog.
    # Wrap the injection at the return boundary, not any unrelated page code.
    modified = original
    if 'from dart_agent.agent.catalog_toggle import make_collapsible' not in modified:
        anchor = '    return result\n'
        at = modified.find('def inject_catalog(')
        loc = modified.find(anchor, at)
        if loc == -1:
            raise ValueError('종목 현황판 주입 함수가 호환되지 않습니다. 변경하지 않았습니다.')
        modified = modified[:loc] + ('    from dart_agent.agent.catalog_toggle import make_collapsible\n'
                                      '    return make_collapsible(result)\n') + modified[loc+len(anchor):]
    ast.parse(modified)
    revised_html = make_collapsible(old_html) if old_html is not None and 'id="dart-catalog"' in old_html else old_html
    # In external-HTML mode, existing page already contains a static catalog.
    # An external page without a catalog is an installation issue; don't guess.
    api = root / 'apps/api/financial_app.py'
    if old_html is not None and api.is_file() and 'PAGE.read_text(' in api.read_text(encoding='utf-8') and 'id="dart-catalog"' not in old_html:
        raise ValueError('기존 HTML에 종목 현황판이 없습니다. 변경하지 않았습니다.')
    changes = []
    if modified != original:
        changes.append((module, original, modified))
    if old_html is not None and revised_html != old_html:
        changes.append((html, old_html, revised_html))
    for path, old, new in changes:
        backup = path.with_name(path.name + '.bak_catalog_toggle')
        if not backup.exists():
            shutil.copy2(path, backup)
        path.write_text(new, encoding='utf-8')
    return ('종목 현황판 접기/펼치기 적용 완료' if changes else '이미 적용되어 있습니다.')


if __name__ == '__main__':
    print(install(Path(__file__).resolve().parents[1]))
