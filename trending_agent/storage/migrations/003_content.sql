-- trending_agent/storage/migrations/003_content.sql
-- v0.3: content drafts made from trends (trend content), their review status, publishing and engagement.

CREATE TABLE IF NOT EXISTS content_items (
    id              VARCHAR PRIMARY KEY,                -- 2026-11-28-aaron-rodgers-thread
    day             DATE NOT NULL,
    trend_id        VARCHAR NOT NULL,
    label           VARCHAR NOT NULL,
    format          VARCHAR NOT NULL,                   -- thread | blog | youtube | short | newsletter
    angle           VARCHAR,                            -- search | news | conversation | policy ...
    status          VARCHAR NOT NULL,                   -- draft | needs_fix | approved | published | rejected
    title           VARCHAR,
    body            VARCHAR,                            -- markdown; [n] = source n
    parts           JSON,                               -- thread posts / youtube title options
    pack            JSON,                               -- the fact pack it was written from (headlines, numbers)
    checks          JSON,                               -- problems found by the guard
    method          VARCHAR,                            -- llm | fallback
    model           VARCHAR,
    simhash         UBIGINT,
    path            VARCHAR,                            -- data/content/<day>/<id>.md
    created_at      TIMESTAMPTZ NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL,
    published_at    TIMESTAMPTZ,
    publish_refs    JSON,                               -- {channel: {url, id, uri ...}}
    metrics         JSON,                               -- {channel: {likes, reposts, replies, fetched_at}}
    UNIQUE (day, trend_id, format)
);
