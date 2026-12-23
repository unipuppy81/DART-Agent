# DART-Agent 검색·수집 통합 개선

## 목적

검색 하이브리드 기본 전환, 즉시 복귀 옵션, PASS 기업 사업보고서 대량 수집의 안전한 재개, 검색 품질 및 종합분석 통합 검증.

## 적용

기존 패치들이 설치된 `C:\Projects\DART-Agent`에 이 ZIP의 **프로젝트 상대 경로 그대로** 덮어씁니다. DB 스키마와 기존 data/는 변경하지 않습니다. 설치 스크립트를 다시 실행할 필요는 없습니다.

### 1. 한 번에 전체 검증

```powershell
python tools/verify_bigstep.py
```

이 명령은 전체 unit 테스트, 기존 24문항 3검색기 비교, 인간 판정 재평가(기존 검색 결과 CSV가 있을 때), 신규 10개 기업 탐색, 실제 DB+공시 종합분석, 수집 대상 미리보기를 실행합니다. **다운로드는 하지 않습니다.**

핵심 결과는 `data/reports/integrated_analysis/bigstep_comparison.md`, 같은 경로 `.json`, `data/reports/filing_search_quality/bigstep/`에 저장됩니다. API 키는 출력하지 않습니다.

### 2. 사업보고서 수집 확대

```powershell
# 다운로드 없이 대상/잔여 건수 확인
python scripts/ingestion/collect_filing_archive_all.py --max-companies 100

# 실제 수집: 이 명령부터 OpenDART API를 사용
python scripts/ingestion/collect_filing_archive_all.py --max-companies 100 --execute
```

- 기본 `--max-companies 50`, 최대 `500`. API 트래픽과 로컬 저장공간을 고려해 우선 100개부터 진행 권장.
- API 호출 간 기본 1.5초 간격, 실패 후 1회 재시도. `--delay`, `--retries` 설정 가능.
- API 사용 한도 초과 시 즉시 중지하고 비정상 종료 코드 반환. 이후 **같은 명령을 다시 실행하면 정상 색인된 건 자동 건너뛰고 미수집 기업부터 재시작**.
- 데이터 수집 및 색인은 `data/` 아래에만 기록. 완료 확인은 ZIP·색인 SHA256 검증과 기업/접수번호 일치로 수행.
- 실패/재시도/성공 이력은 `data/operations/filing_collection/2025_20261221.jsonl`에 누적.
- 재시도에도 실패하는 기업이 맨 앞에서 계속 반복되는 경우 `--start-after 종목코드`로 수동 이동 후 문제를 진단.
- 외부 API의 이용 약관·호출 제한에 맞게 운영할 것. 전 종목 무제한 자동 실행이나 무조건 재시도 없음.

### 3. 검색 및 종합분석

```powershell
python scripts/agent/search_filing_documents.py "삼성전자 2025년 주요 사업 내용" --top-k 3
python scripts/agent/search_filing_documents.py "삼성전자 2025년 주요 사업 내용" --method lexical --top-k 3

python scripts/agent/run_integrated_analysis.py "삼성전자와 SK하이닉스의 2025년 연결 수익성 재무건전성 사업구조 위험요인 비교" --output data/reports/integrated_analysis/comparison.md
python scripts/agent/run_integrated_analysis.py "삼성전자와 SK하이닉스의 2025년 연결 수익성 재무건전성 사업구조 위험요인 비교" --search-method lexical
```

- 하이브리드 검색은 원문에 존재하는 후보만 재정렬. 공시 원본 ZIP·색인의 해시 검증, PASS 정량 데이터 정책, 인용 검증 유지.
- 종합분석 내 하이브리드 후보에 사업구조·위험요인 섹션 필터 적용. 후보가 부족하면 기존 검증된 섹션 검색기로 보완.
- 단일 질문의 검색 향상은 전체 2,412개 기업으로 일반화할 수 없음. 기존 24개 질문에 대한 사용자 검토는 일부 문단만 판정됐고 전체 Precision@5는 미측정.
- 원문이 없는 종목은 정량 분석만 가능하며, 오해를 피하기 위해 누락 근거를 명시.
- 웹 종합분석 모드가 현재 통합분석 함수를 직접 호출한다면 기본 하이브리드가 적용됨. 웹 모드 구조는 변경하지 않음.

## 회귀 기준

신규 패치 관련 격리 테스트: 108개 통과. 사용자의 434개 이상 전체 테스트와 실제 DB/원문 연동 확인은 `python tools/verify_bigstep.py` 실행 결과를 기준으로 판단해야 합니다.
