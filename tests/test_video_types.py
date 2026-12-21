"""One engine, and one file of instructions and settings per kind of video."""
from __future__ import annotations

import re

import pytest

from app import gemini_analyzer as ga, job_store, video_types
from app.config import AppConfig
from app.services import pipeline, story_editor as se
from app.services.job_service import CreateJobRequest, build_job
from app.video_processor import SubtitleCue
from app.video_types import ORDINARY, PODCAST, STREAM, TYPES
from tests import test_api, test_gemini_selection

client, gemini, job = test_api.client, test_gemini_selection.gemini, test_gemini_selection.job  # shared fixtures

LINES = se.sentences([SubtitleCue(0.0, 5.0, "What is that over there?"), SubtitleCue(5.0, 30.0, "It is a dog in an empty factory.")])
CLIP = {"title": "Dog", "start_seconds": 0.0, "end_seconds": 30.0, "reasoning": "They spot a black dog."}
URL = "https://youtu.be/j1pKDa1sHqI"


def prompts(kind):
    return ga._build_prompt(5, 20, 60, kind=kind), se.build_prompt("Show", [CLIP], LINES, 20, 60, kind=kind)


def test_types_are_found_by_key():
    assert [video_types.get(t.key) for t in TYPES] == list(TYPES) and len({t.key for t in TYPES}) == len(TYPES)
    assert video_types.get(None) is ORDINARY and video_types.get("removed later") is ORDINARY


def test_stream_instructions_stay_with_streams():
    for text in prompts(STREAM):
        assert "live streams" in text
    for kind in (PODCAST, ORDINARY):
        for text in prompts(kind):
            assert "stream" not in text.lower() and "They spot a black dog" not in text
    assert "They spot a black dog" in prompts(STREAM)[1]


def test_what_helps_every_video_is_in_all_instructions():
    for kind in TYPES:
        find, story = prompts(kind)
        assert "7:09 is 429" in find and "swear words" in find and "swear words" in story
        numbers = [int(n) for n in re.findall(r"^(\d+)\. ", find, re.M)]
        assert numbers == list(range(1, len(numbers) + 1))


def test_type_is_chosen_when_the_job_is_made(client):
    assert build_job(CreateJobRequest(youtube_url=URL, video_type="stream"))["options"]["video_type"] == "stream"
    assert client.post("/api/jobs", json={"youtube_url": URL, "video_type": "opera"}).status_code in (400, 422)


def test_page_gets_its_choices_from_the_types(client):
    offered = client.get("/api/video-types").json()
    assert [t["key"] for t in offered] == [t.key for t in TYPES] and all(t["label"] and t["hint"] for t in offered)


def test_chosen_type_reaches_both_ai_steps(gemini, job, monkeypatch):
    story = []
    real = se.build_prompt
    monkeypatch.setattr(se, "build_prompt", lambda *a, **k: story.append(real(*a, **k)) or story[-1])
    job_store.update_job(job, lambda j: j["options"].update(video_type="stream"))
    pipeline.run_pipeline(job)
    assert job_store.load_job(job)["status"] == "completed", job_store.load_job(job).get("error")
    assert "live streams" in str(gemini.calls[0]) and "live streams" in story[0]


def test_other_ai_providers_get_the_type_too(monkeypatch):
    from app import analyzer
    asked = []

    def answer(url, headers, json, timeout):
        asked.append(json["messages"][1]["content"])
        raise RuntimeError("enough")

    monkeypatch.setattr(analyzer.httpx, "post", lambda url, headers=None, json=None, timeout=None: answer(url, headers, json, timeout))
    for cfg in (AppConfig(ai_provider="groq", groq_api_key="k" * 10), AppConfig(ai_provider="ollama")):
        with pytest.raises(RuntimeError, match="enough"):
            analyzer.analyze_video(cfg, URL, "T", 300.0, [SubtitleCue(0, 5, "Hello there.")], [], [], 3, 20, 60, kind=STREAM)
    assert len(asked) == 2 and all("live streams" in a for a in asked)


@pytest.mark.parametrize("chosen, webcam", [("stream", True), ("podcast", False), ("ordinary", False), (None, True)])
def test_webcam_layout_is_for_streams_and_for_jobs_made_before_types(monkeypatch, chosen, webcam):
    seen = {}
    monkeypatch.setattr(pipeline, "render_short", lambda *a, **k: seen.update(k))
    options = {"video_type": chosen} if chosen else {}
    job_store.create_job({"job_id": "typejob", "youtube_url": URL, "status": "completed", "clips": [], "options": options})
    pipeline.render_job_clip("typejob", {"index": 0, "start_seconds": 0.0, "end_seconds": 20.0}, None, [])
    assert seen["webcam_layout"] is webcam
