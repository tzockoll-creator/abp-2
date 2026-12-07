"""Shared pytest fixtures with isolated temporary SQLite databases."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "test_signals.db"
    monkeypatch.setenv("SIGNAL_WATCH_DB_PATH", str(db_file))
    # Clear live keys by default so tests run deterministically with zero external calls
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("APIFY_API_TOKEN", "")
    monkeypatch.setenv("SERPER_API_KEY", "")
    monkeypatch.setenv("GITHUB_TOKEN", "")
    db.init_db()
    return db_file


@pytest.fixture()
def client(isolated_db: Path) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client
