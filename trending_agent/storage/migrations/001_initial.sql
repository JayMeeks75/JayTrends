-- trending_agent/storage/migrations/001_initial.sql
-- Initial tables: signals, terms, term_obs, trends, trend_history, source_runs
-- DuckDB dialect. Applied once by storage/db.py (tracked in schema_migrations).

-- One row per collected item (post, article, repo, chart entry ...)
CREATE TABLE IF NOT EXISTS signals (
    id              VARCHAR PRIMARY KEY,          -- sha1(source | native id or url)
    source          VARCHAR NOT NULL,
    category        VARCHAR NOT NULL,
    fetched_at      TIMESTAMPTZ NOT NULL,
    published_at    TIMESTAMPTZ,
    title           VARCHAR,
    text            VARCHAR,
    url             VARCHAR,
    canonical_url   VARCHAR,                      -- tracking params stripped
    simhash         UBIGINT,                      -- 64-bit near-duplicate fingerprint
    lang            VARCHAR DEFAULT 'und',
    region          VARCHAR DEFAULT 'global',
    metrics         JSON,                         -- {"score": 120, "comments": 40}
    raw_ref         VARCHAR                       -- pointer into data/raw
);
CREATE INDEX IF NOT EXISTS idx_signals_source_time ON signals (source, fetched_at);
CREATE INDEX IF NOT EXISTS idx_signals_published   ON signals (published_at);
CREATE INDEX IF NOT EXISTS idx_signals_canonical   ON signals (canonical_url);

-- Canonical terms (after alias merging)
CREATE TABLE IF NOT EXISTS terms (
    term_id         VARCHAR PRIMARY KEY,          -- normalized key, e.g. "gpt-5"
    label           VARCHAR NOT NULL,             -- display form, e.g. "GPT-5"
    kind            VARCHAR DEFAULT 'keyword',    -- entity | keyword | hashtag | package ...
    first_seen      TIMESTAMPTZ NOT NULL,
    last_seen       TIMESTAMPTZ NOT NULL
);

-- Term counts per source per time bucket (the time series detection runs on)
CREATE TABLE IF NOT EXISTS term_obs (
    term_id           VARCHAR NOT NULL,
    source            VARCHAR NOT NULL,
    bucket_size       VARCHAR NOT NULL,           -- '1h' | '1d'
    bucket_start      TIMESTAMPTZ NOT NULL,
    count             INTEGER NOT NULL DEFAULT 0,
    weighted_count    DOUBLE  NOT NULL DEFAULT 0,
    sample_signal_ids JSON,                       -- up to 10 example signal ids
    PRIMARY KEY (term_id, source, bucket_size, bucket_start)
);
CREATE INDEX IF NOT EXISTS idx_term_obs_bucket ON term_obs (bucket_size, bucket_start);

-- Current state of each detected trend
CREATE TABLE IF NOT EXISTS trends (
    trend_id        VARCHAR PRIMARY KEY,
    label           VARCHAR NOT NULL,
    terms           JSON,
    first_seen      TIMESTAMPTZ NOT NULL,
    last_seen       TIMESTAMPTZ NOT NULL,
    lifecycle_stage VARCHAR NOT NULL DEFAULT 'emerging',
    score           DOUBLE  NOT NULL DEFAULT 0,
    max_z           DOUBLE  DEFAULT 0,
    velocity        DOUBLE  DEFAULT 0,
    sources         JSON,
    categories      JSON,
    regions         JSON,
    summary         VARCHAR DEFAULT '',
    evidence_urls   JSON,
    updated_at      TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trends_score ON trends (score);

-- Score snapshots over time (sparklines, follow-up checks for the review log)
CREATE TABLE IF NOT EXISTS trend_history (
    trend_id        VARCHAR NOT NULL,
    as_of           TIMESTAMPTZ NOT NULL,
    score           DOUBLE NOT NULL,
    lifecycle_stage VARCHAR NOT NULL,
    PRIMARY KEY (trend_id, as_of)
);

-- One row per collector run (source health table)
CREATE SEQUENCE IF NOT EXISTS seq_source_runs START 1;
CREATE TABLE IF NOT EXISTS source_runs (
    run_id          BIGINT PRIMARY KEY DEFAULT nextval('seq_source_runs'),
    source          VARCHAR NOT NULL,
    category        VARCHAR NOT NULL,
    started_at      TIMESTAMPTZ NOT NULL,
    elapsed_s       DOUBLE,
    status          VARCHAR NOT NULL,             -- ok | skipped | error | circuit_open
    error           VARCHAR,
    signal_count    INTEGER DEFAULT 0,
    new_count       INTEGER DEFAULT 0,
    requests        INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_source_runs_source ON source_runs (source, started_at);
