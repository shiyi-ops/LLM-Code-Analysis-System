from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from app.core import database
from app.core.config import Settings
from app.models.review import ReviewTask
from app.schemas.review import ReviewCreated


def test_review_task_diff_fields_default() -> None:
    task = ReviewTask(filename="Demo.java")
    assert task.review_mode == "file"
    assert task.repo_root is None
    assert task.diff_context_lines is None
    assert task.diff_patch_path is None
    assert task.diff_base is None
    assert task.diff_head is None
    assert task.diff_json is None


def test_review_created_accepts_diff_entries() -> None:
    created = ReviewCreated(
        task_id="t1",
        status="pending",
        filename="Demo.java",
        entries=[
            {
                "path": "src/Demo.java",
                "status": "reviewed",
                "task_id": "t1",
            },
            {
                "path": "README.md",
                "status": "skipped",
                "reason": "not_java",
            },
        ],
    )
    assert created.total == 1
    assert len(created.entries) == 2
    assert created.entries[0].task_id == "t1"
    assert created.entries[1].reason == "not_java"


def test_settings_derive_diff_dir_and_max_diff_mb(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path)
    assert settings.diff_dir == tmp_path.resolve() / "diffs"
    assert settings.max_diff_mb == 10
    settings.ensure_dirs()
    assert settings.diff_dir is not None and settings.diff_dir.is_dir()

    custom = Settings(
        _env_file=None,
        data_dir=tmp_path,
        diff_dir=tmp_path / "custom-diffs",
    )
    assert custom.diff_dir == (tmp_path / "custom-diffs").resolve()


def test_migrate_sqlite_columns_adds_diff_columns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    test_engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with test_engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE review_tasks (id VARCHAR PRIMARY KEY, filename VARCHAR)"
        )
    monkeypatch.setattr(database, "engine", test_engine)
    monkeypatch.setattr(database, "_is_sqlite", True)

    database._migrate_sqlite_columns()
    database._migrate_sqlite_columns()  # idempotent

    columns = {
        column["name"]
        for column in inspect(test_engine).get_columns("review_tasks")
    }
    assert {
        "review_mode",
        "repo_root",
        "diff_context_lines",
        "diff_patch_path",
        "diff_base",
        "diff_head",
        "diff_json",
    } <= columns
    test_engine.dispose()
