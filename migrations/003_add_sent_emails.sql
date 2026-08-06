-- 003_add_sent_emails.sql — audit of resolution emails "sent" to customers.
--
-- No real delivery happens anywhere in this app — it runs fully offline, per the
-- project's constraint of no external API calls. When a manager Accepts or
-- Edits & Accepts a resolution, app.ui.resolution_panel logs a row here recording
-- exactly what would have gone out. The Sent Emails tab reads this table.
--
-- Idempotent like the earlier migrations: IF NOT EXISTS throughout.

CREATE TABLE IF NOT EXISTS sent_emails (
    id                SERIAL PRIMARY KEY,
    request_id        INTEGER     NOT NULL REFERENCES requests (id) ON DELETE CASCADE,
    resolution_log_id INTEGER     NOT NULL REFERENCES resolution_log (id) ON DELETE CASCADE,
    recipient_name    TEXT        NOT NULL,
    recipient_email   TEXT        NOT NULL,
    subject           TEXT        NOT NULL,
    body              TEXT        NOT NULL,
    sent_at           TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT sent_emails_body_not_blank
        CHECK (length(btrim(body)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_sent_emails_sent_at   ON sent_emails (sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_sent_emails_request_id ON sent_emails (request_id);
