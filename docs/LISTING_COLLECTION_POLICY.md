# 상장종목 유형 분류 및 기업 단위 수집 정책

## 목표

상장 **종목**과 공시 **기업**을 구분하고, DART `corp_code`를 기준으로 재무수집 대상을 관리.

## 공식 데이터가 확인해 주는 범위

- 공공데이터포털 `금융위원회_KRX상장종목정보`: 기준일, 단축코드, ISIN, 시장, 종목명, 법인명, 법인등록번호. **보통주·우선주를 확정하는 별도 필드 없음.**
- 기존 KRX 종목기본정보 명세: `KIND_STKCERT_TP_NM`(주식종류), `SECUGRP_NM`(증권구분). 현재 이용 중인 공공데이터포털 응답에 없는 필드는 임의로 채우지 않음.
- DART `corp_code`: 공시 기업 단위 식별자. 동일 법인이 여러 종목을 보유해도 재무제표 수집은 법인당 1회.

## 분석·수집 정책

| 유형 | 종목 처리 | 기업 재무수집 기본 정책 |
|---|---|---|
| 보통주 (`COMMON`) | 공식 주식종류 근거가 있으면 확정 | 수집 가능 |
| 주식종류 미확인 (`UNKNOWN`) | 일반 종목으로 **추정 확정 금지** | 유일한 대표 종목이면 `READY_PROVISIONAL` |
| 우선주 (`PREFERRED`) | 공식 근거가 있으면 종목 단위 제외 | 같은 기업의 보통주가 있으면 해당 법인 유지 |
| 우선주 명칭 후보 | 후보만 기록 | 검토 전 보류 |
| 스팩 (`SPAC`) | 명칭 후보 → 검토, 공식 확인 → 제외 | 일반 기업 재무수집 대상에서 제외, 별도 확장 가능 |
| 리츠 (`REIT`) | 명칭 후보 → 검토, 공식 확인 → 제외 | 일반 기업 재무수집 대상에서 제외, 별도 확장 가능 |
| ETF·ETN | 공식 확인 → 제외, 명칭 후보 → 검토 | 기업 재무 분석 대상에서 제외 |
| 이름 불일치 | 원본 매핑 보존 | 개별 검토 전 보류 |
| 여러 대표 종목 후보 | 임의 선택 금지 | 공식 근거가 유일하지 않으면 보류 |

`PROVISIONAL`은 **확정 보통주**를 뜻하지 않음. `--include-provisional`을 명시하지 않으면 실제 수집 대기열에 포함하지 않음.

## 실행

```powershell
python scripts/processing/select_collection_companies.py --as-of 20261221
```

잠정 기업을 수집 준비 대기열에 포함하는 경우:

```powershell
python scripts/processing/select_collection_companies.py --as-of 20261221 --include-provisional
```

위 명령은 API 조회나 대량 재무수집을 시작하지 않고, 대상 CSV만 생성.

## 입력

```text
data/curated/listings/20261221/company_links.csv
data/manifests/listings/20261221/review/security_type_candidates.csv
configs/listing_collection_policy.json
```

## 출력

```text
data/curated/listings/20261221/company_master.csv
data/manifests/listings/20261221/selection/
├── type_candidate_details.csv
├── security_decisions.csv
├── company_collection_queue.csv
└── selection_summary.json
```

- `type_candidate_details.csv`: 기존 95개 후보의 개별 분류·판정 근거·확인 필요 여부. **95개 수치는 2026-12-21 로컬 수집 결과이며 새 코드에서 다시 집계.**
- `security_decisions.csv`: 대상 시장의 종목 전체 기록. 선택된 대표 종목과 나머지 종목 구분.
- `company_master.csv`: `corp_code` 1행 원칙. 확정·잠정·보류·제외 상태를 모두 남김.
- `company_collection_queue.csv`: 실제 대량 수집 **실행이 아닌 대상 목록**. 기본적으로 확정 대상만, 옵션 시 잠정 포함.
- `selection_summary.json`: 유형 후보 수, 기업 수, 대기열 수 및 정책 버전.

**기존 파일 비변경**: RAW, STAGING, 전체 재무제표, `company_links.csv`, `security_type_candidates.csv`.

## 한계

- 명칭 기반 판정은 검토 후보일 뿐 공식 확인이 아님.
- 기존 95개 후보 각각을 확정하려면 추가 주식종류·증권구분 정보가 필요.
- 과거 기준일의 상장상태와 현재 상장상태는 별도 확인 필요.
- 종목 단위 집계 수와 기업 단위 집계 수는 다를 수 있음.

## 공식 근거

- [금융위원회 KRX상장종목정보](https://www.data.go.kr/data/15094775/openapi.do)
- [KRX 코스닥 종목기본정보 API 명세](https://openapi.krx.co.kr/contents/OPP/USES/service/OPPUSES002_S2.cmd?BO_ID=CifLHplnUFMgpHIMMPXs)
- [OpenDART 고유번호 API](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019018)
