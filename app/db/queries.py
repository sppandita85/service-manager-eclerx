"""Every SQL statement the application issues.

Nothing outside this module writes SQL — the agent nodes and the UI call these
functions. All values are passed as psycopg parameters; there is no f-string
interpolation of user input anywhere in this file.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import psycopg

from app.config import get_settings
from app.db.connection import get_conn

# ---------------------------------------------------------------------------
# Request queue
# ---------------------------------------------------------------------------

_QUEUE_SQL = """
SELECT id, request_ref, customer_name, customer_email, channel, subject, body,
       priority, status, received_at
FROM requests
WHERE (%(statuses)s::text[]   IS NULL OR status   = ANY(%(statuses)s::text[]))
  AND (%(priorities)s::text[] IS NULL OR priority = ANY(%(priorities)s::text[]))
  AND (%(channels)s::text[]   IS NULL OR channel  = ANY(%(channels)s::text[]))
ORDER BY received_at DESC, id DESC
LIMIT %(limit)s
"""


def _as_array(values: list[str] | None) -> list[str] | None:
    """Empty selection means 'no filter', not 'match nothing' — the UI sends an
    empty list when the manager clears a filter, and the queue should stay full."""
    return list(values) if values else None


def fetch_requests(
    statuses: list[str] | None = None,
    priorities: list[str] | None = None,
    channels: list[str] | None = None,
    limit: int = 200,
    conn: psycopg.Connection | None = None,
) -> list[dict[str, Any]]:
    """The queue for the left pane, newest first.

    Filters are passed as text[] parameters and compared with = ANY, so a value
    like "New'; DROP TABLE requests--" is only ever an array element, never SQL.
    """
    params = {
        "statuses": _as_array(statuses),
        "priorities": _as_array(priorities),
        "channels": _as_array(channels),
        "limit": limit,
    }
    return _fetch_all(_QUEUE_SQL, params, conn)


def fetch_request(request_id: int, conn: psycopg.Connection | None = None) -> dict[str, Any] | None:
    sql = """
        SELECT id, request_ref, customer_name, customer_email, channel, subject, body,
               priority, status, received_at
        FROM requests WHERE id = %s
    """
    rows = _fetch_all(sql, (request_id,), conn)
    return rows[0] if rows else None


def update_request_status(
    request_id: int, status: str, conn: psycopg.Connection | None = None
) -> bool:
    """Move a request through the workflow. Returns False if the id does not exist.

    The value is parameterised and the CHECK constraint in migration 001 is the
    backstop — an invalid status raises rather than silently writing.
    """
    sql = "UPDATE requests SET status = %s WHERE id = %s"
    return _execute(sql, (status, request_id), conn) > 0


# ---------------------------------------------------------------------------
# Knowledge base search
# ---------------------------------------------------------------------------

# Three independent signals, combined into one weighted match_score.
#
#   fts   — ts_rank_cd of the weighted search_document (title A, symptoms B,
#           description C) against a tsquery built by OR-ing the search terms.
#           It must be an OR: plainto_tsquery on a whole request body ANDs every
#           word together, which matches no document at all and silently zeroes
#           the strongest signal. Each term is passed through plainto_tsquery
#           individually — that function safely normalises arbitrary text into
#           quoted lexemes — and the results are joined with '|', so no term ever
#           reaches the parser unescaped. Normalisation flag 34 is 2|32: divide by
#           document length, then map into 0..1. The length division is what makes
#           the signal discriminate — with flag 32 alone, matching one common word
#           like "email" scores 0.58 against every document that contains it, so
#           spam outranked real matches.
#   kw    — fraction of the caller's search terms that appear in keywords[].
#   trgm  — fraction of terms that fuzzily hit the plain-text mirror, using
#           word_similarity(term, document), which scores a term against the most
#           similar extent of the document rather than against the whole string.
#           This is what survives customer misspellings: word_similarity scores
#           'printr' against a document containing 'printer' at 0.71 and an
#           unrelated word at exactly 0, where similarity() over the full body
#           returns noise in the 0.2 range for every row.
#
# Weights, the fuzzy-hit floor and the candidate count all come from .env.
_SEARCH_SQL = """
WITH p AS (
    SELECT %(terms)s::text[] AS terms, %(query_text)s::text AS qtext
),
q AS (
    SELECT p.terms, p.qtext,
           COALESCE(
               NULLIF(
                   (SELECT string_agg(pq::text, ' | ')
                    FROM (SELECT plainto_tsquery('english', t) AS pq
                          FROM unnest(p.terms) AS t) x
                    WHERE pq::text <> ''),
                   ''
               )::tsquery,
               plainto_tsquery('english', p.qtext)
           ) AS tsq
    FROM p
)
SELECT i.id, i.issue_code, i.category, i.issue_title, i.issue_description,
       i.symptoms, i.resolution_steps, i.severity, i.avg_resolution_minutes,
       i.keywords, i.created_at,
       ROUND(fts_score::numeric,  4) AS fts_score,
       ROUND(kw_score::numeric,   4) AS keyword_score,
       ROUND(trgm_score::numeric, 4) AS trgm_score,
       ROUND((  %(w_fts)s::float8  * fts_score
              + %(w_kw)s::float8   * kw_score
              + %(w_trgm)s::float8 * trgm_score)::numeric, 4) AS match_score
