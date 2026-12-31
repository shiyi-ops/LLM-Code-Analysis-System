"""Database model for a single review task."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ReviewTask(SQLModel, table=True):
    __tablename__ = "review_tasks"

    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    filename: str = Field(index=True)
    source_kind: str = "upload"  # upload | path | replay
    source_path: str = ""
    batch_id: str | None = Field(default=None, index=True)
    disabled_rule_ids: list[str] | None = Field(default=None, sa_column=Column(JSON))
    replay: bool = Field(default=False, index=True)

    # Diff-filtered review mode (review_mode == "file" keeps the old behaviour).
    review_mode: str = Field(default="file", index=True)  # file | diff
    repo_root: str | None = None
    diff_context_lines: int | None = None
    diff_patch_path: str | None = None
    diff_base: str | None = None
    diff_head: str | None = None
    diff_json: dict | None = Field(default=None, sa_column=Column(JSON))

    status: str = Field(default="pending", index=True)  # pending | running | completed | failed
    model: str | None = None
    run_id: str | None = Field(default=None, index=True)
    run_dir: str | None = None

    evidence_count: int = 0
    finding_count: int = 0
    duration_ms: int | None = None
    error: str | None = None

    # Snapshot of the core artifacts, kept in SQLite for fast history queries.
    result_json: dict | None = Field(default=None, sa_column=Column(JSON))
    validation_json: dict | None = Field(default=None, sa_column=Column(JSON))
    meta_json: dict | None = Field(default=None, sa_column=Column(JSON))

    # Tier B: independent, evidence-free supplementary review.  It is stored
    # separately from Tier A and never contributes to Tier A metrics.
    tier_b_status: str | None = Field(default="pending", index=True)
    tier_b_model: str | None = None
    tier_b_json: dict | None = Field(default=None, sa_column=Column(JSON))
    tier_b_error: str | None = None
    tier_b_duration_ms: int | None = None
    tier_b_started_at: datetime | None = None
    tier_b_finished_at: datetime | None = None

    created_at: datetime = Field(default_factory=utcnow, index=True)
    started_at: datetime | None = None
    finished_at: datetime | None = None
