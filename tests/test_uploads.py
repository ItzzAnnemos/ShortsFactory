"""Shorts from a video file on this computer instead of a link."""
from __future__ import annotations

import shutil
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

from app import config, gemini_analyzer as ga, job_store, video_processor as vp
from app.services import pipeline, uploads
from app.shorts.composer import compose_background, probe
from app.shorts.framing import Shot
from app.video_processor import SubtitleCue, timed_words
from tests import test_api, test_gemini_selection

client, gemini = test_api.client, test_gemini_selection.gemini
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
BINARY = {"Content-Type": "application/octet-stream"}


def video(path, size="640x360", *extra, before=()):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *before, "-f", "lavfi", "-i", f"testsrc=size={size}:rate=10:duration=2",
                    "-f", "lavfi", "-i", "sine=duration=2", "-shortest", "-pix_fmt", "yuv420p", *extra, str(path)], check=True)
    return path


def send(client, path, name=None):
    return client.post("/api/uploads", params={"name": name or path.name}, content=path.read_bytes(), headers=BINARY)


def leftovers():
    return sorted(p.name for p in uploads.folder().iterdir())


@needs_ffmpeg
def test_file_becomes_a_job(client, tmp_path):
    r = send(client, video(tmp_path / "My talk.mkv"))
    assert r.status_code == 200 and r.json()["title"] == "My talk" and r.json()["duration"] == pytest.approx(2, abs=0.2)
    j = client.post("/api/jobs", json={"youtube_url": r.json()["url"], "video_type": "podcast"}).json()
    assert j["video_meta"]["title"] == "My talk" and j["completed_steps"] == ["metadata"]


@needs_ffmpeg
def test_files_that_are_no_video_are_refused_and_removed(client, tmp_path):
    text = tmp_path / "notes.mp4"
    text.write_text("not a video")
    sound = tmp_path / "song.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", str(sound)], check=True)
    for path in (text, sound):
        assert send(client, path).status_code == 400
    assert leftovers() == []


def test_upload_that_cannot_fit_is_refused(client, monkeypatch):
    monkeypatch.setattr(uploads.shutil, "disk_usage", lambda p: SimpleNamespace(free=10))
    r = client.post("/api/uploads", params={"name": "a.mp4"}, content=b"x" * 100, headers=BINARY)
    assert r.status_code == 400 and "space" in r.json()["detail"] and leftovers() == []


def test_other_websites_cannot_send_files(client):
    r = client.post("/api/uploads", params={"name": "a.mp4"}, content=b"x", headers={"Content-Type": "text/plain"})
    assert r.status_code == 400


@pytest.mark.parametrize("url", ["file:../../config", "file:000000000000", "file:", "file:///etc/passwd"])
def test_only_uploaded_files_can_be_used(client, url):
    assert client.post("/api/jobs", json={"youtube_url": url}).status_code == 400


@needs_ffmpeg
def test_ordinary_file_is_used_as_it_is_and_others_are_converted(client, tmp_path):
    plain = send(client, video(tmp_path / "a.mp4")).json()["url"]
    before = (uploads.folder() / f"{plain[5:]}.video").read_bytes()
    assert uploads.prepare(plain).read_bytes() == before

    huge = send(client, video(tmp_path / "b.mp4", "3840x2160")).json()["url"]
    assert probe(uploads.prepare(huge))[:2] == (1920, 1080)

    turned = tmp_path / "turned.mp4"  # how phones store an upright video
    subprocess.run(["ffmpeg", "-v", "error", "-display_rotation", "90", "-i", str(video(tmp_path / "c.mp4")), "-c", "copy", str(turned)], check=True)
    phone = send(client, turned).json()["url"]
    assert probe(uploads.prepare(phone))[:2] == (360, 640)
    assert uploads.prepare(phone) == uploads.prepare(phone)
    assert not [n for n in leftovers() if "tmp" in n]


