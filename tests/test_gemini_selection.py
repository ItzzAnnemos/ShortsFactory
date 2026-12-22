from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app import config, gemini_analyzer as ga, job_store
from app.errors import ConflictError
from app.services import clip_quality, pipeline, story_editor
from app.services.job_service import prepare_retry
from app.video_processor import SubtitleCue

GOOD = ('{"video_summary": "s", "clips": [{"title": "T", "hook": "h", "start_seconds": 10, "end_seconds": 40, "virality_score": 80, '
        '"scores": {"hook_strength": 80, "flow": 80, "value": 80, "shareability": 80}, "reasoning": "r", "social_caption": "c"}]}')
PLAN = ('{"clips": [{"id": 0, "first_sentence": 2, "last_sentence": 7, "keep_watching": 90, "story": 80, "post": true, "verdict": "v", '
        '"hook_text": "Why money matters", "title": "Better title", "social_caption": "c #money", "emphasis": ["money"], "emojis": [], "mood": "upbeat"}]}')
CUES = [
    SubtitleCue(0.0, 4.0, "So this is the intro."),
    SubtitleCue(4.0, 8.0, "You cannot change another person."),
    SubtitleCue(8.0, 28.0, "It is impossible and here is the reason why."),
    SubtitleCue(28.0, 32.0, "You gave power to somebody else."),
    SubtitleCue(32.0, 60.0, "I want to paint another scenario for you."),
]


def make(start, end):
    return {"title": "T", "hook": "", "start_seconds": start, "end_seconds": end, "virality_score": 80, "scores": {}, "reasoning": "r"}


def refine(start, end, **kw):
    kw = {"min_duration": 20, "max_duration": 60, **kw}
    ranked, _ = clip_quality.refine_clips([make(start, end)], video_duration=600, cues=CUES, campaign=None, **kw)
    return ranked[0]


def test_clip_edges_move_to_sentence_edges():
    c = refine(4.9, 31.2)  # starts after "You", stops before "else."
    assert c["start_seconds"] == pytest.approx(4.0, abs=0.15) and c["end_seconds"] == pytest.approx(32.0, abs=0.05)
    assert c["duration"] == pytest.approx(28.0, abs=0.2) and c["quality_flags"] == []


def test_clip_is_not_stretched_past_the_maximum_length():
    c = refine(4.0, 27.0, max_duration=24)  # nearest sentence end (28.0) is allowed, 32.0 is not
    assert c["end_seconds"] - c["start_seconds"] <= 24.2


def test_clip_far_from_any_sentence_edge_is_left_alone_and_flagged():
    c = refine(8.0, 45.0)
    assert c["end_seconds"] == 45.0
    assert "incomplete_ending" in {f["code"] for f in c["quality_flags"]}


def test_prompt_lists_most_replayed_moments_but_not_the_intro():
    heat = [{"start_time": i * 25.0, "end_time": (i + 1) * 25.0, "value": 0.1} for i in range(40)]
    heat[0]["value"] = 1.0  # everyone plays the first seconds
    heat[28]["value"], heat[29]["value"] = 0.9, 0.8
    p = ga._build_prompt(3, 20, 60, heatmap=heat)
    assert "700s-750s" in p and "0s-25s" not in p
    assert "replay" not in ga._build_prompt(3, 20, 60).lower()


@pytest.fixture
def gemini(monkeypatch):
    calls = []
    state = SimpleNamespace(calls=calls, video_error=None, transcript_error=None)

    def generate(client, model, contents, cfg, **kw):
        is_text = isinstance(contents, str)
        if is_text and "Candidate 0" in contents:  # the second pass (story check)
            return SimpleNamespace(text=PLAN)
        calls.append(contents)
        err = state.transcript_error if is_text else state.video_error
        if err:
            raise err
        return SimpleNamespace(text=GOOD)

    monkeypatch.setattr(ga, "_generate_with_retry", generate)
    return state


def analyze(transcript="[0.0s - 1.0s] hi"):
    return ga.analyze_youtube_url("key", "https://youtu.be/j1pKDa1sHqI", transcript_fallback=transcript)


def test_long_transcript_is_sent_in_full(gemini):
    gemini.video_error = RuntimeError("400 INVALID_ARGUMENT: too many tokens")
    _, method = analyze("x" * 400_000 + " THE END")
    assert method == "gemini_transcript_fallback" and gemini.calls[-1].endswith("THE END")


