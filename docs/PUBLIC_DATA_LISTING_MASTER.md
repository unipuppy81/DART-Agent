# 공공데이터포털 상장종목 마스터

## 데이터 원천

- 공공데이터포털: [금융위원회_KRX상장종목정보](https://www.data.go.kr/data/15094775/openapi.do)
- API: `https://apis.data.go.kr/1160100/GetKrxListedInfoService_V3/getItemInfo_V3`
- 인증: `serviceKey` 쿼리 파라미터
- 시장구분: 응답의 `mrktCtg` 필드
- 기준일: `basDt=YYYYMMDD`

KRX 직접 OPEN API(`KRX_API_KEY`) 대신 공공데이터포털 인증키 사용. 종전 수집 스크립트는 호환성을 위해 보존하지만 신규 운영에서는 사용하지 않음.

## 실행 준비

1. [데이터셋 상세 페이지](https://www.data.go.kr/data/15094775/openapi.do)에서 활용 신청.
2. 발급된 **일반 인증키(Decoding)** 를 `.env`에 입력.

```dotenv
DATA_GO_KR_API_KEY=발급받은_공공데이터포털_인증키
```

기존 `DART_API_KEY`, `OPENDART_API_KEY`, `KRX_API_KEY`는 변경하지 않음. 신규 스크립트는 `KRX_API_KEY`를 사용하지 않음.

## 실행

```powershell
python -m pytest -q
python scripts/ingestion/collect_public_listings.py --as-of 20261221
```

재조회가 필요한 경우에만 `--refresh` 사용. 이미 받은 API 응답은 기준일·페이지별로 재사용.

## 출력

```text
data/
├── raw/public_data/listings/YYYYMMDD/page_0001/<sha256>.json
├── curated/listings/YYYYMMDD/
│   ├── securities.csv
│   ├── company_links.csv
│   └── verified_companies.csv
└── manifests/listings/YYYYMMDD/summary.json
```

- 기존 `data/curated/companies.csv`의 DART 기업 목록과 `stock_code`로 연결
- 시장구분이 명확한 KOSPI·KOSDAQ만 추출. KONEX·기타는 건수 기록 후 제외
- 공공데이터포털에서 주식종류를 제공하지 않는 경우 `security_type=UNKNOWN` 유지
- 스팩·리츠 이름 기반 분류는 후보로만 표시
- 기업명이 다르거나 종목코드가 중복되면 별도 검토 대상으로 분류
- 전 페이지 수집·검증 성공 후 최종 CSV 게시
- 실제 공공데이터포털 호출·건수는 인증키 발급 후 검증 필요

## 주의 사항

- KRX 직접 API의 `basDd`와 신규 API의 `basDt`는 서로 다른 요청변수
- 공공데이터포털은 기준일 다음 영업일 13시 이후 갱신 안내. 당일 데이터 보장 불가
- 원본의 시장구분이 불명확하거나 기준일이 다른 경우 공개 결과에 반영하지 않음
- 공공데이터포털 소스 전환 이전에 생성한 동일 기준일 `curated/listings` 결과가 있다면 별도 백업 권장
- 데이터셋 이용조건과 출처 표기는 공식 페이지 기준으로 확인

## 종목코드 정규화 규칙

- 공공데이터포털 `srtnCd`는 응답 원본 그대로 `source_stock_code`에 보존
- `A` + 영문 대문자·숫자 6자리이면 분석용 `stock_code`에서 `A`만 제거
- 영문 대문자·숫자 6자리이면 그대로 사용 (`005930`, `0068Y0`)
- 숫자형 변환 금지: 앞자리 `0` 및 영문자 유지
- `J`, `Q`, 기타 접두어와 길이 오류는 자동 제거하지 않고 검증 오류로 처리
- 정규화 후 동일 종목코드가 복수 건이면 기존 `duplicate_krx_code` 상태로 검토
- ISIN(`isinCd`)은 종목코드와 별도 식별자로 보존

근거 자료:

- [공공데이터포털 금융위원회 KRX상장종목정보](https://www.data.go.kr/data/15094775/openapi.do): `srtnCd` 단축코드, `isinCd` ISIN
- [KRX KIND 변경상장 공시](https://kind.krx.co.kr/external/2026/06/12/000269/20260612000422/68155.htm): 단축코드 `A011090` 표기 예시
- [키움증권 공식 API](https://openapi.kiwoom.com/guide/apiGuideContents/15/ka10172): 접두어 `A`(주식), `J`(ELW), `Q`(ETN) 표기 규칙

`A` 접두어 처리와 6자리 정규화는 DART 종목코드 연결을 위한 프로젝트 정책임. 공공데이터포털 문서가 모든 접두어 조합을 허용한다고 명시한 것은 아님.
