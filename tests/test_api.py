from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import config, job_store
from app.api import jobs as jobs_api
from tests.helpers import make_campaign, make_job
from tests.test_persistence import LEGACY_JOB


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(jobs_api, "check_dependencies", lambda: {"yt_dlp": True, "ffmpeg": True})
    started = []
    monkeypatch.setattr(jobs_api, "run_pipeline", lambda job_id: started.append(job_id))
    from app.main import app

    with TestClient(app) as c:
        c.started = started
        yield c


def test_index_and_static_served(client):
    assert client.get("/").status_code == 200
    assert client.get("/static/js/app.js").status_code == 200


def test_campaign_crud_over_http(client):
    r = client.post("/api/campaigns", json={"name": "CR Podcast", "cpm": 1.5, "allowed_platforms": ["tiktok"],
                                            "sources": [{"url": "https://youtu.be/j1pKDa1sHqI", "permission": "authorized"}]})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    assert client.put(f"/api/campaigns/{cid}", json={"status": "active"}).json()["status"] == "active"
    assert client.post("/api/campaigns", json={"name": "x", "min_duration": 90, "max_duration": 10}).status_code == 400
    assert client.post("/api/campaigns", json={"name": "x", "cpm": -1}).status_code == 422
    assert client.delete(f"/api/campaigns/{cid}").json()["status"] == "archived"
    assert client.get("/api/campaigns").json()["campaigns"] == []
    assert len(client.get("/api/campaigns?include_archived=true").json()["campaigns"]) == 1
    assert client.get("/api/campaigns/nope").status_code == 404


def test_job_creation_without_campaign_still_works(client):
    r = client.post("/api/jobs", json={"youtube_url": "https://youtu.be/j1pKDa1sHqI"})
    assert r.status_code == 200, r.text
    assert r.json()["campaign_id"] is None and client.started == [r.json()["job_id"]]


@pytest.mark.parametrize("url", ["http://127.0.0.1:8000/x", "file:///etc/passwd", "https://youtube.com/watch?v=bad"])
def test_job_creation_rejects_unsafe_urls(client, url):
    assert client.post("/api/jobs", json={"youtube_url": url}).status_code == 400
    assert client.started == []


def test_job_with_campaign_requires_ack_for_unverified_source(client):
    c = make_campaign()
    r = client.post("/api/jobs", json={"youtube_url": "https://youtu.be/aaaaaaaaaaa", "campaign_id": c["id"]})
    assert r.status_code == 409 and r.json()["confirmation_required"] == "source_not_authorized"
    r = client.post("/api/jobs", json={"youtube_url": "https://youtu.be/aaaaaaaaaaa", "campaign_id": c["id"],
                                       "acknowledge_source_warning": True})
    job = r.json()
    assert r.status_code == 200 and job["source_check"]["approved"] is False and job["source_check"]["acknowledged"]
    ok = client.post("/api/jobs", json={"youtube_url": "https://www.youtube.com/watch?v=j1pKDa1sHqI",
                                        "campaign_id": c["id"], "min_duration": 10, "max_duration": 90}).json()
    assert ok["source_check"]["approved"] is True
    assert (ok["options"]["min_duration"], ok["options"]["max_duration"]) == (15, 60)  # campaign range applied
    assert ok["campaign_snapshot"]["name"] == "Podcast campaign"


def test_legacy_jobs_listed_and_loaded(client):
    (config.JOBS_DIR / "6a7eb35c825b.json").write_text(json.dumps(LEGACY_JOB))
    jobs = client.get("/api/jobs").json()["jobs"]
    assert jobs[0]["job_id"] == "6a7eb35c825b" and jobs[0]["clip_status_counts"] == {"generated": 1}
    assert client.get("/api/jobs/6a7eb35c825b").json()["clips"][0]["status"] == "generated"


def test_clip_file_serving_blocks_traversal(client):
    make_job()
    d = config.CLIPS_DIR / "job000000001"
    d.mkdir(parents=True)
    (d / "clip_1.mp4").write_bytes(b"video")
    assert client.get("/api/clips/job000000001/clip_1.mp4").content == b"video"
    for bad in ("..%2F..%2Fconfig.json", "clip_1.ass", ".caps_clip_1", "clip_1.mp4.bak"):
        assert client.get(f"/api/clips/job000000001/{bad}").status_code in (400, 404)
    assert client.get("/api/clips/unknownjob/clip_1.mp4").status_code == 404