@pytest.mark.parametrize("error", [RuntimeError("503 UNAVAILABLE"), RuntimeError("429 RESOURCE_EXHAUSTED"), ConnectionError("no network")])
def test_outage_is_reported_as_unavailable(gemini, error):
    gemini.video_error = gemini.transcript_error = error
    with pytest.raises(ga.GeminiUnavailable):
        analyze()


def test_wrong_key_is_not_treated_as_an_outage(gemini):
    gemini.video_error = gemini.transcript_error = RuntimeError("400 API key not valid")
    with pytest.raises(RuntimeError) as exc:
        analyze()
    assert not isinstance(exc.value, ga.GeminiUnavailable)


@pytest.fixture
def job(monkeypatch, tmp_path):
    config.save_config({"ai_provider": "gemini", "gemini_api_key": "gemini-secret-key-123"})
    job_store.create_job({
        "job_id": "gemjob", "youtube_url": "https://youtu.be/j1pKDa1sHqI", "status": "queued", "clips": [],
        "options": {"num_clips": 2, "min_duration": 20, "max_duration": 60, "framing": "crop", "burn_captions": True, "topic_focus": ""},
        "video_meta": {"video_id": "j1pKDa1sHqI", "title": "T", "duration": 300.0, "heatmap": [], "tags": []},
        "completed_steps": ["metadata"],
    })
    cues = [SubtitleCue(i * 5.0, i * 5.0 + 5, f"Sentence number {i} about money and why it matters.") for i in range(60)]
    src = tmp_path / "s.mp4"
    src.write_bytes(b"x")
    monkeypatch.setattr(pipeline, "download_video_and_subs", lambda *a, **k: (src, None))
    monkeypatch.setattr(pipeline, "parse_vtt_to_cues", lambda p: cues)
    monkeypatch.setattr(pipeline, "render_job_clip", lambda *a: None)
    return "gemjob"


def gemini_is_busy(gemini, busy=True):
    gemini.video_error = gemini.transcript_error = RuntimeError("503 UNAVAILABLE") if busy else None


def job_with_stand_in_clips(gemini, job):
    gemini_is_busy(gemini)
    pipeline.run_pipeline(job)
    prepare_retry(job, built_in_rules=True)
    pipeline.run_pipeline(job)
    return job_store.load_job(job)


def test_job_waits_for_a_choice_when_gemini_is_down(gemini, job):
    gemini_is_busy(gemini)
    pipeline.run_pipeline(job)
    j = job_store.load_job(job)
    assert j["status"] == "paused" and j["clips"] == [] and "overloaded" in j["error"]
    job_store.recover_interrupted_jobs()
    assert job_store.load_job(job)["status"] == "paused"


def test_paused_job_can_ask_gemini_again(gemini, job):
    gemini_is_busy(gemini)
    pipeline.run_pipeline(job)
    gemini_is_busy(gemini, False)
    prepare_retry(job)
    pipeline.run_pipeline(job)
    j = job_store.load_job(job)
    assert (j["status"], j["analysis_method"], j["error"]) == ("completed", "gemini_youtube_multimodal", None)


def test_paused_job_can_use_the_built_in_rules(gemini, job):
    gemini_is_busy(gemini)
    pipeline.run_pipeline(job)
    asked = len(gemini.calls)
    prepare_retry(job, built_in_rules=True)
    pipeline.run_pipeline(job)
    j = job_store.load_job(job)
    assert (j["status"], j["analysis_method"]) == ("completed", "local_heatmap_transcript")
    assert "built-in rules" in j["analysis_notice"] and len(gemini.calls) == asked


def test_gemini_can_replace_the_clips_of_the_built_in_rules(gemini, job):
    old = job_with_stand_in_clips(gemini, job)["clips"][0]
    gemini_is_busy(gemini, False)
    prepare_retry(job)
    pipeline.run_pipeline(job)
    j = job_store.load_job(job)
    assert (j["status"], j["analysis_method"], j["analysis_notice"]) == ("completed", "gemini_youtube_multimodal", None)
    assert [c["title"] for c in j["clips"]] == ["Better title"]
    # same file name, so the address must differ or the browser keeps playing the old video
    assert j["clips"][0]["video_url"] != old["video_url"] and j["clips"][0]["thumbnail_url"] != old["thumbnail_url"]
    with pytest.raises(ConflictError):  # these are Gemini's own clips: nothing left to ask
        prepare_retry(job)


def test_clips_stay_when_gemini_is_still_busy(gemini, job):
    before = job_with_stand_in_clips(gemini, job)["clips"]
    prepare_retry(job)
    pipeline.run_pipeline(job)
    j = job_store.load_job(job)
    assert j["status"] == "completed" and j["clips"] == before and "still" in j["analysis_notice"]
    assert prepare_retry(job)["status"] == "queued"


