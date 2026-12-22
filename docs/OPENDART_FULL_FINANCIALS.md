# OpenDART 전체 재무제표 수집·정제

기존 주요계정 수집 기능과 별도로 전체 재무제표를 수집한다.

## 실행

프로젝트 루트에서 실행. 기존 `.env`의 `OPENDART_API_KEY` 사용.

```powershell
python scripts/ingestion/collect_full_financials.py --year 2025 --stock-codes 005930 066570 000660
```

연결재무제표만 수집:

```powershell
python scripts/ingestion/collect_full_financials.py --year 2025 --stock-codes 005930 --fs-div CFS
```

분기 보고서 수집(예: 1분기):

```powershell
python scripts/ingestion/collect_full_financials.py --year 2025 --report-code 11013 --stock-codes 005930
```

API 새로 요청:

```powershell
python scripts/ingestion/collect_full_financials.py --year 2025 --stock-codes 005930 --refresh
```

- `11011`: 사업보고서(기본값)
- `11013`: 1분기보고서
- `11012`: 반기보고서
- `11014`: 3분기보고서
- `CFS`: 연결재무제표
- `OFS`: 별도재무제표

## 저장 경로

```text
data/
├── raw/full_financials/<연도>/<보고서코드>/<기업고유번호>/<CFS|OFS>/<해시>.json
├── staging/full_financials/<연도>/<보고서코드>/<기업고유번호>/<CFS|OFS>.csv
├── curated/full_financials/<연도>/<보고서코드>/<기업고유번호>/<CFS|OFS>.csv
└── manifests/full_financials/<연도>/<보고서코드>/<기업고유번호>/<CFS|OFS>.json
```

기존 `data/*/financials/` 주요계정 파일은 변경하지 않는다.

## 정제 규칙

- `RAW`: API 응답 원본 보존, 해시 기반 저장
- `STAGING`: 원본 행 전체 및 검증 결과 보존
- `CURATED`: 품질 검사를 통과한 행만 저장
- `ord`만 다른 완전 동일 행과 완전히 동일한 행은 CURATED에서 한 건만 사용
- `account_id`, `account_detail`, `sj_div`, `fs_div`, 보고기간, 금액 차이가 있으면 별도 행으로 보존
- 금액은 쉼표를 제거한 문자열로 저장, 0과 공란 구분
- 누적·분기 금액은 개별 컬럼에 보존하며 계산하지 않음
- 일부 금액 필드가 비어 있어도 정상; 금액이 모두 비어 있는 행은 격리
- `013`: 데이터 없음으로 기록, `020`: API 호출 중단
- `CFS`가 없어도 임의로 `OFS`로 대체하지 않음

재무제표 유형 `BS`, `IS`, `CIS`, `CF`, `SCE`를 수용한다. 실제 API가 해당 행을 제공하지 않으면 생성하지 않는다.

## 검증

```powershell
python -m pytest -q
```

현금흐름표 행 확인:

```powershell
Import-Csv .\data\curated\full_financials\2025\11011\00126380\CFS.csv |
    Where-Object { $_.sj_div -eq 'CF' } |
    Select-Object -First 10 sj_div, account_nm, thstrm_amount |
    Format-Table -AutoSize
```

공식 API: https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS003&apiId=2019020