def test_review_endpoints_and_publish_gate(client):
    make_job()
    assert client.post("/api/jobs/job000000001/clips/0/publish", json={"targets": [{"channel_id": "x"}]}).status_code in (400, 409)
    r = client.put("/api/jobs/job000000001/clips/0", json={"platform_captions": {"tiktok": {"caption": "hi", "hashtags": "#a b"}}})
    assert r.status_code == 200 and r.json()["platform_captions"]["tiktok"]["hashtags"] == ["#a", "#b"]
    assert client.put("/api/jobs/job000000001/clips/0", json={"platform_captions": {"myspace": {}}}).status_code == 400
    assert client.post("/api/jobs/job000000001/clips/0/approve", json={}).json()["status"] == "approved"
    assert client.post("/api/jobs/job000000001/clips/0/approve", json={}).status_code == 409
    assert client.post("/api/jobs/job000000001/clips/9/approve", json={}).status_code == 404


def test_retry_only_for_failed_jobs(client):
    job_store.create_job({"job_id": "failedjob", "status": "failed", "youtube_url": "https://youtu.be/j1pKDa1sHqI",
                          "options": {}, "clips": []})
    assert client.post("/api/jobs/failedjob/retry").json()["status"] == "queued"
    assert client.post("/api/jobs/failedjob/retry").status_code == 409


def test_paused_job_continues_with_the_built_in_rules(client):
    job_store.create_job({"job_id": "pausedjob", "status": "paused", "youtube_url": "https://youtu.be/j1pKDa1sHqI",
                          "options": {}, "clips": []})
    j = client.post("/api/jobs/pausedjob/retry?built_in_rules=true").json()
    assert j["status"] == "queued" and j["use_built_in_rules"] is True


def test_config_never_returns_secrets_and_can_clear(client):
    client.post("/api/config", json={"buffer_api_key": "supersecretbufferkey1234"})
    body = client.get("/api/config").text
    assert "supersecretbufferkey" not in body
    cfg = client.get("/api/config").json()
    assert cfg["has_buffer_key"] and cfg["buffer_key_masked"] == "••••1234" and cfg["buffer_key_source"] == "config"
    cfg = client.post("/api/config", json={"clear": ["buffer_api_key"]}).json()
    assert cfg["has_buffer_key"] is False and cfg["buffer_key_source"] == "unset"
    assert client.post("/api/config", json={"clear": ["nope"]}).status_code == 400


def test_submission_and_analytics_endpoints(client):
    c = make_campaign()
    make_job(campaign=c)
    client.post("/api/jobs/job000000001/clips/0/approve", json={})
    r = client.post("/api/submissions", json={"campaign_id": c["id"], "job_id": "job000000001", "clip_index": 0,
                                              "platform": "tiktok"})
    sid = r.json()["id"]
    assert r.json()["deadline_state"] == "awaiting_publication_time"
    assert client.post(f"/api/submissions/{sid}/mark-approved", json={}).status_code == 409
    assert client.get("/api/submissions").json()["submissions"][0]["id"] == sid
    assert client.get(f"/api/analytics/campaigns/{c['id']}").json()["submissions_pending"] == 1
    assert client.get("/api/analytics/overview").status_code == 200
    assert client.post("/api/analytics/records", json={"submission_id": sid, "views_total": -5}).status_code == 422
    assert client.get("/api/tasks").json()["tasks"][0]["deadline_state"] == "awaiting_publication_time"
    assert "unread" in client.get("/api/notifications").json()


def test_changed_scripts_and_styles_get_a_new_address(client, monkeypatch, tmp_path):
    """Browsers keep a saved copy per address, so an updated page would otherwise run with old scripts."""
    import os
    import re
    import shutil

    from app import main

    static = tmp_path / "static"
    shutil.copytree(main.STATIC_DIR, static)
    monkeypatch.setattr(main, "STATIC_DIR", static)
    links = lambda: re.findall(r'(?:src|href)="(/static/[^"]+)"', client.get("/").text)  # noqa: E731
    before = links()
    assert len(before) == 7 and all("?v=" in link and client.get(link).status_code == 200 for link in before)
    assert links() == before
    os.utime(static / "js" / "app.js", (2_000_000_000, 2_000_000_000))
    assert [a.split("?")[0] for a, b in zip(before, links()) if a != b] == ["/static/js/app.js"]
