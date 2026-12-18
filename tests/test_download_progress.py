from __future__ import annotations

import sys

import pytest

from app import job_store, video_processor
from app.services import pipeline
from app.services.source_info import (
    format_download_step,
    long_video_warning,
    overall_download_progress,
)
from app.video_processor import DownloadProgress, _estimate_download_bytes, _run_streaming, parse_progress_line

# Captured from a real `yt-dlp --progress-template` run (2026.11.23) with the app's format selector.
REAL_OUTPUT = """[youtube] jNQXAC9IVRw: Downloading webpage
[info] jNQXAC9IVRw: Downloading 1 format(s): 395+140
[download] Destination: probe.f395.mp4
SFPROG|395|downloading|1024|223779|NA|218517.79679470873|1|NA|NA
SFPROG|395|downloading|7168|223779|NA|1242089.2820491635|0|NA|NA
SFPROG|395|finished|223779|223779|NA|1071975.5713272505|NA|NA|NA
[download] Destination: probe.f140.m4a
SFPROG|140|downloading|100000|309288|NA|1237028.1|0|NA|NA
SFPROG|140|finished|309288|309288|NA|1237028.129194674|NA|NA|NA
[Merger] Merging formats into "probe.mp4"
""".splitlines()

# Long HLS downloads (like format 616) report fragments and only an estimated size.
HLS_LINE = "SFPROG|616|downloading|778573031|NA|3412000000|2450000.5|1061|541|2384"


def test_parse_real_progress_lines_and_na_values():
    p = parse_progress_line(REAL_OUTPUT[4])
    assert (p.format_id, p.status, p.downloaded_bytes, p.total_bytes) == ("395", "downloading", 7168.0, 223779.0)
    assert p.fraction == pytest.approx(7168 / 223779)
    assert parse_progress_line("[download] Destination: x.mp4") is None
    assert parse_progress_line("SFPROG|broken") is None
    done = parse_progress_line(REAL_OUTPUT[5])
    assert done.fraction == 1.0 and done.eta is None


def test_parse_hls_line_uses_estimate_then_fragments():
    p = parse_progress_line(HLS_LINE)
    assert p.total_bytes == 3412000000 and p.fragment_index == 541 and p.fragment_count == 2384
    assert p.fraction == pytest.approx(778573031 / 3412000000)
    only_frags = parse_progress_line("SFPROG|616|downloading|NA|NA|NA|NA|NA|541|2384")
    assert only_frags.fraction == pytest.approx(541 / 2384)
    nothing = parse_progress_line("SFPROG|616|downloading|NA|NA|NA|NA|NA|NA|NA")
    assert nothing.fraction is None


def test_download_reports_each_stream_in_order(monkeypatch, tmp_path):
    monkeypatch.setattr(video_processor, "DOWNLOADS_DIR", tmp_path)
    seen = []

    def fake_streaming(cmd, on_line):
        assert "--progress-template" in cmd and "--newline" in cmd
        for line in REAL_OUTPUT:
            on_line(line)
        (tmp_path / "vid12345678.mp4").write_bytes(b"x")

    monkeypatch.setattr(video_processor, "_run_streaming", fake_streaming)
    monkeypatch.setattr(video_processor.subprocess, "run", lambda *a, **k: None)  # subtitle fetch
    video_processor.download_video_and_subs("https://youtu.be/vid12345678", "vid12345678",
                                            on_progress=lambda p, n, total: seen.append((p.format_id, p.status, n, total)))
    assert seen[0] == ("395", "downloading", 1, 2)
    assert seen[-1] == ("140", "finished", 2, 2)


def test_cached_source_skips_download(monkeypatch, tmp_path):
    monkeypatch.setattr(video_processor, "DOWNLOADS_DIR", tmp_path)
    (tmp_path / "vid12345678.mp4").write_bytes(b"x")
    monkeypatch.setattr(video_processor, "_run_streaming", lambda *a: pytest.fail("should not download"))
    monkeypatch.setattr(video_processor.subprocess, "run", lambda *a, **k: None)
    video_processor.download_video_and_subs("https://youtu.be/vid12345678", "vid12345678")


