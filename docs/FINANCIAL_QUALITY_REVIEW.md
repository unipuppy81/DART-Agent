# 재무 데이터 품질 검토 품질 검토 대기열

## 목적

재무 데이터 커버리지 커버리지 점검에서 `REVIEW_FAIL` 및 `REVIEW_WARNING`으로 분류된 재무제표 작업의 검토 목록을 생성한다.

- 검증 실패 49건, 경고 146건은 이전 점검의 **기준 수치**이며 실제 목록과 일치하는지 로컬 실행 결과로 확인한다.
- `NO_DATA`는 검토 대상으로 포함하지 않는다.
- 원본 데이터, PostgreSQL, 승인 상태, 매니페스트를 수정하지 않는다.
- `decision=PENDING`은 사람이 검토하기 전 기본값이다. CSV 수정만으로 DB가 변경되지는 않는다.

## 실행

```powershell
python scripts/operations/audit_financial_coverage.py --as-of 20261221 --year 2025
python scripts/operations/review_financial_quality.py
```

특정 점검 결과를 선택하려면:

```powershell
python scripts/operations/review_financial_quality.py --coverage-csv "data/reports/financial_coverage/<파일명>_work_queue.csv"
```

25건마다 진행률을 출력한다. 결과는 `data/reports/financial_quality_review/`에 생성된다.

- `.md`: 원인별 개수, 우선순위, 처리 원칙
- `.csv`: 기업별 작업 목록과 매니페스트 경로, 검토 지침, 미검토 상태
- `.json`: 실제 매니페스트의 오류 상세 정보

## 우선순위

| 우선순위 | 의미 | 처리 방법 |
|---|---|---|
| P0 | 매니페스트 누락·손상·불일치 | 원본/검증 파일 경로 확인 |
| P1 | fail: 통화·계정 매핑·재무등식 오류 | 원본 공시와 코드 규칙 대조 |
| P2 | warning: 승인되지 않은 경고 | 위험도 판단 후 별도 승인 절차 설계 |

`currency_mismatch`는 원본 통화/재무제표를 확인해야 하며, 외화 금액을 KRW로 임의 변환하지 않는다. `ambiguous_account_mapping`은 계정 ID·재무제표 항목 매핑을 확인한다. `balance_sheet_mismatch`는 자산·부채·자본의 기준·단위·부호를 재검토한다.

## 완료 범위

이 도구는 **재무 데이터 품질 검토의 1차 분류·증거 점검**까지 구현한다. 실측 분석 결과 확인, 수정 검증, 별도 승인 절차 및 PostgreSQL 재적재는 후속 단계다.
