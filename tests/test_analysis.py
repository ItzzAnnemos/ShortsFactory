from __future__ import annotations

import json

import pytest

from app.analyzer import _analyze_heuristic, analyze_video
from app.config import AppConfig
from app.gemini_analyzer import _build_prompt, _parse_response
from app.services import clip_quality
from app.video_processor import SubtitleCue


def clip(title, start, end, score=80, **kw):
    d = {"title": title, "hook": "", "start_seconds": start, "end_seconds": end, "virality_score": score,
         "scores": {"hook_strength": score, "flow": 70, "value": 70, "shareability": 70}, "reasoning": "r",
         "social_caption": "c"}
    d.update(kw)
    return d


def test_validate_timestamps_clamps_and_drops():
    kept, dropped = clip_quality.validate_timestamps([
        clip("ok", 10, 40), clip("neg", -5, 20), clip("past_end", 700, 730), clip("tail", 590, 640),
        clip("zero", 30, 30), clip("reversed", 50, 20), clip("nan", float("nan"), 10), {"title": "missing"},
    ], video_duration=600)
    titles = {c["title"]: c for c in kept}
    assert set(titles) == {"ok", "neg", "tail"}
    assert titles["neg"]["start_seconds"] == 0 and titles["tail"]["end_seconds"] == 600
    assert len(dropped) == 5


def test_overlapping_clips_are_deduplicated():
    kept, dropped = clip_quality.remove_overlaps([
        clip("best", 10, 50, score=90), clip("dupe", 15, 48, score=85), clip("partial", 45, 80, score=70),
        clip("distinct", 200, 230, score=60),
    ])
    assert [c["title"] for c in kept] == ["best", "partial", "distinct"]
    assert "dupe" in dropped[0]
    assert any(f["code"] == "partial_overlap" for f in kept[0]["quality_flags"])


CUES = [
    SubtitleCue(0.0, 4.0, "So the first thing you need to know"),
    SubtitleCue(4.0, 8.0, "is that compound interest is powerful."),
    SubtitleCue(9.5, 14.0, "Why do most investors lose money?"),
    SubtitleCue(14.0, 20.0, "Because they panic sell when the market drops."),
    SubtitleCue(20.0, 26.0, "and they never recover their"),
    SubtitleCue(26.0, 30.0, "losses after that."),
]


def test_detects_mid_sentence_start_back_reference_and_incomplete_end():
    flags = {f["code"] for f in clip_quality.detect_context_issues(clip("c", 4.0, 26.0), CUES)}
    assert {"mid_sentence_start", "incomplete_ending"} <= flags
    flags = {f["code"] for f in clip_quality.detect_context_issues(clip("c", 14.0, 30.0), CUES)}
    assert "needs_prior_context" in flags  # opens with "Because"
    clean = clip_quality.detect_context_issues(clip("c", 9.5, 20.0), CUES)
    assert clean == []


def test_campaign_scoring_separates_virality_and_suitability():
    campaign = {"niche": "investing money markets", "description": "Finance tips"}
    ranked, _ = clip_quality.refine_clips(
        [clip("finance", 9.5, 20.0, score=70, hook="Why do most investors lose money?"),
         clip("cooking", 100, 130, score=95, hook="Best pasta recipe")],
        video_duration=600, cues=CUES, campaign=campaign,
    )
    by = {c["title"]: c for c in ranked}
    assert by["cooking"]["virality_score"] > by["finance"]["virality_score"]
    assert by["finance"]["scores"]["campaign_relevance"] > by["cooking"]["scores"]["campaign_relevance"]
    assert by["finance"]["campaign_suitability_score"] is not None
    assert "Campaign suitability" in by["finance"]["selection_explanation"]
    no_campaign, _ = clip_quality.refine_clips([clip("x", 9.5, 20.0)], video_duration=600, cues=CUES, campaign=None)
    assert no_campaign[0]["campaign_suitability_score"] is None
    assert "campaign_relevance" not in no_campaign[0]["scores"]


