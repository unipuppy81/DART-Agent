# OpenDART 전체 기업 재무제표 배치 수집

## 목적

`corp_code` 기준으로 상장기업 전체 재무제표를 나눠 수집. 이미 수집한 기업과 재무기준은 건너뛰고 실패 항목은 기록.

- 대상: `READY_CONFIRMED`, `READY_PROVISIONAL` 기업
- 제외: `HOLD_NAME`, `HOLD_SPECIAL`, `EXCLUDE_*` 등 보류·제외 기업
- 기준: 기업 고유번호당 연결(`CFS`)·별도(`OFS`) 요청
- 원본/정제 구조: 기존 `full_financials` 파이프라인 재사용
- 기본 모드: **미리보기**, 신규 API 요청 없음
- 기본 실행 상한: 미완료 기업 20개, API 요청 40회, 요청 간 0.7초

## 1. 잠정 기업 수집 대기열 생성

프로젝트 루트에서 실행.

```powershell
python scripts/processing/select_collection_companies.py --as-of 20261221 --include-provisional
```

기존 조사 결과 기준 잠정 기업 2,560개가 후보. 실제 생성 목록의 건수와 상태를 다시 확인.

생성 경로:

```text
data/manifests/listings/20261221/selection/company_collection_queue.csv
```

이 과정은 API를 호출하지 않음. 선택 정책 파일의 잠정 수집 기본값은 변경하지 않음.

## 2. 미리보기

```powershell
python scripts/ingestion/batch_collect_full_financials.py --as-of 20261221 --year 2025 --max-companies 10 --max-api-calls 20
```

API 키가 없어도 실행 가능. 대상 기업과 예상 API 요청 수를 표시하고 파일 생성·API 요청은 하지 않음.

## 3. 실제 수집

`.env`에 `DART_API_KEY` 또는 `OPENDART_API_KEY` 설정 후:

```powershell
python scripts/ingestion/batch_collect_full_financials.py --as-of 20261221 --year 2025 --max-companies 10 --max-api-calls 20 --execute
```

동일 명령을 재실행하면 수집 완료 기업의 API를 건너뛰고, 신규 수집 기업의 표준화·정합성 검증까지 자동 실행.

배치 규모를 늘릴 때:

```powershell
python scripts/ingestion/batch_collect_full_financials.py --as-of 20261221 --year 2025 --max-companies 50 --max-api-calls 100 --execute
```

`--max-api-calls`는 **이번 실행에서 새로 보내는 API 요청 횟수** 상한. 계정의 실제 호출 허용량은 따로 확인.

## 데이터 저장

```text
data/
├── raw/full_financials/{year}/{report_code}/{corp_code}/{fs_div}/{sha256}.json
├── staging/full_financials/{year}/{report_code}/{corp_code}/{fs_div}.csv
├── curated/full_financials/{year}/{report_code}/{corp_code}/{fs_div}.csv
└── manifests/
    ├── full_financials/{year}/{report_code}/{corp_code}/{fs_div}.json
    ├── batch_full_financials/{base_date}/{year}/{report_code}/
    │   ├── tasks/{corp_code}/{fs_div}.json
    │   └── runs/{run_id}.json
    ├── standardized_financials/{year}/{report_code}/{corp_code}/{fs_div}.json
    └── financial_validation/{year}/{report_code}/{corp_code}/{fs_div}.json
```

- `tasks/`: 성공·자료 없음·실패·요청 제한·중단 기록과 누적 시도 수
- `runs/`: 실행 단위 API 호출 수, 남은 작업, 기준일·대기열 해시
- 기존 원본 파일은 SHA-256 경로로 보존
- 데이터 파일과 수집 기록이 모두 있을 때만 재실행에서 완료 처리

## 오류 처리

