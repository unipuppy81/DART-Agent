# 누락 재무지표 원인 진단

검토 보고서에서 `missing_metrics`가 기록된 작업을 대상으로, 각 지표의 미수집/미매핑/검증 제외 가능성을 정제 원본과 대조합니다.

## 실행

VS Code PowerShell 터미널의 `C:\Projects\DART-Agent`에서:

```powershell
python -m pytest -q tests/unit/test_financial_missing_diagnosis.py
python scripts/operations/diagnose_missing_financial_metrics.py
```

기본 입력: `data/reports/financial_quality_review/financial_quality_review_*.csv` 중 최신 파일.

결과: `data/reports/financial_missing_diagnosis/`의 JSON·CSV·Markdown.

## 원인 분류

- `NOT_FOUND_IN_SOURCE`: 해당 계정 ID/명칭이 정제 원본에 없음. 실제 공시 원문을 확인해야 함.
- `UNMAPPED_ACCOUNT_ID`: 계정명은 정확히 일치하지만 계정 ID가 매핑 불가. ID를 검토하기 전 자동 매핑 금지.
- `EXCLUDED_BY_VALIDATION`: 통화·품질·출처 제한으로 후보 계정이 제외됨. 원본 통화 확인 필요.
- `INVALID_AMOUNT`: 후보 계정의 당기 금액이 유효한 숫자가 아님.
- `CONFLICTING_CANDIDATES`: 동일 지표 후보의 금액 또는 접수번호 충돌.
- `RECHECK_STANDARDIZATION`: 유효한 매핑 후보가 있지만 검증 기록상 누락. 재표준화 결과와 버전을 비교해야 함.
- `MISSING_EVIDENCE`: 검증 기록 또는 정제 원본 파일을 찾을 수 없음.

`missing_metrics`가 기록된 162건은 **작업 수**입니다. 한 작업에서 여러 지표가 누락될 수 있으므로 분석 결과의 지표 항목 수는 162와 다를 수 있습니다.

**안전 정책:** 보고서만 생성합니다. 품질 승인, 원본 수정, PostgreSQL 갱신, 재수집은 수행하지 않습니다.
