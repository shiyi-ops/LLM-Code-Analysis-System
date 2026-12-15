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
    source_kind: str = "upload"  # upload | path
    source_path: str = ""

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

    created_at: datetime = Field(default_factory=utcnow, index=True)
    started_at: datetime | None = None
    finished_at: datetime | None = None