| 응답/상황 | 동작 |
|---|---|
| 정상(`000`) | 원본·정제·출처 저장 후 완료 기록 |
| 자료 없음(`013`) | 정상적인 자료 부재로 기록, 자동 재요청하지 않음 |
| 제한(`020`, HTTP `429`) | 즉시 중단, 다음 실행에서 이어받기 |
| 일반 API·네트워크 오류 | 실패 기록 후 다른 기업 진행 |
| 누적 실패 3회 | 자동 재시도 보류, `--retry-failed`로 다시 시도 |
| Ctrl+C | 완료 기록 보존, 재실행 시 이어받기 |

`--execute` 없이 실행하면 수집을 시작하지 않음.

## 범위와 후속 작업

- 현재는 연간 사업보고서(`11011`)와 지정 사업연도의 기업별 API 수집에 우선 사용.
- 연간 사업보고서(`11011`) 수집 직후 9개 핵심 지표 표준화와 정합성 검증을 자동 실행.
- 기타 분기/반기 보고서 수집은 기존대로 동작하지만 자동 표준화·검증은 미지원.
- 정정 공시 재조회와 증분 갱신은 별도 버전 관리 작업으로 구현 필요.
- 대량 과거 자료의 최초 백필은 공식 **재무정보 일괄다운로드(TXT)** 활용 여부를 비교 검토. 전체 기업에 대한 기업별 API 요청 반복보다 효율적일 수 있음.
- `020` 요청 제한은 계정별로 다를 수 있으므로 고정 호출량을 보장하지 않음.


## 자동 표준화·정합성 검증

연간(`11011`) 수집 명령에 `--execute`를 지정하면 다음 순서로 처리.

1. OpenDART 수집 → RAW·STAGING·전체 재무제표 CSV 저장
2. 전체 CSV를 원본 JSON과 재정규화해 값·행 확인
3. 9개 핵심 재무계정 표준화
4. 재무기준·금액·출처·자산·부채·자본 정합성 검증
5. 통과(`pass`) 또는 경고(`warning`)인 결과만 표준 지표 CSV로 게시
6. 실패(`fail`)는 검증 보고서에 기록하고 다음 기업 계속 진행

검증 결과는 `data/manifests/financial_validation/`에 남김. `no_data`는 정상 자료 부재로 기록하고 표준화를 생략. 기존 전체 재무제표와 RAW·STAGING 파일은 유지.

### 이미 수집한 데이터 검증 (API 호출 없음)

기존에 수집 완료한 10개 기업부터 후처리:

```powershell
python scripts/processing/batch_standardize_validate.py --as-of 20261221 --year 2025 --max-companies 10 --execute
```

`--execute`를 생략하면 처리 예정 건수만 출력. 재실행 시 입력 CSV, 매핑 버전, 결과 파일과 검증 기록이 동일하면 건너뜀.

### 신규 데이터 수집과 검증 연결

```powershell
python scripts/ingestion/batch_collect_full_financials.py --as-of 20261221 --year 2025 --max-companies 10 --max-api-calls 20 --execute
```

이번 수집 기업을 우선 후처리. 기존 수집이 완료된 기업도 미검증 상태라면 제한된 범위에서 재검사 가능.

- `--max-quality-companies 10`: 이번 실행의 검증 대상 기업 수 제한
- `--retry-quality`: 기존 검증 실패 항목 재검사. 실패했다고 API를 다시 호출하지 않음
- 검증 실패 시 해당 `financial_validation` 보고서의 `status=fail`, `published=false` 확인
- 이전 표준 CSV가 남아 있더라도 검증 보고서가 `pass` 또는 `warning`인지 확인하고 사용
- 정정 공시 자동 재수집·매핑 규칙 업데이트 시의 전체 버전 관리는 아직 별도 작업

## 참고

- [OpenDART 재무정보 일괄다운로드](https://opendart.fss.or.kr/disclosureinfo/fnltt/dwld/main.do)
- [OpenDART 단일회사 전체 재무제표](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS003&apiId=2019020)
- [OpenDART 기업 고유번호 API·응답 코드](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019018)
