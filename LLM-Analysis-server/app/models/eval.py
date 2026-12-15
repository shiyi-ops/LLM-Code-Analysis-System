"""Database model for an evaluation run (batch metrics placeholder)."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

from app.models.review import utcnow


class EvalRun(SQLModel, table=True):
    __tablename__ = "eval_runs"

    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    status: str = Field(default="pending", index=True)  # pending | running | completed | failed
    task_id: str | None = Field(default=None, index=True)
    ground_truth_path: str | None = None
    metrics_json: dict | None = Field(default=None, sa_column=Column(JSON))
    error: str | None = None

    created_at: datetime = Field(default_factory=utcnow, index=True)
    finished_at: datetime | None = None
