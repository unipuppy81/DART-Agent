# KRX 상장기업 마스터 수집

## 목적

KRX의 유가증권·코스닥 종목기본정보를 수집하고 OpenDART 기업 고유번호 목록과 단축 종목코드로 연결.

## 사전 준비

1. [KRX OPEN API](https://openapi.krx.co.kr/)에서 별도의 인증키 발급
2. **유가증권 종목기본정보**, **코스닥 종목기본정보** 각각 이용 신청·승인 확인
3. 프로젝트 루트 `.env`에 `KRX_API_KEY=발급받은키` 추가
4. 기존 `data/curated/companies.csv` 필요

OpenDART의 `OPENDART_API_KEY`를 KRX 인증키로 사용할 수 없음.

## 실행

프로젝트 루트에서:

```powershell
python scripts/ingestion/collect_krx_listings.py --as-of 20261221
```

- `--as-of`: **KRX 기준일**, `YYYYMMDD` (필수)
- `--data-dir`: 저장 루트 (기본 `data`)
- `--refresh`: 캐시 대신 API 새로 조회
- 공휴일/휴장일 등 빈 결과는 오류 처리. 임의 날짜 대체 없음.
- 두 시장의 입력이 모두 유효해야 결과 생성.

## 저장

```text
data/
├── raw/krx/listings/YYYYMMDD/KOSPI/<SHA256>.json
├── raw/krx/listings/YYYYMMDD/KOSDAQ/<SHA256>.json
├── curated/listings/YYYYMMDD/
│   ├── securities.csv          # KRX 종목 전체
│   ├── company_links.csv       # DART 연결 시도·검토 내역
│   └── verified_companies.csv  # 코드·기업명 모두 일치한 항목
└── manifests/listings/YYYYMMDD/summary.json
```

## 연결 결과 구분

| match_status | 의미 |
|---|---|
| `matched` | 종목코드와 기업명 모두 일치 |
| `review_name` | 종목코드 일치, 기업명 차이로 검토 필요 |
| `unmatched_dart` | KRX 종목에 대응되는 DART 종목코드 없음 |
| `ambiguous_dart_code` | 동일 단축 종목코드에 DART 기업 2개 이상 |
| `duplicate_krx_code` | KRX 자료에서 단축 코드 중복 |

- `verified_companies.csv`에는 `matched`만 포함.
- `KIND_STKCERT_TP_NM` 기반 `COMMON`/`PREFERRED` 구분. 확인 불가 시 `UNKNOWN`.
- 종목명 기반 스팩/리츠 판정은 `*_CANDIDATE`로 표시. 확정 분류로 사용 금지.
- KRX의 `ISU_CD`(표준코드)와 `ISU_SRT_CD`(단축 종목코드)를 구분.
- 기준일별 스냅샷 보존. 과거 상장·상폐 이력의 완전한 재구성은 추후 작업.
- 재무정보 수집용 `data/curated/companies.csv`나 기존 재무 CSV는 수정하지 않음.

## 검증

```powershell
python -m pytest -q
```

## 데이터 이용 제한

KRX Open API 이용약관상 비상업적 이용과 제3자 재제공 제한 등을 확인해야 함. 원본 또는 가공 목록을 외부에 공개하기 전에 최신 이용 조건 별도 확인. 공식 통계정보 사용 시 출처 표기.

- [KRX 종목기본정보](https://openapi.krx.co.kr/contents/OPP/USES/service/OPPUSES002_S1.cmd)
- [KRX 서비스 이용방법](https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO003.jsp)
- [KRX 이용약관](https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO002.jsp)
