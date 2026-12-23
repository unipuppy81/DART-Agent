"""Read-only company coverage catalog: annual quality PASS, not metric completeness."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
try:
    from psycopg.rows import dict_row
except ImportError:  # Unit tests may use an in-memory fake connection.
    dict_row = None

AS_OF = '2026-12-21'
YEAR = 2025
PAGE_SIZE = 20

BASE = """
WITH companies AS (
 SELECT corp_code, MAX(corp_name) AS corp_name, MAX(stock_code) AS stock_code,
        BOOL_OR(fs_div = 'CFS' AND status = 'pass') AS cfs_pass,
        BOOL_OR(fs_div = 'OFS' AND status = 'pass') AS ofs_pass
 FROM dart.financial_quality
 WHERE as_of_date = %s AND bsns_year = %s AND reprt_code = '11011'
 GROUP BY corp_code
), coverage AS (
 SELECT *, CASE WHEN cfs_pass AND ofs_pass THEN 'full'
                WHEN cfs_pass OR ofs_pass THEN 'partial'
                ELSE 'unavailable' END AS category
 FROM companies
)
"""


def lookup_catalog(connection, *, search: str = '', category: str = 'all', page: int = 1) -> dict:
    """Read quality rows only. Parameterized filters; no SQL from request text."""
    if category not in {'all', 'full', 'partial', 'unavailable'}:
        raise ValueError('잘못된 상태 필터')
    if not 1 <= page <= 10000 or len(search) > 80:
        raise ValueError('검색 범위 오류')
    search = search.strip()
    term = '%' + search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
    where = "WHERE (%s = '' OR corp_name ILIKE %s ESCAPE '\\' OR stock_code ILIKE %s ESCAPE '\\' OR corp_code ILIKE %s ESCAPE '\\')"
    params = (AS_OF, YEAR, search, term, term, term)
    # Global counts stay fixed while searching; search result count is separate.
    with connection.cursor(row_factory=dict_row) as cur:
        cur.execute(BASE + "SELECT category, COUNT(*) AS n FROM coverage GROUP BY category", (AS_OF, YEAR))
        counts = {'full': 0, 'partial': 0, 'unavailable': 0}
        for row in cur.fetchall():
            counts[row['category']] = int(row['n'])
        cur.execute(BASE + f"SELECT COUNT(*) AS n FROM coverage {where} AND (%s = 'all' OR category = %s)", params + (category, category))
        # NOTE: where includes WHERE so AND is valid.
        total = int(cur.fetchone()['n'])
        cur.execute(BASE + f"""SELECT corp_code, corp_name, stock_code, cfs_pass, ofs_pass, category
                FROM coverage {where} AND (%s = 'all' OR category = %s)
                ORDER BY corp_name, stock_code, corp_code LIMIT %s OFFSET %s""",
                params + (category, category, PAGE_SIZE, (page - 1) * PAGE_SIZE))
        items = [dict(row) for row in cur.fetchall()]
    return {'as_of': AS_OF, 'year': YEAR, 'counts': counts, 'total_companies': sum(counts.values()),
            'matched': total, 'page': page, 'page_size': PAGE_SIZE, 'items': items}


def mount_catalog(app: FastAPI) -> None:
    if any(getattr(route, 'path', '') == '/api/v1/company-catalog' for route in app.routes):
        return

    @app.get('/api/v1/company-catalog')
    def company_catalog(search: str = Query(default='', max_length=80),
                        category: str = Query(default='all', pattern=r'^(all|full|partial|unavailable)$'),
                        page: int = Query(default=1, ge=1, le=10000)) -> dict:
        load_dotenv(dotenv_path=Path.cwd() / '.env')
        url = os.getenv('DART_DATABASE_URL', '').strip()
        if not url:
            raise HTTPException(status_code=503, detail='DART_DATABASE_URL 미설정')
        try:
            import psycopg
            with psycopg.connect(url, connect_timeout=8) as conn:
                conn.read_only = True
                return lookup_catalog(conn, search=search, category=category, page=page)
        except (psycopg.Error, OSError):
            raise HTTPException(status_code=503, detail='종목 현황 조회 실패. DB 연결을 확인하세요.') from None


CATALOG_CSS = r"""
<style id="dart-company-catalog-css">
#dart-catalog{font-family:system-ui,'Malgun Gothic',sans-serif;box-sizing:border-box;max-width:1080px;margin:22px auto 18px;padding:0 20px;color:#1c293b}
#dart-catalog *{box-sizing:border-box}
#dart-catalog .dc-wrap{background:#fff;border:1px solid #e1e7f0;border-radius:18px;padding:22px;box-shadow:0 4px 22px rgba(25,45,75,.05)}
#dart-catalog h2{font-size:20px;letter-spacing:-.4px;margin:0 0 6px;font-weight:750}
#dart-catalog .dc-caption{font-size:12px;color:#65748a;margin:0 0 17px;line-height:1.6}
#dart-catalog .dc-summary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
#dart-catalog .dc-count{background:#f5f8fc;border:1px solid #e7edf6;border-radius:12px;padding:15px 16px;text-align:left;cursor:pointer;color:#16263d}
#dart-catalog .dc-count[aria-pressed=true]{outline:2px solid #2563eb;outline-offset:-2px;background:#eff6ff}
#dart-catalog .dc-count strong{display:block;font-size:25px;margin-top:7px;font-variant-numeric:tabular-nums}
#dart-catalog .dc-count span{font-size:12px;color:#52637b}
#dart-catalog .dc-search{display:flex;gap:8px;margin:18px 0 12px;align-items:center}
#dart-catalog .dc-search input{font:inherit;font-size:14px;min-width:0;width:100%;flex:1;border-radius:9px;border:1px solid #cbd5e1;padding:11px 12px;color:#15243c;background:white}
#dart-catalog .dc-reset{background:white;color:#345;border:1px solid #cbd5e1;padding:10px 13px;border-radius:9px;cursor:pointer;white-space:nowrap}
#dart-catalog .dc-filters{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px}
#dart-catalog .dc-filter{border:1px solid #d8e0ec;background:#fff;color:#52637b;border-radius:20px;font-size:12px;padding:7px 12px;cursor:pointer}
#dart-catalog .dc-filter[aria-pressed=true]{background:#1e56aa;color:white;border-color:#1e56aa}
#dart-catalog .dc-meta{display:flex;justify-content:space-between;align-items:center;font-size:12px;color:#69778a;margin:9px 0}
#dart-catalog .dc-list{border:1px solid #e7ebf2;border-radius:12px;overflow:hidden;min-height:54px}
#dart-catalog .dc-item{display:flex;align-items:center;justify-content:space-between;gap:9px;padding:11px 13px;border-bottom:1px solid #eff1f5}
#dart-catalog .dc-item:last-child{border-bottom:0}
#dart-catalog .dc-name{font-size:13px;font-weight:650;overflow-wrap:anywhere}
#dart-catalog .dc-code{font-size:12px;color:#8a96a6;margin-left:7px;font-weight:400}
#dart-catalog .dc-right{display:flex;align-items:center;gap:7px;flex-shrink:0}
#dart-catalog .dc-pill{font-size:11px;padding:4px 7px;border-radius:6px;background:#eff3f8;color:#58677a}
#dart-catalog .dc-pill.ok{background:#e8f8ee;color:#197145}
#dart-catalog .dc-use{border:1px solid #c8d7ee;background:white;color:#2056a1;font-size:11px;padding:6px 9px;border-radius:8px;cursor:pointer}
#dart-catalog .dc-pager{display:flex;align-items:center;justify-content:center;gap:12px;margin-top:13px;font-size:12px;color:#607088}
#dart-catalog .dc-pager button{border:1px solid #d7dfeb;background:white;color:#244570;padding:7px 12px;border-radius:8px;cursor:pointer}
#dart-catalog button:disabled{opacity:.45;cursor:default}
@media(max-width:600px){#dart-catalog .dc-wrap{padding:15px}#dart-catalog .dc-summary{gap:5px}#dart-catalog .dc-count{padding:10px 8px}#dart-catalog .dc-count strong{font-size:19px}#dart-catalog .dc-count span{font-size:11px}#dart-catalog .dc-item{align-items:flex-start;flex-direction:column}#dart-catalog .dc-right{width:100%}}
</style>"""

CATALOG_HTML = r"""
<section id="dart-catalog" aria-label="재무분석 가능 종목 검색">
 <div class="dc-wrap">
  <h2>종목 분석 가능 현황</h2>
  <p class="dc-caption">2025년 사업보고서 · 2026-12-21 기업 목록 기준 · PASS 상태 기준. 특정 지표의 존재까지 보장하지는 않습니다.</p>
  <div class="dc-summary" id="dc-summary">
   <button class="dc-count" type="button" data-cat="full"><span>연결·별도 분석 가능</span><strong id="dc-full">—</strong></button>
   <button class="dc-count" type="button" data-cat="partial"><span>부분 분석 가능</span><strong id="dc-partial">—</strong></button>
   <button class="dc-count" type="button" data-cat="unavailable"><span>분석 불가</span><strong id="dc-unavailable">—</strong></button>
  </div>
  <div class="dc-search"><input id="dc-search" type="search" placeholder="기업명 또는 종목코드 검색 (예: 삼성전자, 005930)" maxlength="80" aria-label="종목 검색"><button type="button" class="dc-reset" id="dc-reset">초기화</button></div>
  <div class="dc-filters" id="dc-filters">
   <button class="dc-filter" type="button" data-cat="all" aria-pressed="true">전체</button>
   <button class="dc-filter" type="button" data-cat="full" aria-pressed="false">분석 가능</button>
   <button class="dc-filter" type="button" data-cat="partial" aria-pressed="false">부분 가능</button>
   <button class="dc-filter" type="button" data-cat="unavailable" aria-pressed="false">분석 불가</button>
  </div>
  <div class="dc-meta"><span id="dc-total" role="status">종목 현황 조회 중...</span><span>종목별 연결 / 별도 PASS 표시</span></div>
  <div class="dc-list" id="dc-list"></div>
  <div class="dc-pager"><button id="dc-prev" type="button">이전</button><span id="dc-page">1 / 1</span><button id="dc-next" type="button">다음</button></div>
 </div>
</section>"""

CATALOG_JS = r"""
<script id="dart-company-catalog-js">
(()=>{'use strict';
 const root=document.getElementById('dart-catalog');if(!root)return;
 const $=id=>document.getElementById(id);
 let category='all',page=1,matched=0,limit=20,seq=0,timer=null,controller=null;
 const formatter=new Intl.NumberFormat('ko-KR');
 const make=(tag,className,value)=>{const el=document.createElement(tag);el.className=className;if(value!=null)el.textContent=value;return el};
 function choose(cat){category=cat;page=1;root.querySelectorAll('[data-cat]').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.cat===cat)));load()}
 function display(data){
   for(const key of ['full','partial','unavailable'])$('dc-'+key).textContent=formatter.format(data.counts[key]);
   $('dc-total').textContent=`검색 결과 ${formatter.format(data.matched)}개 / 전체 ${formatter.format(data.total_companies)}개`;
   const pages=Math.max(1,Math.ceil(data.matched/limit));$('dc-page').textContent=`${page} / ${pages}`;
   $('dc-prev').disabled=page<=1;$('dc-next').disabled=page>=pages;
   const list=$('dc-list');list.replaceChildren();
   if(!data.items.length){list.append(make('div','dc-item','검색 결과가 없습니다.'));return}
   for(const item of data.items){
      const row=make('div','dc-item');const left=make('div','dc-name',item.corp_name);
      left.append(make('span','dc-code',item.stock_code||item.corp_code));
      const right=make('div','dc-right');
      for(const [label,pass] of [['연결',item.cfs_pass],['별도',item.ofs_pass]]){const p=make('span','dc-pill'+(pass?' ok':''),label+' '+(pass?'PASS':'불가'));right.append(p)}
      if(item.cfs_pass||item.ofs_pass){const btn=make('button','dc-use','질문에 넣기');btn.type='button';btn.addEventListener('click',()=>{
          const q=document.querySelector('#q, #question, textarea[placeholder*="질문"], input[placeholder*="질문"]');
          const basis=item.cfs_pass?'연결':'별도';const question=`${item.corp_name} 2025년 ${basis} 매출액`;
          if(q){q.value=question;q.dispatchEvent(new Event('input',{bubbles:true}));q.focus();q.scrollIntoView({behavior:'smooth',block:'center'})}
          else if(navigator.clipboard?.writeText){navigator.clipboard.writeText(question);btn.textContent='복사됨'}
       });right.append(btn)}
      row.append(left,right);list.append(row)
   }
 }
 async function load(){const current=++seq;if(controller)controller.abort();controller=new AbortController();$('dc-total').textContent='조회 중...';
    const qs=new URLSearchParams({search:$('dc-search').value.trim(),category,page:String(page)});
    try{const response=await fetch('/api/v1/company-catalog?'+qs,{signal:controller.signal,cache:'no-store'});
       const data=await response.json();if(current!==seq)return;if(!response.ok)throw new Error(data.detail||'조회 실패');
       matched=data.matched;limit=data.page_size;display(data);
    }catch(err){if(err.name==='AbortError'||current!==seq)return;$('dc-total').textContent='종목 현황을 불러오지 못했습니다: '+err.message;$('dc-list').replaceChildren()}
 }
 root.querySelectorAll('[data-cat]').forEach(b=>b.addEventListener('click',()=>choose(b.dataset.cat)));
 $('dc-search').addEventListener('input',()=>{clearTimeout(timer);timer=setTimeout(()=>{page=1;load()},250)});
 $('dc-reset').addEventListener('click',()=>{$('dc-search').value='';choose('all')});
 $('dc-prev').addEventListener('click',()=>{if(page>1){page--;load()}});
 $('dc-next').addEventListener('click',()=>{if(page*limit<matched){page++;load()}});
 load();
})();
</script>"""


def inject_catalog(page: str) -> str:
    """Decorate whichever existing web UI is present without replacing its chat JS."""
    if 'id="dart-catalog"' in page:
        return page
    if '</body>' not in page.lower():
        raise ValueError('웹 페이지에 </body> 태그가 없습니다.')
    import re
    result = re.sub(r'(<body\b[^>]*>)', lambda m: m.group(1) + CATALOG_HTML, page, count=1, flags=re.I)
    if result == page:
        raise ValueError('웹 페이지에 <body> 태그가 없습니다.')
    result = re.sub(r'</head>', lambda m: CATALOG_CSS + m.group(0), result, count=1, flags=re.I)
    result = re.sub(r'</body>', lambda m: CATALOG_JS + m.group(0), result, count=1, flags=re.I)
    from dart_agent.agent.catalog_toggle import make_collapsible
    return make_collapsible(result)
