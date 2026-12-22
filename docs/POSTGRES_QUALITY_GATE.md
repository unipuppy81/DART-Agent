# PostgreSQL 재무데이터 품질 게이트

## 원칙

- `pass`: 지표 저장 및 분석용 뷰 공개
- `warning`: 지표 저장, 담당자 승인 전 분석용 뷰에서 제외
- `fail`: 상태·오류 내용만 저장, 지표 게시 금지(특별관리)
- `no_data`: 자료 부재 상태만 저장
- RAW/STAGING/CURATED와 기존 검증 JSON은 변경하지 않음
- 기업 고유번호·사업연도·보고서 코드·연결/별도·상장기준일별로 상태 관리
- 각 적재 전에 수집/검증 원본 및 CSV 해시 확인. 불일치 시 DB 적재 전 중단
- 외화 재무제표는 현재 원화 전용 지표 스키마에 넣지 않음. 외화 지원은 별도 단계에서 처리

## 준비

PostgreSQL 데이터베이스와 접근 가능한 계정을 먼저 준비합니다. Python 의존성 추가:

```powershell
pip install "psycopg[binary]>=3.2,<4"
```

환경변수 `DART_DATABASE_URL` 설정(암호는 Git에 커밋하지 않음):

```powershell
$env:DART_DATABASE_URL = "postgresql://사용자:비밀번호@localhost:5432/dart"
```

## 사전검사 (DB 변경 없음)

```powershell
python scripts/storage/load_financial_quality_postgres.py --as-of 20261221 --year 2025
```

사전검사가 통과하면 모든 기업과 CFS/OFS 검증 JSON, 수집 원본 해시, 표준 CSV 해시를 확인합니다.

## 실제 적재

```powershell
python scripts/storage/load_financial_quality_postgres.py --as-of 20261221 --year 2025 --execute
```

최초 실행 시 `infrastructure/postgres/001_financial_quality.sql`을 적용합니다. 재실행해도 같은 작업 키를 갱신하므로 중복 지표가 생기지 않습니다. 작업별 트랜잭션으로 실패 시 현재 작업의 상태·지표 변경을 롤백합니다. 적재 도중 중단된 경우 같은 명령으로 재개할 수 있습니다. 실DB 통합 테스트는 PostgreSQL 연결 후 별도 수행해야 합니다.

## 조회

```sql
-- LLM 및 일반 분석 전용 (검증 pass + 승인된 warning)
SELECT * FROM dart.financial_queryable_metrics
WHERE corp_code = '00126380' AND bsns_year = 2025 AND fs_div = 'CFS';

-- 특별관리 대상 (이번 수집 기준 49건)
SELECT corp_name, stock_code, fs_div, issues
FROM dart.financial_quarantine
WHERE as_of_date = DATE '2026-12-21' AND bsns_year = 2025;

-- 경고 승인 대기
SELECT corp_name, stock_code, fs_div, issues
FROM dart.financial_warning_review_queue
WHERE as_of_date = DATE '2026-12-21' AND bsns_year = 2025;
```

**LLM이 `financial_metrics` 테이블을 직접 조회하도록 연결하지 않습니다.** 분석은 반드시 `financial_queryable_metrics` 뷰를 사용합니다. 운영 DB에서는 LLM 조회 계정의 기본 테이블 접근 권한을 제거하고 뷰 SELECT만 허용해야 합니다.

## 경고 개별 승인

승인 전 `financial_warning_review_queue.issues`를 검토하고 담당자와 사유를 남깁니다.

```sql
-- 예시: 해당 기업·재무기준의 경고 내용을 검토한 후에만 실행
INSERT INTO dart.financial_warning_approval (
  as_of_date, bsns_year, reprt_code, corp_code, fs_div,
  validation_sha256, approved_by, reason
)
SELECT as_of_date, bsns_year, reprt_code, corp_code, fs_div,
       validation_sha256, '검토자ID', '검토 근거'
FROM dart.financial_quality
WHERE as_of_date = DATE '2026-12-21'
  AND bsns_year = 2025 AND reprt_code = '11011'
  AND corp_code = '검토대상고유번호' AND fs_div = 'CFS' AND status = 'warning'
ON CONFLICT (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
DO UPDATE SET validation_sha256 = EXCLUDED.validation_sha256,
              approved_by = EXCLUDED.approved_by, reason = EXCLUDED.reason,
              approved_at_utc = NOW();
```

검증 JSON이 바뀌면 해시가 변경되어 기존 승인은 자동으로 무효화됩니다. 검증 실패 49건을 임의로 통과시키거나 원본 값을 수정하지 않습니다.

## 남은 작업

- `fail` 49건의 원본 공시·매핑 충돌·외화 문제 별도 진단 및 재검증
- `warning` 146건의 개별 검토와 승인
- PostgreSQL 읽기 전용 계정·권한 및 LLM 질의 모듈 연결

## LLM 계정 접근 제한

운영 환경에서는 기본 테이블 접근 권한을 부여하지 말고, 읽기 전용 뷰만 허용합니다.

```sql
-- 사전에 dart_llm_reader 역할을 생성한 후 권한 부여
GRANT USAGE ON SCHEMA dart TO dart_llm_reader;
GRANT SELECT ON dart.financial_queryable_metrics TO dart_llm_reader;
```

LLM 계정에 `dart.financial_metrics`, `dart.financial_quality`, `dart.financial_warning_approval` 직접 SELECT 권한을 부여하지 마세요.
