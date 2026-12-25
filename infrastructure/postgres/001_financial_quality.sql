-- 재무데이터 품질 상태와 게시 허용 범위 분리
CREATE SCHEMA IF NOT EXISTS dart;

CREATE TABLE IF NOT EXISTS dart.financial_quality (
    as_of_date DATE NOT NULL,
    bsns_year INTEGER NOT NULL,
    reprt_code VARCHAR(5) NOT NULL,
    corp_code VARCHAR(8) NOT NULL,
    fs_div VARCHAR(3) NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    corp_name TEXT NOT NULL,
    stock_code VARCHAR(6) NOT NULL,
    status VARCHAR(8) NOT NULL CHECK (status IN ('pass', 'warning', 'fail', 'no_data')),
    error_count INTEGER NOT NULL CHECK (error_count >= 0),
    warning_count INTEGER NOT NULL CHECK (warning_count >= 0),
    issues JSONB NOT NULL DEFAULT '[]'::jsonb,
    source_sha256 CHAR(64) NOT NULL,
    source_csv_sha256 CHAR(64),
    standardized_csv_sha256 CHAR(64),
    validation_sha256 CHAR(64) NOT NULL,
    validation_report_path TEXT NOT NULL,
    processed_at_utc TIMESTAMPTZ,
    loaded_at_utc TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (as_of_date, bsns_year, reprt_code, corp_code, fs_div),
    CHECK (status NOT IN ('pass', 'warning') OR standardized_csv_sha256 IS NOT NULL)
);

-- 검증 실패/자료 없음 데이터에는 이 테이블의 지표 행을 생성하지 않음
CREATE TABLE IF NOT EXISTS dart.financial_metrics (
    as_of_date DATE NOT NULL,
    bsns_year INTEGER NOT NULL,
    reprt_code VARCHAR(5) NOT NULL,
    corp_code VARCHAR(8) NOT NULL,
    fs_div VARCHAR(3) NOT NULL,
    metric_code TEXT NOT NULL,
    metric_name TEXT NOT NULL,
    amount NUMERIC(40, 0) NOT NULL,
    currency VARCHAR(3) NOT NULL CHECK (currency = 'KRW'),
    period_basis TEXT NOT NULL CONSTRAINT financial_metrics_period_basis_check
      CHECK (period_basis IN ('annual', 'quarter', 'cumulative', 'period_end')),
    rcept_no VARCHAR(14) NOT NULL,
    sj_div VARCHAR(3) NOT NULL,
    account_id TEXT NOT NULL,
    account_nm TEXT NOT NULL,
    row_sha256 CHAR(64) NOT NULL,
    source_sha256 CHAR(64) NOT NULL,
    PRIMARY KEY (as_of_date, bsns_year, reprt_code, corp_code, fs_div, metric_code, period_basis),
    CONSTRAINT financial_metrics_report_period_check
      CHECK ((reprt_code = '11011') = (period_basis = 'annual')),
    FOREIGN KEY (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
      REFERENCES dart.financial_quality (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
      ON DELETE CASCADE
);

-- 연간 전용으로 만들어진 기존 테이블의 제약 전환
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'dart.financial_metrics'::regclass
          AND conname = 'financial_metrics_report_period_check'
    ) THEN
        ALTER TABLE dart.financial_metrics
            DROP CONSTRAINT financial_metrics_period_basis_check,
            DROP CONSTRAINT financial_metrics_pkey,
            ADD CONSTRAINT financial_metrics_period_basis_check
              CHECK (period_basis IN ('annual', 'quarter', 'cumulative', 'period_end')),
            ADD CONSTRAINT financial_metrics_report_period_check
              CHECK ((reprt_code = '11011') = (period_basis = 'annual')),
            ADD PRIMARY KEY (as_of_date, bsns_year, reprt_code, corp_code, fs_div, metric_code, period_basis);
    END IF;
END $$;

-- 경고 승인은 검증 보고서 해시와 연결하여 보고서 갱신 시 자동 무효화
CREATE TABLE IF NOT EXISTS dart.financial_warning_approval (
    as_of_date DATE NOT NULL,
    bsns_year INTEGER NOT NULL,
    reprt_code VARCHAR(5) NOT NULL,
    corp_code VARCHAR(8) NOT NULL,
    fs_div VARCHAR(3) NOT NULL,
    validation_sha256 CHAR(64) NOT NULL,
    approved_by TEXT NOT NULL CHECK (length(trim(approved_by)) > 0),
    reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    approved_at_utc TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (as_of_date, bsns_year, reprt_code, corp_code, fs_div),
    FOREIGN KEY (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
      REFERENCES dart.financial_quality (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
      ON DELETE CASCADE
);

-- LLM/분석용: 통과와 유효한 승인 경고만 공개
CREATE OR REPLACE VIEW dart.financial_queryable_metrics AS
SELECT m.*, q.corp_name, q.stock_code, q.status AS quality_status
FROM dart.financial_metrics m
JOIN dart.financial_quality q
  USING (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
LEFT JOIN dart.financial_warning_approval a
  USING (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
WHERE q.status = 'pass'
   OR (q.status = 'warning' AND a.validation_sha256 = q.validation_sha256);

-- 실패는 메타데이터/오류 이슈만 특별관리
CREATE OR REPLACE VIEW dart.financial_quarantine AS
SELECT * FROM dart.financial_quality WHERE status = 'fail';

CREATE OR REPLACE VIEW dart.financial_warning_review_queue AS
SELECT q.* FROM dart.financial_quality q
LEFT JOIN dart.financial_warning_approval a
  USING (as_of_date, bsns_year, reprt_code, corp_code, fs_div)
WHERE q.status = 'warning'
  AND (a.validation_sha256 IS NULL OR a.validation_sha256 <> q.validation_sha256);
