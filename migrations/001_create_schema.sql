-- 001_create_schema.sql — tables, constraints, indexes and search columns.
--
-- Idempotent: every statement is IF NOT EXISTS or guarded, so re-running this file
-- against an already-migrated database is a no-op rather than an error.

-- Trigram similarity, used as the typo-tolerant fallback signal in the search.
CREATE EXTENSION IF NOT EXISTS pg_trgm;


-- ---------------------------------------------------------------------------
-- issues_resolutions — the knowledge base the agent searches.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS issues_resolutions (
    id                     SERIAL PRIMARY KEY,
    issue_code             TEXT        NOT NULL UNIQUE,
    category               TEXT        NOT NULL,
    issue_title            TEXT        NOT NULL,
    issue_description      TEXT        NOT NULL,
    symptoms               TEXT        NOT NULL,
    resolution_steps       TEXT        NOT NULL,
    severity               TEXT        NOT NULL,
    avg_resolution_minutes INTEGER     NOT NULL,
    keywords               TEXT[]      NOT NULL DEFAULT '{}',
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT issues_category_valid
        CHECK (category IN ('Network', 'Billing', 'Access', 'Hardware', 'Software', 'Data')),
    CONSTRAINT issues_severity_valid
        CHECK (severity IN ('Low', 'Medium', 'High', 'Critical')),
    CONSTRAINT issues_minutes_positive
        CHECK (avg_resolution_minutes > 0),
    CONSTRAINT issues_resolution_steps_not_blank
        CHECK (length(btrim(resolution_steps)) > 0)
);

-- Weighted full-text document. A STORED generated column rather than an expression
-- index so the ts_rank_cd in queries.search_issues reads one column instead of
-- rebuilding three tsvectors per row per query. The two-argument to_tsvector with a
-- literal regconfig is IMMUTABLE, which generated columns require.
ALTER TABLE issues_resolutions
    ADD COLUMN IF NOT EXISTS search_document tsvector
    GENERATED ALWAYS AS (
        setweight(to_tsvector('english', coalesce(issue_title, '')),       'A') ||
        setweight(to_tsvector('english', coalesce(symptoms, '')),          'B') ||
        setweight(to_tsvector('english', coalesce(issue_description, '')), 'C')
    ) STORED;

-- Plain-text mirror of the same fields, for the pg_trgm similarity() fallback that
-- catches misspellings full-text search tokenises straight past.
ALTER TABLE issues_resolutions
    ADD COLUMN IF NOT EXISTS trgm_document text
    GENERATED ALWAYS AS (
        coalesce(issue_title, '') || ' ' ||
        coalesce(symptoms, '') || ' ' ||
        coalesce(issue_description, '')
    ) STORED;

CREATE INDEX IF NOT EXISTS idx_issues_keywords_gin
    ON issues_resolutions USING GIN (keywords);
CREATE INDEX IF NOT EXISTS idx_issues_search_document_gin
    ON issues_resolutions USING GIN (search_document);
CREATE INDEX IF NOT EXISTS idx_issues_trgm_document
    ON issues_resolutions USING GIN (trgm_document gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_issues_category
    ON issues_resolutions (category);


-- ---------------------------------------------------------------------------
-- requests — the incoming queue shown in the UI.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS requests (
    id             SERIAL PRIMARY KEY,
    request_ref    TEXT        NOT NULL UNIQUE,
    customer_name  TEXT        NOT NULL,
    customer_email TEXT        NOT NULL,
    channel        TEXT        NOT NULL,
    subject        TEXT        NOT NULL,
    body           TEXT        NOT NULL,
    priority       TEXT        NOT NULL,
    status         TEXT        NOT NULL DEFAULT 'New',
    received_at    TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT requests_channel_valid
        CHECK (channel IN ('Email', 'Portal', 'Phone', 'Chat')),
    CONSTRAINT requests_priority_valid
        CHECK (priority IN ('Low', 'Medium', 'High', 'Urgent')),
    CONSTRAINT requests_status_valid
        CHECK (status IN ('New', 'In Progress', 'Resolved', 'Escalated'))
);

CREATE INDEX IF NOT EXISTS idx_requests_status      ON requests (status);
CREATE INDEX IF NOT EXISTS idx_requests_received_at ON requests (received_at DESC);
-- The queue filters on all three facets at once, so support the common combination.
CREATE INDEX IF NOT EXISTS idx_requests_queue
    ON requests (status, priority, channel, received_at DESC);


-- ---------------------------------------------------------------------------
-- resolution_log — audit of every agent run and the manager's verdict on it.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS resolution_log (
    id                  SERIAL PRIMARY KEY,
    request_id          INTEGER     NOT NULL REFERENCES requests (id) ON DELETE CASCADE,
    matched_issue_id    INTEGER     NULL REFERENCES issues_resolutions (id) ON DELETE SET NULL,
    match_score         NUMERIC(6, 4),
    proposed_resolution TEXT        NOT NULL,
    agent_confidence    NUMERIC(4, 3),
    manager_action      TEXT        NOT NULL DEFAULT 'Pending',
    processing_seconds  NUMERIC(8, 3),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT log_manager_action_valid
        CHECK (manager_action IN ('Accepted', 'Rejected', 'Edited', 'Pending')),
    CONSTRAINT log_confidence_range
        CHECK (agent_confidence IS NULL OR agent_confidence BETWEEN 0 AND 1)
);

CREATE INDEX IF NOT EXISTS idx_log_request_id ON resolution_log (request_id);
CREATE INDEX IF NOT EXISTS idx_log_created_at ON resolution_log (created_at DESC);