FROM (
    SELECT i.*,
           CASE WHEN q.tsq IS NULL OR q.tsq = ''::tsquery THEN 0.0
                ELSE ts_rank_cd(i.search_document, q.tsq, 34) END AS fts_score,
           CASE WHEN cardinality(q.terms) = 0 THEN 0.0
                ELSE cardinality(ARRAY(SELECT unnest(i.keywords) INTERSECT SELECT unnest(q.terms)))
                     ::float8 / cardinality(q.terms)::float8 END AS kw_score,
           CASE WHEN cardinality(q.terms) = 0
                THEN similarity(i.trgm_document, q.qtext)::float8
                ELSE (SELECT count(*) FROM unnest(q.terms) AS t
                      WHERE word_similarity(t, i.trgm_document) >= %(trgm_min)s)
                     ::float8 / cardinality(q.terms)::float8 END AS trgm_score
    FROM issues_resolutions i CROSS JOIN q
) i
ORDER BY match_score DESC, i.issue_code ASC
LIMIT %(top_n)s
"""


def search_issues(
    query_text: str,
    terms: list[str] | None = None,
    top_n: int | None = None,
    conn: psycopg.Connection | None = None,
) -> list[dict[str, Any]]:
    """Top-N knowledge-base candidates for a request, best first.

    query_text is the customer's problem statement; terms are the candidate search
    terms the agent pulled out of it. Both are optional in the sense that an empty
    string or empty list degrades the corresponding signal to zero rather than
    raising — a blank request body must not crash the graph.

    Every returned row carries its three component sub-scores alongside the
    combined match_score, so the UI can explain *why* something matched.
    """
    settings = get_settings()
    params = {
        "query_text": query_text or "",
        "terms": [t.lower() for t in (terms or [])],
        "w_fts": settings.search_weight_fts,
        "w_kw": settings.search_weight_keyword,
        "w_trgm": settings.search_weight_trgm,
        "trgm_min": settings.search_trgm_min,
        "top_n": top_n if top_n is not None else settings.search_top_n,
    }
    return _fetch_all(_SEARCH_SQL, params, conn)


def fetch_issue(issue_id: int, conn: psycopg.Connection | None = None) -> dict[str, Any] | None:
    sql = """
        SELECT id, issue_code, category, issue_title, issue_description, symptoms,
               resolution_steps, severity, avg_resolution_minutes, keywords, created_at
        FROM issues_resolutions WHERE id = %s
    """
    rows = _fetch_all(sql, (issue_id,), conn)
    return rows[0] if rows else None


def count_issues(conn: psycopg.Connection | None = None) -> int:
    return _fetch_all("SELECT count(*) AS n FROM issues_resolutions", None, conn)[0]["n"]


# ---------------------------------------------------------------------------
# Resolution log
# ---------------------------------------------------------------------------


def insert_resolution_log(
    request_id: int,
    matched_issue_id: int | None,
    match_score: float | Decimal | None,
    proposed_resolution: str,
    agent_confidence: float | Decimal | None,
    manager_action: str = "Pending",
    processing_seconds: float | Decimal | None = None,
    conn: psycopg.Connection | None = None,
) -> int:
    """Record one agent run. Returns the new log id."""
    sql = """
        INSERT INTO resolution_log
            (request_id, matched_issue_id, match_score, proposed_resolution,
             agent_confidence, manager_action, processing_seconds)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id
    """
    params = (
        request_id,
        matched_issue_id,
        match_score,
        proposed_resolution,
        agent_confidence,
        manager_action,
        processing_seconds,
    )
    return _fetch_all(sql, params, conn)[0]["id"]


def set_manager_action(
    log_id: int,
    manager_action: str,
    proposed_resolution: str | None = None,
    conn: psycopg.Connection | None = None,
) -> bool:
    """Record the manager verdict on a logged run.

    proposed_resolution is only supplied by "Edit & Accept", where the manager's
    edited text replaces the agent's — COALESCE leaves it untouched otherwise.
    """
    sql = """
        UPDATE resolution_log
        SET manager_action = %s,
            proposed_resolution = COALESCE(%s, proposed_resolution)
        WHERE id = %s
    """
    return _execute(sql, (manager_action, proposed_resolution, log_id), conn) > 0


def fetch_resolution_log(
    log_id: int, conn: psycopg.Connection | None = None
) -> dict[str, Any] | None:
    sql = """
        SELECT id, request_id, matched_issue_id, match_score, proposed_resolution,
               agent_confidence, manager_action, processing_seconds, created_at
        FROM resolution_log WHERE id = %s
    """
    rows = _fetch_all(sql, (log_id,), conn)
    return rows[0] if rows else None


def fetch_logs_for_request(
    request_id: int, conn: psycopg.Connection | None = None
) -> list[dict[str, Any]]:
    """Every agent run against one request, newest first."""
    sql = """
        SELECT l.id, l.request_id, l.matched_issue_id, l.match_score,
               l.proposed_resolution, l.agent_confidence, l.manager_action,
               l.processing_seconds, l.created_at,
               i.issue_code, i.issue_title
        FROM resolution_log l
        LEFT JOIN issues_resolutions i ON i.id = l.matched_issue_id
        WHERE l.request_id = %s
        ORDER BY l.created_at DESC, l.id DESC
    """
    return _fetch_all(sql, (request_id,), conn)


def queue_counts(conn: psycopg.Connection | None = None) -> dict[str, int]:
    """Requests per status, for the queue header."""
    rows = _fetch_all("SELECT status, count(*) AS n FROM requests GROUP BY status", None, conn)
    return {r["status"]: r["n"] for r in rows}


# ---------------------------------------------------------------------------
# Sent emails
#
# No real delivery — this app runs fully offline. app.ui.resolution_panel logs a
# row here the moment a manager Accepts or Edits & Accepts a resolution, preserving
# exactly what would have gone out to the customer.
# ---------------------------------------------------------------------------


def insert_sent_email(
    request_id: int,
    resolution_log_id: int,
    recipient_name: str,
    recipient_email: str,
    subject: str,
    body: str,
    conn: psycopg.Connection | None = None,
) -> int:
    sql = """
        INSERT INTO sent_emails
            (request_id, resolution_log_id, recipient_name, recipient_email, subject, body)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
    """
    params = (request_id, resolution_log_id, recipient_name, recipient_email, subject, body)
    return _fetch_all(sql, params, conn)[0]["id"]


def fetch_sent_emails(
    limit: int = 200, conn: psycopg.Connection | None = None
) -> list[dict[str, Any]]:
    """Every sent email, newest first, for the Sent Emails tab."""
    sql = """
        SELECT e.id, e.request_id, e.resolution_log_id, e.recipient_name,
               e.recipient_email, e.subject, e.body, e.sent_at, r.request_ref
        FROM sent_emails e
        JOIN requests r ON r.id = e.request_id
        ORDER BY e.sent_at DESC, e.id DESC
        LIMIT %s
    """
    return _fetch_all(sql, (limit,), conn)


def fetch_sent_emails_for_request(
    request_id: int, conn: psycopg.Connection | None = None
) -> list[dict[str, Any]]:
    sql = """
        SELECT id, request_id, resolution_log_id, recipient_name, recipient_email,
               subject, body, sent_at
        FROM sent_emails
        WHERE request_id = %s
        ORDER BY sent_at DESC, id DESC
    """
    return _fetch_all(sql, (request_id,), conn)


def count_sent_emails(conn: psycopg.Connection | None = None) -> int:
    return _fetch_all("SELECT count(*) AS n FROM sent_emails", None, conn)[0]["n"]


# ---------------------------------------------------------------------------
# Execution helpers
# ---------------------------------------------------------------------------
#
# Each public function takes an optional `conn`. When given one it runs on that
# connection and does not commit — which is what lets the test suite wrap a whole
# test in a transaction and roll it back, and what lets the agent write several
# rows atomically. When omitted, it borrows a pooled connection that commits on
# clean exit.


def _fetch_all(sql: str, params: Any, conn: psycopg.Connection | None) -> list[dict[str, Any]]:
    if conn is not None:
        return conn.execute(sql, params).fetchall()
    with get_conn() as owned:
        return owned.execute(sql, params).fetchall()


def _execute(sql: str, params: Any, conn: psycopg.Connection | None) -> int:
    if conn is not None:
        return conn.execute(sql, params).rowcount
    with get_conn() as owned:
        return owned.execute(sql, params).rowcount
