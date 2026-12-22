# 재무계정 공통 표준화 규칙

- 규칙 버전: `2.0.0`
- 적용: 연간 사업보고서(`11011`), 당기 금액, KRW, `CFS`/`OFS` 각각 처리
- 지표: 매출액, 영업이익, 당기순이익, 자산총계, 부채총계, 자본총계, 영업·투자·재무활동현금흐름 (9개)

## 공통 규칙

1. `account_id`를 우선 사용. `account_nm`은 표준 ID 매핑에 필요하지 않음.
2. `sj_div`가 지표의 허용 유형(`IS`/`CIS`/`BS`/`CF`)인지 검사.
3. ID가 비어 있거나 `-표준계정코드 미사용-`인 경우에만 허용 계정명으로 보조 매핑.
4. 계정명 보조 매핑은 앞자리 로마숫자·번호, 공백, 일부 구분기호를 정리한 뒤 **정확히 일치**할 때만 적용. 임의 부분 문자열·유사도 매칭은 사용하지 않음.
5. `account_detail`이 비어 있거나 `-`인 본계정만 사용. 세부 구성원·주석 항목은 제외.
6. 기업, 사업연도, 보고서 유형, 연결·별도, 통화, 접수번호 및 원본 해시 검증.
7. 하나의 지표 후보가 여럿이면 **금액과 접수번호가 모두 같을 때만** 단일값 선택. 계정ID 매핑 행을 대표값으로 우선 선택.
8. 서로 다른 금액이나 접수번호가 공존하면 `ambiguous_metrics`에 기록하고 해당 지표를 게시하지 않음.
9. 이름 기반으로만 매핑된 값은 `mapping_method=account_name_fallback` 및 `name_fallback_metrics`에 표시. 정합성 검증에서 경고 처리.
10. 미매핑 항목은 `missing_metrics`로 기록하고 `0`으로 대체하지 않음.
11. RAW·STAGING·전체 재무제표 CURATED 원본은 변경하지 않음. 매핑 규칙 변경 시 버전을 갱신해 저장된 표준지표 재검증.

## 예시

| 원본 계정ID | 원본 계정명 | 표준지표 |
|---|---|---|
| `dart_OperatingIncomeLoss` | 영업손익 | `operating_profit` |
| `dart_OperatingIncomeLoss` | Ⅴ.영업이익 | `operating_profit` |
| `ifrs-full_ProfitLoss` | XI. 당기순이익 | `net_income` |
| `ifrs-full_CashFlowsFromUsedInOperatingActivities` | Ⅰ. 영업활동으로인한현금흐름 | `operating_cash_flow` |

## 실행

```powershell
python -m pytest -q
python scripts/processing/batch_standardize_validate.py --as-of 20261221 --year 2025 --max-companies 20 --execute
```

- 기존 수집 데이터로 표준화와 검증을 다시 실행. OpenDART API 재호출 없음.
- 기수집 자료 전체를 다시 처리하려면 `--max-companies` 값을 조정.
- `no_data`, 검증 실패, 미매핑 지표는 기존 정책대로 별도 기록.
- 과거 분기, 정정 공시 간 우선순위, 업종별 수익 정의는 별도 검증 대상.
