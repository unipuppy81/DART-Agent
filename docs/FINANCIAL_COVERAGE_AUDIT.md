# 재무 데이터 커버리지 — 전수 수집 커버리지 점검

## 범위

- 선택 기준일의 KRX 기업마스터, 종목 매핑 및 선정 기업 대기열을 서로 대조한다.
- 각 기업의 CFS/OFS 수집·검증 매니페스트, Checkpoint, PostgreSQL 품질 상태를 확인한다.
- `dart.financial_queryable_metrics` 게시 가능 여부를 지표 단위로 측정한다.
- KRX 전체 종목 수와 선정 기업 수는 **서로 다른 분모**이므로 분리한다.
- 상태 점검만 수행한다. OpenDART API 호출, DB 쓰기, 경고 자동 승인, `fail` 자동 게시가 없다.

## 실행

아래 명령은 프로젝트 최상위 디렉터리, 활성화된 `.venv`, `DART_DATABASE_URL` 환경변수를 전제로 한다.

```powershell
python scripts/operations/audit_financial_coverage.py --as-of 20261221 --year 2025
```

원본 JSON 및 표준 CSV의 실제 바이트 해시까지 대조하려면:

```powershell
python scripts/operations/audit_financial_coverage.py --as-of 20261221 --year 2025 --verify-hashes
```

출력 위치: `data/reports/financial_coverage/financial_coverage_20261221_2025_<UTC실행시각>.{json,csv,md}`와 `*_work_queue.csv`. 재실행 결과는 별도 파일로 남는다.

- JSON: 커버리지·품질·오류 사유·저장 공간·조회 지연 표본.
- CSV: 모든 기업×기준의 상태(누락과 `no_data` 구분).
- MD: 현황 요약 및 운영 기준.
- work_queue.csv: 조치 검토 대상(자동 실행 큐가 아님).

종료 코드 0은 점검상 구조적 이상 없음, 2는 불일치/파일 무결성 이상 발견, 1은 실행 실패를 뜻한다. **`fail`·`warning`·`no_data`가 존재하는 것만으로 종료 코드 2가 되지는 않는다.**

## 작업 상태 조치

| 상태 | 의미 | 조치 |
|---|---|---|
| READY | DB 조회 가능한 승인 데이터 | 유지 |
| COLLECT | 수집 매니페스트 누락 | 기존 배치 수집 스크립트로 재개 |
| INSPECT_SOURCE | 수집 파일 누락/손상 | 원본/CheckPoint 재확인 |
| VALIDATE | 수집 완료, 검증 보고서 없음 | 표준화·검증 배치 |
| INSPECT_QUALITY | 검증 기록/표준 CSV 이상 | 재검증 전 원인 확인 |
| LOAD_DB / RELOAD_DB | 적재 누락 또는 검증 해시 불일치 | 기존 품질 적재기로 처리 |
| REVIEW_FAIL | QA fail | 계정매핑·통화·검증 실패 원인 해결; 조회 제외 |
| REVIEW_WARNING | 미승인 QA warning | 승인 절차 전 조회 제외 |
| NO_DATA | OpenDART 조회 자료 없음 | 별도 집계, 무조건 반복 수집 금지 |
| INSPECT_DB | 격리 위반 등 | 조회 중단 및 SQL/승인 검사 |

기존 수집 Checkpoint와 API 호출 예산은 재사용한다. 아래는 **기본 미리보기**이며 실제 API 호출은 하지 않는다.

```powershell
python scripts/ingestion/batch_collect_full_financials.py --as-of 20261221 --year 2025 --max-companies 20 --max-api-calls 40
```

수집 필요 건이 있을 때에만 `--execute`를 추가하고, 다시 품질 검증·적재를 수행한다. `fail` 49건과 `warning` 146건 같은 품질 문제를 수집 실패로 혼동하여 대량 재호출하지 않는다.

## 재무 데이터 운영 이후 작업

이번 패치는 **전수 커버리지 및 운영 기준선**까지만 구현한다. 재무 데이터 운영 완료를 위해서는 연도/보고서 유형 확대, 증분 적재 정책, DB 처리량·수집 소요시간 실측, 실패 재처리 작업의 실제 재실행 검증이 별도로 필요하다.
