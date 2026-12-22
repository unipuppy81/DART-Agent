# PostgreSQL 재무데이터 검증

기존 `scripts/storage/load_financial_quality_postgres.py --execute` 이후 읽기 전용으로 검증합니다.

```powershell
python scripts/storage/verify_financial_quality_postgres.py --as-of 20261221 --year 2025
```

- 데이터베이스는 `DART_DATABASE_URL` 환경변수로 연결합니다.
- 원본 수집·표준화 파일의 내용을 변경하지 않습니다.
- `data/manifests/financial_validation`의 전체 상태/보고서 SHA-256과 DB를 대조합니다.
- `financial_metrics`에 적재한 지표 개수를 확인합니다.
- `fail` 49건의 특별관리 분리 여부와 `fail/no_data` 지표 부재를 확인합니다.
- `financial_queryable_metrics`에서 미승인 경고가 제외되는지 확인합니다.
- 기본적으로 삼성전자(005930), SK하이닉스(000660)의 CFS/OFS 표준지표를 CSV와 비교합니다.
- 매출액(`revenue`) 및 영업이익(`operating_profit`)을 출력합니다.

검증은 PostgreSQL 세션을 읽기 전용으로 연 상태에서 수행합니다.

> 원본 CSV와 DB 간 대조는 지정된 대표 기업에 한정됩니다. 전체 기업의 **상태 및 검증 보고서 해시와 지표 총 개수**를 비교하지만, 모든 기업의 지표 금액을 일일이 다시 비교하는 방식은 아닙니다.

대상 확장:

```powershell
python scripts/storage/verify_financial_quality_postgres.py --as-of 20261221 --year 2025 --stock-codes 005930 000660 066570
```

DB에 직접 조회할 때는 `dart.financial_metrics` 테이블 대신 **`dart.financial_queryable_metrics` 뷰**를 사용해야 미승인 경고가 노출되지 않습니다.
