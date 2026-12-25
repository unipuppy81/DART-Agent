-- 증자·감자·사채·자기주식 사건. 정정은 최종 공시 한 건으로 저장
CREATE SCHEMA IF NOT EXISTS dart;

CREATE TABLE IF NOT EXISTS dart.corporate_events (
    rcept_no VARCHAR(14) NOT NULL,
    kind TEXT NOT NULL,
    corp_code VARCHAR(8) NOT NULL,
    corp_name TEXT NOT NULL,
    happened_on DATE NOT NULL,
    decided_on DATE,
    first_filed_on DATE,
    filed_on DATE NOT NULL,
    amount NUMERIC(40, 0),
    shares NUMERIC(40, 0),
    price NUMERIC(40, 4),
    percent NUMERIC(20, 4),
    method TEXT NOT NULL DEFAULT '',
    purpose TEXT NOT NULL DEFAULT '',
    start_on DATE,
    end_on DATE,
    issues TEXT[] NOT NULL DEFAULT '{}',
    details JSONB NOT NULL,
    source_sha256 CHAR(64) NOT NULL,
    loaded_at_utc TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (rcept_no, kind)
);

CREATE INDEX IF NOT EXISTS corporate_events_company ON dart.corporate_events (corp_code, happened_on DESC);
CREATE INDEX IF NOT EXISTS corporate_events_kind ON dart.corporate_events (kind, happened_on DESC);

-- 수집이 끝난 기간. 이 기간에 없는 사건만 '없다'고 답함
CREATE TABLE IF NOT EXISTS dart.corporate_event_coverage (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    start_on DATE NOT NULL,
    end_on DATE NOT NULL,
    company_count INTEGER NOT NULL,
    event_count INTEGER NOT NULL,
    loaded_at_utc TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
