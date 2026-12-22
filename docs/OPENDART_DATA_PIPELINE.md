# OpenDART 기업·재무 데이터 수집 및 정제

## 범위

1. `corpCode.xml`에서 전체 공시대상법인의 고유번호와 종목코드를 수집합니다.
2. 지정한 종목코드를 기업 고유번호로 변환합니다.
3. `fnlttSinglAcnt.json`에서 해당 기업의 연간 사업보고서 주요계정을 가져옵니다.
4. API 응답 원본을 SHA-256 해시 기반으로 보존합니다.
5. 금액을 `Decimal`로 정규화하고, 중복·결측·재무기준·출처를 검사합니다.
6. 검증 결과를 포함한 CSV와 작업 요약 JSON을 저장합니다.

기업 목록의 `stock_code`가 있다고 해서 KOSPI·KOSDAQ으로 확정하지 않습니다. 시장 소속은 후속 단계에서 KRX 공식 데이터로 교차 검증합니다.

## 준비

Python 3.11 이상이 필요합니다. `DART-Agent` 저장소 루트에서 다음 명령을 실행합니다.

```bash
python -m venv .venv
```

Windows PowerShell:

```powershell
.venv\Scripts\Activate.ps1
```

macOS 및 Linux:

```bash
source .venv/bin/activate
```

```bash
python -m pip install -e ".[dev]"
```

`.env.example`을 `.env`로 복사한 뒤 OpenDART API 인증키를 입력합니다. `.env`는 Git에 커밋하지 않습니다.

## 실행

실행 스크립트는 `scripts/ingestion/collect_major_accounts.py`에 있습니다. 실제 API 처리·정제 로직은 `src/dart_agent/`에 분리해 테스트 및 재사용이 가능하도록 구성했습니다.


2025년 사업보고서 주요계정을 삼성전자, SK하이닉스, NAVER에 대해 수집하는 예시입니다.

```bash
python scripts/ingestion/collect_major_accounts.py --year 2025 --stock-codes 005930 000660 035420
```

기존 응답을 사용하지 않고 API에 재요청하려면 아래 옵션을 추가합니다.

```bash
python scripts/ingestion/collect_major_accounts.py --year 2025 --stock-codes 005930 000660 035420 --refresh
```

같은 옵션으로 재실행하면 이미 확보한 원본을 재사용합니다. 연간 사업보고서가 아직 제출되지 않았거나 제공되지 않는 기업은 `no_data`로 기록하며, 값을 임의로 만들지 않습니다.

## 생성 파일

```text
data/
├── raw/
│   ├── company_codes/<SHA-256>.zip
│   └── financials/<연도>/11011/<기업고유번호>/<SHA-256>.json
├── staging/
│   └── financials/<연도>/11011/<기업고유번호>.csv
├── curated/
│   ├── companies.csv
│   └── financials/<연도>/11011/<기업고유번호>.csv
└── manifests/
    ├── companies.json
    └── financials/<연도>/11011/<기업고유번호>.json
```

`staging`에는 검사에 실패한 행도 보관합니다. `curated`에는 품질 플래그가 없는 행만 기록합니다. `manifest`에는 실패·누락·품질 플래그별 건수를 남깁니다. 정제 결과에서 결측 금액은 빈 문자열로, 실제 0원은 `0`으로 표시합니다.

재무 금액은 모두 문자열로 보존하며, 연결재무제표(`CFS`)와 별도재무제표(`OFS`)를 자동으로 합치지 않습니다. `thstrm_amount`와 `thstrm_add_amount`도 서로 다른 열로 유지합니다. 계정명 자동 표준화와 분기 누적액 계산은 후속 개발에서 구현합니다.

## 테스트

```bash
python -m pytest -q
```

테스트는 모의 ZIP 및 JSON 데이터만 이용합니다. 실제 API 호출은 인증키가 있어야 실행할 수 있습니다.

## 후속 개발 범위

- KRX 상장종목 마스터 연동과 시장별 분류
- PostgreSQL 적재와 원본·정제 데이터의 버전 관리
- 재무 계정 매핑 규칙 및 기간 일관성 검증
- 정정 공시 추적, 증분 수집 및 배치 작업 관리
- 일괄 재무 데이터 백필

## 공식 명세

- [기업 고유번호](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019018)
- [단일회사 주요계정](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS003&apiId=2019016)
