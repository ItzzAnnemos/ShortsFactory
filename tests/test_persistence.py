from __future__ import annotations

import json
import sqlite3
import threading

import pytest

from app import config, job_store
from app.db import MIGRATIONS, Database
from app.errors import NotFoundError, ValidationError


def test_migrations_apply_once_and_are_versioned(tmp_path):
    db = Database(tmp_path / "a.db")
    assert db.schema_version() == MIGRATIONS[-1][0]
    Database(tmp_path / "a.db")  # re-opening must not re-run migrations
    with db.read() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"campaigns", "publications", "submissions", "submission_events", "analytics_snapshots", "notifications"} <= tables


def test_transaction_rolls_back_on_error(db):
    with pytest.raises(RuntimeError):
        with db.transaction() as conn:
            conn.execute("INSERT INTO notifications (kind, title, created_at) VALUES ('x', 't', 'now')")
            raise RuntimeError("boom")
    with db.read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 0


def test_active_publication_unique_index_blocks_duplicates(db):
    row = dict(job_id="j1", clip_index=0, platform="tiktok", channel_id="c1", status="queued",
               created_at="t", updated_at="t")
    with db.transaction() as conn:
        conn.execute("INSERT INTO publications (id, job_id, clip_index, platform, channel_id, status, created_at, updated_at)"
                     " VALUES ('p1', :job_id, :clip_index, :platform, :channel_id, :status, :created_at, :updated_at)", row)
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as conn:
            conn.execute("INSERT INTO publications (id, job_id, clip_index, platform, channel_id, status, created_at, updated_at)"
                         " VALUES ('p2', :job_id, :clip_index, :platform, :channel_id, :status, :created_at, :updated_at)", row)
    # A failed attempt does not block a retry.
    with db.transaction() as conn:
        conn.execute("UPDATE publications SET status='failed' WHERE id='p1'")
        conn.execute("INSERT INTO publications (id, job_id, clip_index, platform, channel_id, status, created_at, updated_at)"
                     " VALUES ('p3', :job_id, :clip_index, :platform, :channel_id, :status, :created_at, :updated_at)", row)


LEGACY_JOB = {
    "job_id": "6a7eb35c825b",
    "youtube_url": "https://youtu.be/j1pKDa1sHqI",
    "status": "completed",
    "step": "Done",
    "progress": 100,
    "created_at": "2026-11-27T20:00:00+00:00",
    "options": {"youtube_url": "https://youtu.be/j1pKDa1sHqI", "num_clips": 5, "min_duration": 20,
                "max_duration": 60, "framing": "blur", "burn_captions": False, "topic_focus": ""},
    "video_meta": {"title": "T", "duration": 600},
    "video_summary": "",
    "analysis_method": "local_heatmap_transcript",
    "clips": [{
        "index": 0, "rank": 1, "title": "Clip", "hook": "h", "start_seconds": 1.0, "end_seconds": 30.0,
        "duration": 29.0, "virality_score": 80,
        "scores": {"hook_strength": 80, "flow": 80, "value": 80, "shareability": 80},
        "reasoning": "r", "social_caption": "c", "video_url": "/api/clips/6a7eb35c825b/clip_1.mp4",
        "thumbnail_url": "/api/clips/6a7eb35c825b/clip_1.jpg", "filename": "clip_1.mp4",
        "public_url": None, "published_posts": [],
    }],
    "error": None,
}


def test_legacy_job_json_is_readable_with_defaults():
    (config.JOBS_DIR / "6a7eb35c825b.json").write_text(json.dumps(LEGACY_JOB))
    job = job_store.load_job("6a7eb35c825b")
    clip = job["clips"][0]
    assert job["campaign_id"] is None
    assert clip["status"] == "generated"
    assert clip["framing"] == "blur" and clip["burn_captions"] is False
    assert clip["virality_score"] == 80  # original data untouched
    # Reading does not rewrite the file.
    assert "status" not in json.loads((config.JOBS_DIR / "6a7eb35c825b.json").read_text())["clips"][0]


def test_job_id_validation_blocks_traversal():
    for bad in ("../etc", "a/b", "", "x" * 80, "..", "a.b"):
        with pytest.raises(ValidationError):
            job_store.job_path(bad)
    with pytest.raises(NotFoundError):
        job_store.load_job("doesnotexist")


def test_update_job_is_serialized_under_concurrency():
    job_store.create_job({"job_id": "abc123", "counter": 0, "clips": []})

    def bump():
        for _ in range(50):
            job_store.update_job("abc123", lambda j: j.__setitem__("counter", j["counter"] + 1))

    threads = [threading.Thread(target=bump) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert job_store.load_job("abc123")["counter"] == 200


def test_update_job_does_not_write_when_fn_raises():
    job_store.create_job({"job_id": "abc124", "value": 1, "clips": []})

    def bad(j):
        j["value"] = 2
        raise ValueError("nope")

    with pytest.raises(ValueError):
        job_store.update_job("abc124", bad)
    assert job_store.load_job("abc124")["value"] == 1


def test_recover_interrupted_jobs_marks_running_as_failed():
    job_store.create_job({"job_id": "run1", "status": "running", "clips": []})
    job_store.create_job({"job_id": "done1", "status": "completed", "clips": []})
    assert job_store.recover_interrupted_jobs() == ["run1"]
    assert job_store.load_job("run1")["status"] == "failed"
    assert job_store.load_job("done1")["status"] == "completed"
