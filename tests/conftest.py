from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

# Isolate the whole test session from the real data/ folder and config.json
# BEFORE any app module is imported.
_SESSION_DIR = Path(tempfile.mkdtemp(prefix="sf-tests-"))
os.environ["SHORTSFACTORY_DATA_DIR"] = str(_SESSION_DIR / "data")
os.environ["SHORTSFACTORY_CONFIG_FILE"] = str(_SESSION_DIR / "config.json")
for _k in ("GEMINI_API_KEY", "GROQ_API_KEY", "BUFFER_API_KEY", "AI_PROVIDER"):
    os.environ.pop(_k, None)

from app import config  # noqa: E402
from app.db import Database, set_db  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path, monkeypatch):
    data = tmp_path / "data"
    for sub in ("jobs", "clips", "downloads"):
        (data / sub).mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "JOBS_DIR", data / "jobs")
    monkeypatch.setattr(config, "CLIPS_DIR", data / "clips")
    monkeypatch.setattr(config, "DOWNLOADS_DIR", data / "downloads")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    db = Database(tmp_path / "test.db")
    set_db(db)
    yield db
    set_db(None)


@pytest.fixture
def db(isolated_storage):
    return isolated_storage