@needs_ffmpeg
def test_whole_job_from_a_file(client, gemini, monkeypatch, tmp_path):
    config.save_config({"ai_provider": "gemini", "gemini_api_key": "gemini-secret-key-123"})
    url = send(client, video(tmp_path / "talk.mp4")).json()["url"]
    job_id = client.post("/api/jobs", json={"youtube_url": url, "video_type": "podcast"}).json()["job_id"]
    job_store.update_job(job_id, lambda j: j["video_meta"].update(duration=300.0))
    cues = [SubtitleCue(i * 5.0, i * 5.0 + 5, f"Sentence number {i} about money and why it matters.") for i in range(60)]
    heard, sent, removed = [], [], []
    monkeypatch.setattr(pipeline, "transcribe_with_whisper", lambda path, vid, **k: heard.append(path) or cues)
    monkeypatch.setattr(pipeline, "render_job_clip", lambda *a: None)
    monkeypatch.setattr(pipeline, "download_video_and_subs", lambda *a, **k: pytest.fail("nothing to download"))

    class Files:
        def upload(self, file, config=None):
            sent.append(probe(ga.Path(file))[:2])
            return SimpleNamespace(name="files/1", uri="https://google/files/1", mime_type="video/mp4", state=SimpleNamespace(name="PROCESSING"))

        def get(self, name):
            return SimpleNamespace(name=name, uri="https://google/files/1", mime_type="video/mp4", state=SimpleNamespace(name="ACTIVE"))

        def delete(self, name):
            removed.append(name)

    monkeypatch.setattr(ga, "make_client", lambda key: SimpleNamespace(files=Files()))
    monkeypatch.setattr(ga.time, "sleep", lambda s: None)
    pipeline.run_pipeline(job_id)
    j = job_store.load_job(job_id)
    assert j["status"] == "completed", j["error"]
    assert "https://google/files/1" in str(gemini.calls[0]) and j["analysis_method"] == "gemini_video_file"
    assert sent and max(sent[0]) <= 854 and removed == ["files/1"]  # a small copy, and not left at Google
    assert heard == [uploads.prepare(url)] and pipeline.load_source(j) == (uploads.prepare(url), cues)
    assert not [n for n in leftovers() if "small" in n]


def test_transcript_is_used_when_the_upload_fails(gemini, monkeypatch, tmp_path):
    def refuse(**k):
        raise RuntimeError("500 upload broke")

    monkeypatch.setattr(ga, "make_client", lambda key: SimpleNamespace(files=SimpleNamespace(upload=refuse)))
    monkeypatch.setattr(ga, "small_copy", lambda path: path)
    _, method = ga.analyze_youtube_url("key", "file:x", transcript_fallback="[0s] hi", video_file=tmp_path / "x.mp4")
    assert method == "gemini_transcript_fallback"


@needs_ffmpeg
def test_uploads_survive_clearing_downloads_and_the_delete_setting(client, monkeypatch, tmp_path):
    """A download can be fetched again; the user's own file cannot."""
    url = send(client, video(tmp_path / "a.mp4")).json()["url"]
    client.delete("/api/cache/downloads")
    config.save_config({"delete_source_after_render": "true"})
    pipeline.discard_source(url, uploads.prepare(url))
    assert uploads.prepare(url).exists()


def test_whisper_words_get_their_own_times(monkeypatch, tmp_path):
    word = lambda s, e, w: SimpleNamespace(start=s, end=e, word=w)  # noqa: E731
    seg = SimpleNamespace(start=0.0, end=4.0, text=" Hello big world.", words=[word(0.2, 0.5, " Hello"), word(2.0, 2.4, " big"), word(3.1, 3.6, " world.")])
    asked, progress = [], []

    class Model:
        def __init__(self, *a, **k): ...

        def transcribe(self, path, **k):
            asked.append(k)
            return iter([seg]), SimpleNamespace(duration=8.0)

    import sys
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=Model))
    monkeypatch.setattr(vp, "DOWNLOADS_DIR", tmp_path)
    for _ in range(2):  # the second time from the saved copy
        cues = vp.transcribe_with_whisper(tmp_path / "a.mp4", "vid", on_progress=progress.append)
        assert [(w.start, w.text) for w in timed_words(cues)] == [(0.2, "Hello"), (2.0, "big"), (3.1, "world.")]
    assert len(asked) == 1 and asked[0]["word_timestamps"] and progress == [0.5]


def test_upright_video_fills_the_screen():
    picture = np.zeros((1920, 1080, 3), np.uint8)
    picture[:, :, 1] = np.linspace(0, 255, 1080, dtype=np.uint8)
    out = compose_background(picture, Shot(0, 1), 0.0, 1.0, "wide")
    assert np.abs(out.astype(int) - picture).max() <= 2


@needs_ffmpeg
def test_video_without_sound_has_no_words_instead_of_failing(monkeypatch, tmp_path):
    monkeypatch.setattr(vp, "DOWNLOADS_DIR", tmp_path)
    silent = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=5:duration=1", str(silent)], check=True)
    assert vp.transcribe_with_whisper(silent, "s") == []
