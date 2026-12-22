# 상장종목 기업명·종목유형 검토

## 목적

공공데이터포털 종목 마스터와 DART 기업 고유번호 연결 결과를 검토하고, 재무정보 수집 **후보 목록**을 생성.

## 입력

- `data/curated/listings/YYYYMMDD/company_links.csv`
- 기존 `collect_public_listings.py` 출력물 사용
- 외부 API 재호출 없음

## 실행

```powershell
python scripts/processing/review_listing_master.py --as-of 20261221
```

## 출력

```text
data/manifests/listings/YYYYMMDD/review/
├── name_mismatches.csv          # 기업명 검토 대상
├── security_type_candidates.csv # 우선주·스팩·리츠 등 검토 대상
├── collection_candidates.csv    # 재무수집 잠정 후보
└── review_summary.json         # 집계와 적용 정책
```

기존 `company_links.csv`, `verified_companies.csv`, 재무 데이터, RAW 원본 변경 없음.

## 검토 규칙

1. 기업명 불일치(`review_name`)는 `name_mismatches.csv`에 남기고 자동 승인하지 않음. DART·원천 발행법인·종목명 함께 표시.
2. 우선주 구분 필드가 있으면 우선주 확정. 종목명 접미어(`삼성전자우`, `현대차2우B` 등)는 **우선주 후보**로만 처리.
3. 스팩·리츠 키워드는 후보만 표시. 종목 유형·사업 성격을 확정하지 않음.
4. `matched` 상태이고 기업 고유번호가 중복되지 않으며 특수종목 후보가 아닌 종목만 `collection_candidates.csv`에 수록.
5. 원본 주식종류가 `COMMON`으로 명시된 종목은 `CONFIRMED_COMMON`. 주식종류 정보가 없는 종목은 `PROVISIONAL`.
6. `PROVISIONAL`은 공식 보통주 확정이나 최종 상장기업 목록을 뜻하지 않음.

**기본 정책:** 일반 기업 재무정보 수집을 우선. 우선주·스팩·리츠는 별도 검토 후 포함 여부 결정.

현재 공공데이터포털 `금융위원회_KRX상장종목정보`의 사용 필드에는 명시적인 보통주·우선주 구분이 없음. 정확한 종류 구분이 필요하면 별도 공식 데이터로 검증.

## 다음 절차

1. `name_mismatches.csv`의 실제 11개 종목 확인.
2. 이름 변경·상장종목명·법인명 차이를 공식 자료로 대조.
3. `security_type_candidates.csv`의 유형 확인 및 포함 정책 확정.
4. 검토 결과에 따라 최종 상장기업 마스터 생성.

## 참고

- [금융위원회 KRX상장종목정보](https://www.data.go.kr/data/15094775/openapi.do)
- [KRX 종목기본정보 주식종류 필드](https://openapi.krx.co.kr/contents/OPP/USES/service/OPPUSES002_S2.cmd?BO_ID=CifLHplnUFMgpHIMMPXs)
