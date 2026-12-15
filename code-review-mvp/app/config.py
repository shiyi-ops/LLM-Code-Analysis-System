"""Settings loading: the one place that reads .env.

Everything else asks this module, so tests can monkeypatch os.environ without
touching the filesystem.
"""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = PROJECT_ROOT / ".env"

_loaded = False


def load_env() -> None:
    """Load .env into os.environ (idempotent, real env vars win)."""
    global _loaded
    if _loaded:
        return
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover - dotenv is a hard requirement
        _loaded = True
        return
    if ENV_FILE.is_file():
        load_dotenv(ENV_FILE, override=False)
    _loaded = True


def get(name: str, default: str | None = None) -> str | None:
    load_env()
    return os.environ.get(name, default)