def test_run_streaming_delivers_lines_live_and_reports_errors():
    lines = []
    _run_streaming([sys.executable, "-c", "import sys; print('SFPROG|1|downloading|1|2|NA|NA|NA|NA|NA'); print('hello'); sys.stdout.flush()"], lines.append)
    assert lines == ["SFPROG|1|downloading|1|2|NA|NA|NA|NA|NA", "hello"]
    with pytest.raises(RuntimeError) as exc:
        _run_streaming([sys.executable, "-c", "import sys; print('ERROR: Video unavailable'); sys.exit(1)"], lambda line: None)
    assert "Video unavailable" in str(exc.value)
    # A crashing callback must not break the download.
    _run_streaming([sys.executable, "-c", "print('x')"], lambda line: 1 / 0)


def test_step_text_and_progress_mapping():
    p = parse_progress_line(HLS_LINE)
    text = format_download_step(p, 1, 2)
    assert text.startswith("Downloading video (1/2): 23% of ~3.2 GB") and "2.3 MB/s" in text and "17 min left" in text
    assert format_download_step(parse_progress_line(REAL_OUTPUT[8]), 2, 2) == "Download finished — merging video and audio..."
    assert overall_download_progress(p, 1, 2) == 26  # 23% of the first half of 25..35
    assert overall_download_progress(parse_progress_line(REAL_OUTPUT[8]), 2, 2) == 35
    assert "starting" in format_download_step(DownloadProgress("1", "downloading"), 1, 1)


def test_reporter_throttles_job_writes():
    job_store.create_job({"job_id": "dljob", "status": "running", "step": "", "progress": 25, "clips": []})
    t = {"now": 100.0}
    report = pipeline.download_progress_reporter("dljob", clock=lambda: t["now"])
    p = parse_progress_line(HLS_LINE)
    report(p, 1, 2)
    first = job_store.load_job("dljob")["step"]
    t["now"] += 0.5
    report(parse_progress_line("SFPROG|616|downloading|900000000|NA|3412000000|2450000|1000|600|2384"), 1, 2)
    assert job_store.load_job("dljob")["step"] == first  # throttled
    t["now"] += 0.1
    report(parse_progress_line(REAL_OUTPUT[5]), 2, 2)  # "finished" always written
    assert "merging" in job_store.load_job("dljob")["step"]


def test_size_estimate_matches_selected_formats():
    info = {"duration": 11906, "formats": [
        {"format_id": "616", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 1080, "tbr": 2200},
        {"format_id": "137", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 1080, "tbr": 1500, "filesize": 10},
        {"format_id": "313", "ext": "webm", "vcodec": "vp9", "acodec": "none", "height": 2160, "tbr": 9000},
        {"format_id": "140", "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "abr": 129, "filesize": 192_000_000},
    ]}
    # best ≤1080p mp4 (616 by bitrate: 2200 kbps × 11906 s) + m4a audio
    assert _estimate_download_bytes(info) == int(2200 * 1000 / 8 * 11906 + 192_000_000)
    assert _estimate_download_bytes({"duration": 10, "formats": []}) is None


def test_long_video_warning_threshold():
    assert long_video_warning(3599, None) is None
    w = long_video_warning(11906, 3_500_000_000)
    assert "3h 18m" in w and "3.3 GB" in w


def test_source_info_endpoint(monkeypatch):
    from fastapi.testclient import TestClient

    from app.api import jobs as jobs_api
    from app.main import app

    monkeypatch.setattr(jobs_api, "check_dependencies", lambda: {"yt_dlp": True, "ffmpeg": True})
    monkeypatch.setattr(jobs_api, "describe_source", lambda url: {"title": "T", "is_long": True, "warning": "long"})
    with TestClient(app) as c:
        assert c.get("/api/source-info", params={"url": "https://youtu.be/j1pKDa1sHqI"}).json()["is_long"] is True
        assert c.get("/api/source-info", params={"url": "http://127.0.0.1/x"}).status_code == 400

        def boom(url):
            raise RuntimeError("yt-dlp: Video unavailable")

        monkeypatch.setattr(jobs_api, "describe_source", boom)
        r = c.get("/api/source-info", params={"url": "https://youtu.be/j1pKDa1sHqI"})
        assert r.status_code == 400 and "Video unavailable" in r.json()["detail"]
