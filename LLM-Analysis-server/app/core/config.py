"""Application settings.

Server-specific settings use the ``LLM_ANALYSIS_`` environment prefix and are
read from ``LLM-Analysis-server/.env``. The review core keeps reading its own
``code-review-mvp/.env`` (DEEPSEEK_*, SEMGREP_BIN, ...) through its config
module, so both files can coexist.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVER_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = SERVER_ROOT.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=SERVER_ROOT / ".env",
        env_file_encoding="utf-8",
        env_prefix="LLM_ANALYSIS_",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "LLM-Analysis Server"
    app_version: str = "0.1.0"
    api_prefix: str = "/api"
    debug: bool = False

    # Location of the existing review core (code-review-mvp) that this API wraps.
    core_root: Path = PROJECT_ROOT / "code-review-mvp"

    # Server-owned state.
    data_dir: Path = SERVER_ROOT / "data"
    database_url: str | None = None
    runs_dir: Path | None = None
    upload_dir: Path | None = None
    diff_dir: Path | None = None

    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
    max_concurrent_reviews: int = 2
    max_upload_mb: int = 5
    max_diff_mb: int = 10
    batch_max_files: int = 100
    # Optional repository allowlist for diff requests. Empty means "local MVP:
    # unrestricted"; set LLM_ANALYSIS_REPO_ROOT_ALLOWLIST='["D:/repos"]' in any
    # shared deployment so repo_root/base/head can only reach these trees.
    repo_root_allowlist: list[Path] = Field(default_factory=list)

    @model_validator(mode="after")
    def _complete_paths(self) -> "Settings":
        self.core_root = self.core_root.expanduser().resolve()
        self.data_dir = self.data_dir.expanduser().resolve()
        if self.runs_dir is None:
            self.runs_dir = self.data_dir / "runs"
        else:
            self.runs_dir = self.runs_dir.expanduser().resolve()
        if self.upload_dir is None:
            self.upload_dir = self.data_dir / "uploads"
        else:
            self.upload_dir = self.upload_dir.expanduser().resolve()
        if self.diff_dir is None:
            self.diff_dir = self.data_dir / "diffs"
        else:
            self.diff_dir = self.diff_dir.expanduser().resolve()
        if self.database_url is None:
            self.database_url = f"sqlite:///{(self.data_dir / 'app.db').as_posix()}"
        self.repo_root_allowlist = [
            Path(item).expanduser().resolve() for item in self.repo_root_allowlist
        ]
        return self

    def ensure_dirs(self) -> None:
        for directory in (
            self.data_dir,
            self.runs_dir,
            self.upload_dir,
            self.diff_dir,
        ):
            assert directory is not None
            directory.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
