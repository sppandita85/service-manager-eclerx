"""Row shapes for the three tables, plus the enum-ish value sets.

queries.py returns plain dicts (psycopg dict_row); these dataclasses give the UI and
the agent a typed view of a row, and the frozensets below are the single source of
truth for the values the CHECK constraints in 001_create_schema.sql allow.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

CATEGORIES = frozenset({"Network", "Billing", "Access", "Hardware", "Software", "Data"})
SEVERITIES = frozenset({"Low", "Medium", "High", "Critical"})
CHANNELS = frozenset({"Email", "Portal", "Phone", "Chat"})
PRIORITIES = frozenset({"Low", "Medium", "High", "Urgent"})
STATUSES = frozenset({"New", "In Progress", "Resolved", "Escalated"})
MANAGER_ACTIONS = frozenset({"Accepted", "Rejected", "Edited", "Pending"})


@dataclass(frozen=True)
class Issue:
    """A row of issues_resolutions — the knowledge base the agent searches."""

    id: int
    issue_code: str
    category: str
    issue_title: str
    issue_description: str
    symptoms: str
    resolution_steps: str
    severity: str
    avg_resolution_minutes: int
    keywords: list[str]
    created_at: datetime

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> Issue:
        return cls(**{f: row[f] for f in cls.__dataclass_fields__})


@dataclass(frozen=True)
class Request:
    """A row of requests — the incoming queue shown in the left pane."""

    id: int
    request_ref: str
    customer_name: str
    customer_email: str
    channel: str
    subject: str
    body: str
    priority: str
    status: str
    received_at: datetime

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> Request:
        return cls(**{f: row[f] for f in cls.__dataclass_fields__})


@dataclass(frozen=True)
class ResolutionLogEntry:
    """A row of resolution_log — the audit trail of every agent run."""

    id: int
    request_id: int
    matched_issue_id: int | None
    match_score: Decimal | None
    proposed_resolution: str
    agent_confidence: Decimal | None
    manager_action: str
    processing_seconds: Decimal | None
    created_at: datetime

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> ResolutionLogEntry:
        return cls(**{f: row[f] for f in cls.__dataclass_fields__})
