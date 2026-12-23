"""Pure HTML adapter for the catalog help button."""
from __future__ import annotations
import re

TOGGLE_MARKER = 'id="dc-help-toggle"'
TOGGLE_BUTTON = '''<button type="button" id="dc-help-toggle" aria-controls="dart-catalog" aria-expanded="false" title="종목별 재무분석 가능 여부 검색">?<span>종목 검색</span></button>'''
TOGGLE_STYLE = '''<style id="dc-help-toggle-style">
#dc-help-toggle{position:fixed;top:16px;right:20px;z-index:1010;display:flex;align-items:center;gap:7px;border:1px solid #cbd5e1;border-radius:22px;background:#fff;color:#1e3a5f;box-shadow:0 3px 12px #172e4b20;padding:8px 13px;cursor:pointer;font:600 15px system-ui,'Malgun Gothic',sans-serif}
#dc-help-toggle:hover,#dc-help-toggle[aria-expanded="true"]{background:#eff6ff;border-color:#7da7ea}
#dc-help-toggle span{font-size:12px}
#dart-catalog[hidden]{display:none!important}
@media(max-width:540px){#dc-help-toggle{top:10px;right:10px;padding:7px 10px}}
</style>'''
TOGGLE_SCRIPT = '''<script id="dc-help-toggle-script">
(()=>{'use strict';
 const btn=document.getElementById('dc-help-toggle');
 const panel=document.getElementById('dart-catalog');
 if(!btn||!panel)return;
 btn.addEventListener('click',()=>{
   const opened=panel.hidden;
   panel.hidden=!opened;
   btn.setAttribute('aria-expanded',String(opened));
   btn.title=opened?'종목 검색 닫기':'종목별 재무분석 가능 여부 검색';
   if(opened){panel.dispatchEvent(new Event('dart-catalog-open'));panel.scrollIntoView({behavior:'smooth',block:'start'});}
 });
})();
</script>'''


def make_collapsible(page: str) -> str:
    """Adapt an existing catalog. Safe to run repeatedly."""
    if TOGGLE_MARKER in page:
        return page
    section = re.search(r'<section\s+id=["\']dart-catalog["\'][^>]*>', page, re.I)
    if not section or not re.search(r'</body\s*>', page, re.I):
        raise ValueError('종목 현황판 또는 HTML 본문을 찾지 못했습니다. 기존 파일을 보존했습니다.')
    tag = section.group(0)
    if not re.search(r'\bhidden(?:\s|>|=)', tag, re.I):
        tag = tag[:-1] + ' hidden>'
    page = page[:section.start()] + TOGGLE_BUTTON + '\n' + tag + page[section.end():]
    # The existing catalog JS fetches on page load. Load only when user opens it.
    page, _ = re.subn(r'\bload\(\);\s*\}\)\(\);',
                      "root.addEventListener('dart-catalog-open',()=>load());\n})();", page, count=1)
    page = re.sub(r'</head\s*>', lambda m: TOGGLE_STYLE + '\n' + m.group(0), page, count=1, flags=re.I)
    page = re.sub(r'</body\s*>', lambda m: TOGGLE_SCRIPT + '\n' + m.group(0), page, count=1, flags=re.I)
    return page

