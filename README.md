# 누락 재무지표 상세 증거 점검 패치

기존 진단 결과의 `EXCLUDED_BY_VALIDATION` 264개, `UNMAPPED_ACCOUNT_ID` 3개를 해당 정제 CSV 전체 행과 대조합니다. 데이터 또는 DB는 변경하지 않습니다.

## 적용
ZIP을 `C:\Projects\DART-Agent` 최상위 폴더에 압축 해제합니다.

기존 VS Code PowerShell 터미널에서:

```powershell
python -m pytest -q tests/unit/test_missing_metric_evidence.py
python scripts/operations/inspect_missing_metric_evidence.py
```

출력: `data/reports/financial_missing_evidence/`에 JSON, CSV, MD, 미매핑 계정 전용 CSV.

**주의:** 제외 원인은 원본 행에서 복수로 발견될 수 있으므로 건수 합계가 264와 같지 않아도 정상입니다. 표준 계정 ID의 공식 의미 및 해당 기업 공시를 확인하기 전 자동 매핑하지 않습니다.
