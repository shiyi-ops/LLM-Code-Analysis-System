"""SQLite/SQLModel engine and session helpers."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import event, inspect, text
from sqlmodel import Session, SQLModel, create_engine

from app.core.config import settings

_is_sqlite = settings.database_url.startswith("sqlite")
_connect_args = {"check_same_thread": False} if _is_sqlite else {}

engine = create_engine(
    settings.database_url,
    connect_args=_connect_args,
    echo=settings.debug,
    pool_pre_ping=True,
)

if _is_sqlite:

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def init_db() -> None:
    """Create data directories and database tables (idempotent)."""
    settings.ensure_dirs()
    # Import model modules so SQLModel.metadata knows about every table.
    import app.models  # noqa: F401

    SQLModel.metadata.create_all(engine)
    _migrate_sqlite_columns()


def _migrate_sqlite_columns() -> None:
    """Add columns introduced after the first SQLite deployment.

    ``create_all`` never alters an existing table, so new nullable columns are
    added explicitly.  The migration is idempotent and SQLite-only.
    """
    if not _is_sqlite:
        return
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    migrations: dict[str, dict[str, str]] = {
        "review_tasks": {
            "batch_id": "VARCHAR",
            "disabled_rule_ids": "JSON",
            "replay": "BOOLEAN DEFAULT 0",
            "tier_b_status": "VARCHAR",
            "tier_b_model": "VARCHAR",
            "tier_b_json": "JSON",
            "tier_b_error": "VARCHAR",
            "tier_b_duration_ms": "INTEGER",
            "tier_b_started_at": "DATETIME",
            "tier_b_finished_at": "DATETIME",
            "review_mode": "VARCHAR DEFAULT 'file'",
            "repo_root": "VARCHAR",
            "diff_context_lines": "INTEGER",
            "diff_patch_path": "VARCHAR",
            "diff_base": "VARCHAR",
            "diff_head": "VARCHAR",
            "diff_json": "JSON",
        },
        "eval_runs": {
            "mode": "VARCHAR DEFAULT 'B3'",
            "source_root": "VARCHAR",
            "model": "VARCHAR",
            "snapshot_date": "VARCHAR",
            "prompt_version": "VARCHAR",
            "rule_commit": "VARCHAR",
            "semgrep_version": "VARCHAR",
            "tier_b_model": "VARCHAR",
            "line_tolerance": "INTEGER DEFAULT 2",
            "concurrency": "INTEGER DEFAULT 2",
            "total_samples": "INTEGER DEFAULT 0",
            "output_dir": "VARCHAR",
            "csv_path": "VARCHAR",
            "metadata_json": "JSON",
            "started_at": "DATETIME",
        },
    }
    with engine.begin() as connection:
        for table_name, additions in migrations.items():
            if table_name not in tables:
                continue
            existing = {
                column["name"]
                for column in inspector.get_columns(table_name)
            }
            for name, ddl in additions.items():
                if name in existing:
                    continue
                connection.execute(
                    text(f"ALTER TABLE {table_name} ADD COLUMN {name} {ddl}")
                )


def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session