@pytest.mark.parametrize("change", [{"status": "approved"}, {"status": "scheduled"}, {"render_status": "rendering"},
                                    {"published_posts": [{"channel_id": "x"}]}])
def test_clips_in_use_are_never_replaced(gemini, job, change):
    job_with_stand_in_clips(gemini, job)
    job_store.update_job(job, lambda j: j["clips"][0].update(change))
    with pytest.raises(ConflictError, match="approved or posted"):
        prepare_retry(job)
    # also when an earlier attempt to ask again failed halfway
    job_store.update_job(job, lambda j: j.update(status="failed", ask_gemini_again=True))
    with pytest.raises(ConflictError, match="approved or posted"):
        prepare_retry(job)


def test_job_fails_clearly_when_the_key_is_wrong(gemini, job):
    gemini.video_error = gemini.transcript_error = RuntimeError("400 API key not valid")
    pipeline.run_pipeline(job)
    j = job_store.load_job(job)
    assert j["status"] == "failed" and "API key not valid" in j["error"]


def test_job_applies_the_story_edit(gemini, job):
    pipeline.run_pipeline(job)
    (c,) = job_store.load_job(job)["clips"]
    assert (c["title"], c["virality_score"]) == ("Better title", 86)
    assert c["edit"]["hook_text"] == "Why money matters" and c["edit"]["mood"] == "upbeat"
    assert c["start_seconds"] == pytest.approx(10.0, abs=0.11) and c["end_seconds"] == pytest.approx(40.0, abs=0.1)


def test_very_long_video_goes_straight_to_the_transcript(gemini):
    _, method = ga.analyze_youtube_url("key", "https://youtu.be/j1pKDa1sHqI", transcript_fallback="[0s] hi", video_duration=11906)
    assert method == "gemini_transcript_fallback" and len(gemini.calls) == 1


def test_job_passes_replay_data_to_gemini(gemini, job):
    job_store.update_job(job, lambda j: j["video_meta"].update(heatmap=[{"start_time": 100.0, "end_time": 103.0, "value": 0.9}]))
    pipeline.run_pipeline(job)
    assert "100s-103s" in gemini.calls[0][1]
    assert not job_store.load_job(job).get("analysis_notice")


def test_hesitation_is_not_a_sentence_end_when_captions_have_punctuation():
    cues = [SubtitleCue(0.0, 20.0, "Everything will run through one app."), SubtitleCue(20.0, 21.0, "And there will be"),
            SubtitleCue(23.0, 26.0, "no operating system.")]
    c = make(0.0, 21.0)
    clip_quality.refine_clips([c], video_duration=600, cues=cues, campaign=None, min_duration=10, max_duration=60)
    assert c["end_seconds"] == 20.0


def test_pauses_mark_sentences_when_captions_have_no_punctuation():
    cues = [SubtitleCue(i * 10.0, i * 10.0 + 8, "some words without any punctuation at all here") for i in range(6)]
    c = make(11.0, 37.0)
    clip_quality.refine_clips([c], video_duration=600, cues=cues, campaign=None, min_duration=10, max_duration=60)
    assert (c["start_seconds"], c["end_seconds"]) == (pytest.approx(10.0, abs=0.11), 38.0)


def test_edited_clips_keep_their_chosen_opening():
    c = make(10.5, 32.0)  # the story editor chose to start inside the sentence that begins at 8.0
    clip_quality.refine_clips([c], video_duration=600, cues=CUES, campaign=None, min_duration=20, max_duration=60, edited=True)
    assert c["start_seconds"] == 10.5 and "mid_sentence_start" not in {f["code"] for f in c["quality_flags"]}


