-- trending_agent/storage/migrations/002_v2_intelligence.sql
-- v0.2: detector + forecast per trend, analyst briefings, review log in the database.

-- Extra per-trend data written by detect() next to the trends row
CREATE TABLE IF NOT EXISTS trend_meta (
    trend_id        VARCHAR PRIMARY KEY,
    detector        VARCHAR NOT NULL DEFAULT 'spike',   -- spike | new | tracked | coldstart | breakout
    provisional     BOOLEAN NOT NULL DEFAULT FALSE,     -- judged on a borrowed baseline
    forecast        JSON,                               -- outlook, growth_7d, next_days, confidence
    signals         JSON,                               -- lift, momentum, spread path ...
    updated_at      TIMESTAMPTZ NOT NULL
);

-- LLM (or plain) analyst notes, one per trend per day
CREATE TABLE IF NOT EXISTS briefings (
    day             DATE NOT NULL,
    trend_id        VARCHAR NOT NULL,
    method          VARCHAR NOT NULL,                   -- llm | fallback
    analysis        JSON NOT NULL,                      -- what, why_now, drivers, angle, watch_next, confidence
    created_at      TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (day, trend_id)
);

-- Daily review answers (dashboard buttons; synced into docs/REVIEW_LOG.md)
CREATE TABLE IF NOT EXISTS reviews (
    day             DATE NOT NULL,
    trend_id        VARCHAR NOT NULL,
    label           VARCHAR NOT NULL,
    rank            INTEGER,
    score           DOUBLE,
    is_real         VARCHAR,                            -- y | n | NULL
    seen_elsewhere  VARCHAR,                            -- y | n | NULL
    acted_on        VARCHAR,                            -- y | n | NULL
    notes           VARCHAR DEFAULT '',
    updated_at      TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (day, trend_id)
);
