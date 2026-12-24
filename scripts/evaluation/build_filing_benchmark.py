"""DART-Agent: 2025년 공시에서 다기업 RAG 평가 후보 생성 및 승인본 내보내기.

Usage:
 python build_filing_benchmark.py --data-dir data --out-dir data/archive/generated
 # generated/candidates.csv에서 approved를 1로 수정하고 질문/정답 확인
 python build_filing_benchmark.py --approve-csv data/archive/generated/candidates.csv --out-dir data/archive/generated
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

FIELDS = ['id','corp_name','corp_code','stock_code','rcept_no','year','topic','question',
          'file_name','paragraph_no','anchor','section_path','evidence_text','approved','review_note']
RULES = [
 ('business','주요 제품과 사업부문',r'주요 제품|주력 제품|주요제품|사업부문|주요 사업|제품 및 서비스'),
 ('business','원재료 및 공급망',r'원재료|원료 및 재료|주요 원재료|공급업체|원재료의'),
 ('business','생산시설 및 생산능력',r'생산능력|생산시설|생산설비|생산기지|주요 사업장'),
 ('business','연구개발 활동',r'연구개발|연구 개발|R&D|연구소'),
 ('risk','시장위험 관리',r'시장위험|환율변동|외환위험|환위험|금리위험'),
 ('risk','신용위험 및 유동성위험',r'신용위험|유동성위험|유동성 위험'),
]

def clean(s): return re.sub(r'\s+', ' ', str(s or '')).strip()

def generate(data_dir: Path, out_dir: Path, companies: int, questions: int, year: int):
    manifests = []
    for path in sorted((data_dir/'manifests'/'disclosure_documents').glob('*.json')):
        try:
            m = json.loads(path.read_text(encoding='utf-8-sig'))
            if (m.get('year') == year and m.get('corp_code') and m.get('stock_code')
                and m.get('corp_name') and m.get('rcept_no') and m.get('source_sha256')):
                manifests.append(m)
        except (OSError, ValueError, UnicodeError): pass
    by_corp = defaultdict(list)
    for m in manifests: by_corp[m['corp_code']].append(m)
    # 접수번호가 더 큰 공시를 우선 사용하되 실제 공시 종류/정정 여부는 검토자가 확인.
    choices = [max(v,key=lambda m:m['rcept_no']) for v in by_corp.values()]
    choices.sort(key=lambda m: hashlib.sha256(m['corp_code'].encode()).hexdigest())
    candidates = []
    per_company = max(1, (questions + companies - 1)//companies)
    for m in choices:
        if len({r['corp_code'] for r in candidates}) >= companies: break
        index = data_dir/'curated'/'disclosure_chunks'/m['rcept_no']/(m['source_sha256']+'.jsonl')
        try:
            rows = [json.loads(s) for s in index.read_text(encoding='utf-8').splitlines() if s]
        except (OSError, ValueError, UnicodeError): continue
        found=[]
        used=set()
        for topic, subject, pattern in RULES:
            for row in rows:
                txt=clean(row.get('text'))
                if len(txt)<100 or len(txt)>950 or not re.search(pattern,txt,re.I): continue
                key=(row.get('file_name'),row.get('paragraph_no'))
                if key in used: continue
                # 반복 제목/목차/숫자만 있는 문단은 배제. 의미 검증은 사람에게 맡긴다.
                if len(re.findall(r'[가-힣]{2,}',txt)) < 8: continue
                match=re.search(pattern,txt,re.I)
                anchor=txt[max(0,match.start()-10):match.start()+45].strip()
                if len(anchor)<4: continue
                question=f"{m['corp_name']} {year}년 {subject}에 대해 공시에서 설명한 내용은?"
                found.append((topic,subject,question,row,anchor))
                used.add(key)
                break
        if len(found)<2: continue
        for topic,subject,question,row,anchor in found[:per_company]:
            if len(candidates)>=questions: break
            candidates.append(dict(id=f"AUTO-{len(candidates)+1:04d}",corp_name=m['corp_name'],
                corp_code=m['corp_code'],stock_code=m['stock_code'],rcept_no=m['rcept_no'],
                year=year,topic=topic,question=question,file_name=row['file_name'],
                paragraph_no=row['paragraph_no'],anchor=anchor,section_path=clean(row.get('section_path')),
                evidence_text=clean(row.get('text')),approved='',review_note='후보: 질문에 대한 직접 답변 여부 및 공시 종류 확인 필요'))
        if len(candidates)>=questions: break
    out_dir.mkdir(parents=True,exist_ok=True)
    dest=out_dir/'candidates.csv'
    if dest.exists(): raise SystemExit(f'기존 파일 보호: {dest} (별도 출력 디렉터리 지정)')
    with dest.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=FIELDS);w.writeheader();w.writerows(candidates)
    print(f'후보 {len(candidates)}문항 / {len({r["corp_code"] for r in candidates})}개 기업 / 파일: {dest}')
    if len(candidates)<questions: print('주의: 목표 문항 수 미달. 실제 색인/필터 조건에 따라 발생할 수 있습니다.')
    print('approved 열에 1을 표시한 후보만 승인본으로 변환하세요. 질문과 anchor를 원문과 대조하세요.')

def approve(csv_path:Path,out_dir:Path):
    with csv_path.open('r',encoding='utf-8-sig',newline='') as f: rows=list(csv.DictReader(f))
    cases=[]
    for row in rows:
        if clean(row.get('approved'))!='1':continue
        if not all(clean(row.get(k)) for k in ['id','question','corp_code','stock_code','rcept_no','year','topic','file_name','paragraph_no','anchor']):
            raise SystemExit('승인 문항에 필수 정보가 없습니다: '+str(row.get('id')))
        cases.append({'id':row['id'],'question':row['question'],'corp_code':row['corp_code'],
                      'stock_code':row['stock_code'],'rcept_no':row['rcept_no'],'year':int(row['year']),
                      'topic':row['topic'],'positives':[{'file_name':row['file_name'],
                      'paragraph_no':int(row['paragraph_no']),'anchor':row['anchor']}],
                      'cohort':'human_reviewed_candidate'})
    if not cases: raise SystemExit('승인된 문항이 없습니다. candidates.csv의 approved에 1을 입력하세요.')
    out_dir.mkdir(parents=True,exist_ok=True)
    dest=out_dir/'filing_search_multicompany.json'
    if dest.exists():raise SystemExit(f'기존 파일 보호: {dest}')
    suite={'schema_version':1,'name':'다기업 공시 검색 평가: 승인된 질문/근거 후보',
           'label_scope':'known_positives_only',
           'label_source':'candidates.csv에서 사람이 승인한 문항과 원문 앵커. 전체 관련 문단의 전수 판정 아님.',
           'cases':cases}
    dest.write_text(json.dumps(suite,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(f'승인 {len(cases)}문항 / {len({c["corp_code"] for c in cases})}개 기업 / {dest}')

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--data-dir',type=Path,default=Path('data'))
    p.add_argument('--out-dir',type=Path,default=Path('data/archive/generated'))
    p.add_argument('--companies',type=int,default=40)
    p.add_argument('--questions',type=int,default=100)
    p.add_argument('--year',type=int,default=2025)
    p.add_argument('--approve-csv',type=Path)
    a=p.parse_args()
    if a.approve_csv:approve(a.approve_csv,a.out_dir)
    else:generate(a.data_dir,a.out_dir,a.companies,a.questions,a.year)