class FakeClient:
    """Answers per model: an exception to raise or a text to return."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []
        self.models = self

    def generate_content(self, model, contents, config):
        self.asked.append(model)
        answer = self.answers.get(model, RuntimeError("404 NOT_FOUND"))
        if isinstance(answer, Exception):
            raise answer
        return answer


BUSY = RuntimeError("503 UNAVAILABLE high demand")


@pytest.fixture
def no_wait(monkeypatch):
    waits = []
    monkeypatch.setattr(ga.time, "sleep", waits.append)
    return waits


def test_overloaded_model_hands_over_to_another_gemini_model(no_wait):
    client = FakeClient({"gemini-3.8-flash": BUSY, ga.BACKUP_MODELS[0]: "ok"})
    assert ga._generate_with_retry(client, "gemini-3.8-flash", "x", None) == "ok"
    assert client.asked == ["gemini-3.8-flash", ga.BACKUP_MODELS[0]]


def test_retired_backup_model_does_not_stop_the_retries(no_wait):
    client = FakeClient({"gemini-3.8-flash": BUSY, ga.BACKUP_MODELS[1]: "ok"})  # the first backup answers 404
    assert ga._generate_with_retry(client, "gemini-3.8-flash", "x", None) == "ok"


def test_when_everything_is_busy_the_original_error_is_reported(no_wait):
    client = FakeClient({m: BUSY for m in ("gemini-3.8-flash", *ga.BACKUP_MODELS)})
    with pytest.raises(RuntimeError, match="503"):
        ga._generate_with_retry(client, "gemini-3.8-flash", "x", None)
    assert client.asked.count("gemini-3.8-flash") >= 2 and sum(no_wait) <= 90


def test_a_real_mistake_is_not_retried(no_wait):
    client = FakeClient({"gemini-3.8-flash": RuntimeError("400 INVALID_ARGUMENT")})
    with pytest.raises(RuntimeError, match="400"):
        ga._generate_with_retry(client, "gemini-3.8-flash", "x", None)
    assert len(client.asked) == 1 and no_wait == []


def test_gemini_requests_have_a_time_limit():
    assert ga.make_client("key")._api_client._http_options.timeout == ga.REQUEST_TIMEOUT_SECONDS * 1000


def test_unanswered_request_goes_to_the_backup_model(no_wait):
    client = FakeClient({"gemini-3.8-flash": httpx.ReadTimeout("timed out"), ga.BACKUP_MODELS[0]: "ok"})
    assert ga._generate_with_retry(client, "gemini-3.8-flash", "x", None) == "ok"


def test_retries_stop_after_the_overall_limit(no_wait, monkeypatch):
    clock = iter(range(0, 10_000, 300))  # every look at the clock is five minutes later
    monkeypatch.setattr(ga.time, "monotonic", lambda: next(clock))
    client = FakeClient({m: httpx.ReadTimeout("timed out") for m in ("gemini-3.8-flash", *ga.BACKUP_MODELS)})
    with pytest.raises(httpx.ReadTimeout):
        ga._generate_with_retry(client, "gemini-3.8-flash", "x", None)
    assert len(client.asked) == 2


DAILY = RuntimeError("429 RESOURCE_EXHAUSTED quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier")


def test_used_up_daily_allowance_moves_on_at_once(no_wait):
    client = FakeClient({"gemini-3.8-flash": DAILY, ga.BACKUP_MODELS[0]: DAILY, ga.BACKUP_MODELS[1]: "ok"})
    assert ga._generate_with_retry(client, "gemini-3.8-flash", "x", None, delays=(3,)) == "ok"
    assert len(client.asked) == 3 and no_wait == []


def test_stops_when_every_allowance_is_used_up(no_wait):
    client = FakeClient({m: DAILY for m in ("gemini-3.8-flash", *ga.BACKUP_MODELS)})
    with pytest.raises(RuntimeError, match="PerDay"):
        ga._generate_with_retry(client, "gemini-3.8-flash", "x", None)
    assert len(client.asked) == 3 and no_wait == []
    assert "free Gemini requests" in ga.plain_reason(DAILY) and "{" not in ga.plain_reason(DAILY)


def test_job_says_when_gemini_could_only_read_the_transcript(gemini, job):
    gemini.video_error = BUSY
    pipeline.run_pipeline(job)
    assert "could not watch" in job_store.load_job(job)["analysis_notice"]


def test_clips_keep_a_headline_when_the_story_check_is_skipped(gemini, job, monkeypatch):
    def busy(*a, **k):
        raise BUSY

    monkeypatch.setattr(pipeline, "edit_stories", busy)
    pipeline.run_pipeline(job)
    j = job_store.load_job(job)
    assert "story check was skipped" in j["analysis_notice"]
    assert [c["edit"]["hook_text"] for c in j["clips"]] == [c["title"] for c in j["clips"]] == ["T"]


def test_story_check_outlasts_a_few_minutes_of_overload(no_wait, monkeypatch):
    client = FakeClient({m: BUSY for m in ("gemini-3.8-flash", *ga.BACKUP_MODELS)})
    monkeypatch.setattr(ga, "make_client", lambda key: client)
    with pytest.raises(RuntimeError, match="503"):
        story_editor.request_plan("key", "gemini-3.8-flash", "x")
    assert 150 <= sum(no_wait) <= 300
