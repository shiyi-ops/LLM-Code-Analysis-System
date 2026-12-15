"""Database models for batch evaluation runs and their per-sample rows."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import JSON, Column, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models.review import utcnow


class EvalRun(SQLModel, table=True):
    __tablename__ = "eval_runs"

    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    status: str = Field(default="pending", index=True)  # pending | running | completed | failed
    task_id: str | None = Field(default=None, index=True)
    ground_truth_path: str | None = None

    # Run configuration (fixed at creation time so a resumed run keeps the same
    # comparison protocol and its CSV can be reproduced).
    mode: str = Field(default="B3", index=True)  # B1 | B2 | B3
    source_root: str | None = None
    model: str | None = None
    snapshot_date: str | None = None
    prompt_version: str | None = None
    rule_commit: str | None = None
    semgrep_version: str | None = None
    tier_b_model: str | None = None
    line_tolerance: int = 2
    concurrency: int = 2

    total_samples: int = 0
    output_dir: str | None = None
    csv_path: str | None = None
    metadata_json: dict | None = Field(default=None, sa_column=Column(JSON))
    metrics_json: dict | None = Field(default=None, sa_column=Column(JSON))
    error: str | None = None

    created_at: datetime = Field(default_factory=utcnow, index=True)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class EvalSample(SQLModel, table=True):
    """One sample of an evaluation run; completed rows survive restarts."""

    __tablename__ = "eval_samples"
    __table_args__ = (
        UniqueConstraint("eval_id", "sample_id", name="uq_eval_sample"),
    )

    id: int | None = Field(default=None, primary_key=True)
    eval_id: str = Field(default=None, index=True, foreign_key="eval_runs.id")
    sample_id: str = Field(index=True)
    file: str | None = None
    status: str = Field(default="pending", index=True)  # pending | running | completed | failed
    error: str | None = None
    metrics_json: dict | None = Field(default=None, sa_column=Column(JSON))
    counts_json: dict | None = Field(default=None, sa_column=Column(JSON))
    details_json: dict | None = Field(default=None, sa_column=Column(JSON))

    created_at: datetime = Field(default_factory=utcnow, index=True)
    started_at: datetime | None = None
    finished_at: datetime | None = None