def test_parse_response_tolerates_malformed_clips_and_prose():
    raw = "Here you go:\n```json\n" + json.dumps({
        "video_summary": "s",
        "clips": [
            {"title": "good", "start_seconds": 1, "end_seconds": 30, "virality_score": 120,
             "scores": {"hook_strength": "88", "flow": 70, "value": 60, "shareability": 50, "opening_impact": 99}},
            {"title": "no timestamps"},
            "garbage",
            {"title": "string ts", "start_seconds": "40", "end_seconds": "70"},
        ],
    }) + "\n```"
    result = _parse_response(raw)
    assert [c.title for c in result.clips] == ["good", "string ts"]
    assert result.clips[0].virality_score == 100 and result.clips[0].scores.hook_strength == 88
    assert result.clips[0].scores.opening_impact == 99


@pytest.mark.parametrize("raw", ["", "   ", "not json at all", '{"clips": []}', '{"clips": [{"title": "x"}]}', "[1,2"])
def test_parse_response_rejects_unusable_output(raw):
    with pytest.raises(ValueError):
        _parse_response(raw)


def test_heuristic_handles_empty_transcript():
    result, method = _analyze_heuristic("Title", 300.0, [], [], [], 3, 20, 60, "")
    assert method == "local_heatmap_transcript"
    assert len(result.clips) == 3
    assert all(0 <= c.start_seconds < c.end_seconds <= 300 for c in result.clips)


def test_heuristic_analyzer_still_works_with_transcript():
    cues = [SubtitleCue(i * 5.0, i * 5.0 + 4.5, f"Sentence number {i} about money and why it matters.") for i in range(60)]
    result, method = analyze_video(AppConfig(), "https://youtu.be/j1pKDa1sHqI", "T", 300.0, cues, [], [], 3, 20, 60)
    assert method == "local_heatmap_transcript" and 1 <= len(result.clips) <= 3
    for c in result.clips:
        assert 20 <= c.end_seconds - c.start_seconds <= 60.5


def test_groq_with_empty_transcript_raises_clear_error():
    with pytest.raises(ValueError):
        analyze_video(AppConfig(ai_provider="groq", groq_api_key="k" * 10), "u", "T", 300.0, [], [], [], 3, 20, 60)


def test_prompt_includes_campaign_context_only_when_given():
    assert "paid clipping campaign" not in _build_prompt(3, 20, 60)
    p = _build_prompt(3, 20, 60, "", "- Campaign niche: finance")
    assert "Campaign niche: finance" in p and "campaign_relevance" in p


# ---- the AI's timestamps are checked against what is said ----
def _talk(*parts):
    """Cues of filler talk for 20 minutes, with the given (second, text) lines in it."""
    from app.video_processor import SubtitleCue

    cues = [SubtitleCue(float(t), t + 3.0, "Okay so where are we going now?") for t in range(0, 1200, 4)]
    for at, text in parts:
        cues = [c for c in cues if not at - 3 <= c.start < at + 4] + [SubtitleCue(float(at), at + 4.0, text)]
    return sorted(cues, key=lambda c: c.start)


def _clip(start, end, hook):
    return {"title": "t", "hook": hook, "start_seconds": start, "end_seconds": end, "virality_score": 80, "scores": {}}


def test_minutes_and_seconds_written_as_one_number_are_understood():
    cues = _talk((441, "South Florida Tissue Paper, they drove from Florida?"), (720, "This is Canada."))
    clip = _clip(709.0, 753.0, "Wait, South Florida Tissue Paper Co? They drove from Florida?!")  # meant 7:09 to 7:53
    clip_quality.align_to_speech([clip], cues)
    assert (clip["start_seconds"], clip["end_seconds"]) == (429.0, 473.0)


def test_clip_moves_to_where_its_hook_is_really_said():
    clip = _clip(300.0, 340.0, "That bridge collapsed twice before breakfast!")
    clip_quality.align_to_speech([clip], _talk((800, "That bridge collapsed twice before breakfast.")))
    assert clip["start_seconds"] <= 800 < clip["end_seconds"] and clip["end_seconds"] - clip["start_seconds"] == 40


def test_correct_or_unverifiable_timestamps_are_left_alone():
    cues = _talk((709, "They drove from Florida, look at that truck."), (441, "South Florida truck."))
    right = _clip(705.0, 745.0, "They drove from Florida, look at that truck!")
    silent = _clip(500.0, 530.0, "He crosses the finish line and collapses")  # describes the picture, nobody says it
    common = _clip(500.0, 530.0, "Okay so where are we going")  # said all the time
    clip_quality.align_to_speech([right, silent, common], cues)
    assert [c["start_seconds"] for c in (right, silent, common)] == [705.0, 500.0, 500.0]
