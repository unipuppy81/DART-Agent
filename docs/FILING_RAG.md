# OpenDART 사업보고서 원문 근거 검색

## 범위 및 안전 원칙

- 공식 원문 API: `GET https://opendart.fss.or.kr/api/document.xml` (`crtfc_key`, `rcept_no`), ZIP 바이너리.
- **재무제표는 기존 4,366건의 PASS 조회 규칙을 유지**한다. 원문 RAG는 별도 색인이며 PASS 품질 인증을 의미하지 않는다.
- DB의 PASS 사업보고서 접수번호만 수집 대상으로 사용한다. 재무 데이터베이스 스키마·행·승인 정책을 수정하지 않는다.
- 한 번에 최대 3개 종목만 요청한다. 재실행은 기존 색인 재사용, `--refresh`로 새 원문 SHA 버전 보존.
- ZIP 경로·압축 폭탄·원본 파일 크기와 API 오류 상태를 확인한다. 스크립트/스타일/표 영역을 제외한다.
- 검색은 **본문 단락의 키워드 검색**이다. 임베딩·LLM 요약·위험등급 추론·정정공시 자동 선택은 아직 지원하지 않는다.
- 문단마다 접수번호, 출처 URL, 원본/색인 해시, 파일명, 섹션 제목, 문단 번호를 기록한다.
- 원문 재배포·공개 서비스로 확장하기 전에 제공사 이용 조건을 검토한다. 현재 로컬 개발 전용.

## 적용

1. ZIP의 모든 경로를 프로젝트 루트 `C:\Projects\DART-Agent`에 복사한다. `README` 등의 루트 파일 덮어쓰기는 없다.
2. 실행 중인 웹 서버를 `Ctrl+C`로 종료하고 **기존 VS Code PowerShell 터미널 하나에서** 순서대로 실행한다.

```powershell
python tools/install_filing_rag.py
python -m pytest -q tests/unit
```

3. API 연결 없이 확인할 대상 접수번호를 먼저 출력한다.

```powershell
python scripts/ingestion/collect_filing_documents.py --stock-codes 005930 000660 --year 2025 --dry-run
```

4. `.env` 또는 현재 터미널의 `OPENDART_API_KEY`가 있으면 **두 기업의 원문만 수집**한다.

```powershell
python scripts/ingestion/collect_filing_documents.py --stock-codes 005930 000660 --year 2025
```

5. 원문 근거 검색 (DB/API 연결 없이 로컬 색인 검색):

```powershell
python scripts/agent/search_filing_documents.py "삼성전자 2025년 주요 제품과 사업 내용은?" --top-k 3
python scripts/agent/serve_financial_chat.py
```

웹에서 질문 해석 모드를 **공시 원문 검색**으로 선택한다. 같은 질문을 입력하면 자동 검색 문단과 원문 링크를 보여 준다. 이 모드에서는 LLM을 호출하지 않는다.

## 결과 폴더

- `data/raw/disclosure_documents/<접수번호>/<원본SHA256>.zip`: 출처 원본 (수정 금지)
- `data/curated/disclosure_chunks/<접수번호>/<원본SHA256>.jsonl`: 근거 청크
- `data/manifests/disclosure_documents/<접수번호>.json`: 처리 통계, 원본/색인 SHA256, 출처

## 주의

- 원문 ZIP이 과도하게 크거나 표 중심이면 제한에 따라 수집 실패할 수 있다. 이것은 정량 DB 품질 실패가 아니다.
- 공시 원문에는 재무 수치가 포함될 수 있지만 **표 데이터는 색인에서 제외**하며 수치 계산의 근거로 사용하지 않는다.
- 원문 문단은 자동 선별된 참고 근거이며, 실질적인 위험 판단/사업 분석은 향후 검증된 요약 단계에서 다룬다.
- 설치 실패 시 `apps/api/financial_app.py.bak_filing_rag`와 `apps/web/index.html.bak_filing_rag`를 사용해 복원할 수 있다.
