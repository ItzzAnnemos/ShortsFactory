from __future__ import annotations

from app.services import story_editor as se
from app.video_processor import SubtitleCue
from app.video_types import STREAM

CUES = [SubtitleCue(i * 5.0, i * 5.0 + 5, f"Sentence number {i} is here.") for i in range(40)]
LINES = se.sentences(CUES)


def clip(start=50.0, end=80.0, title="Old"):
    return {"title": title, "start_seconds": start, "end_seconds": end, "virality_score": 99, "scores": {}, "reasoning": "r", "social_caption": "c"}


def edit(id=0, first=11, last=15, **kw):
    base = dict(id=id, first_sentence=first, last_sentence=last, keep_watching=80, story=60, post=True, verdict="Strong payoff.", hook_text="Headline",
                title="New", social_caption="cap #x", emphasis=["number"], emojis=[], mood="tense")
    return se.EditedClip(**{**base, **kw})


def apply(clips, *edits):
    return se.apply_plan(clips, se.EditPlan(clips=list(edits)), LINES, 20, 60)


def test_edges_move_to_the_chosen_sentences():
    (c,), _ = apply([clip()], edit())
    assert (c["start_seconds"], c["end_seconds"]) == (55.0, 80.0)
    assert (c["title"], c["virality_score"], c["edit"]["mood"]) == ("New", 72, "tense")


def test_impossible_choices_keep_the_original_edges():
    for first, last in ((15, 11), (0, 5), (11, 12), (10, 39), (11, 999)):  # reversed, elsewhere, too short, too long, nonexistent
        (c,), _ = apply([clip()], edit(first=first, last=last))
        assert (c["start_seconds"], c["end_seconds"]) == (50.0, 80.0), (first, last)


def test_weak_clips_are_rejected_with_the_reason():
    kept, notes = apply([clip(), clip(100, 130)], edit(0), edit(1, 21, 25, post=False, title="Weak", verdict="No payoff."))
    assert [c["title"] for c in kept] == ["New"] and notes == ["'Weak': No payoff."]


def test_the_best_one_survives_when_everything_is_rejected():
    kept, notes = apply([clip(), clip(100, 130)], edit(0, post=False, keep_watching=10), edit(1, 21, 25, post=False, title="Least bad"))
    assert [c["title"] for c in kept] == ["Least bad"] and len(notes) == 1


def test_clip_the_editor_skipped_is_kept_unchanged():
    kept, _ = apply([clip(), clip(100, 130, "Untouched")], edit(0))
    assert kept[1]["title"] == "Untouched" and "edit" not in kept[1]


def test_prompt_shows_context_and_marks_the_clip():
    p = se.build_prompt("Show", [clip()], LINES, 20, 60, "- niche: money")
    assert "10* [50.0s]" in p and "5  [25.0s]" in p and "0  [0.0s]" not in p and "niche: money" in p


def test_false_start_is_skipped():
    cues = [SubtitleCue(0.0, 20.0, "Earlier sentence."), SubtitleCue(20.0, 28.0, "Um and I heartbreak and breakups are like death."),
            SubtitleCue(28.0, 50.0, "That is the point.")]
    lines = se.sentences(cues)
    for opens_with, expected in (("heartbreak and breakups", 22.67), ("words never said", 21.78), ("", 21.78)):  # else: skip filler words only
        (c,), _ = se.apply_plan([clip(20, 50)], se.EditPlan(clips=[edit(first=1, last=2, opens_with=opens_with)]), lines, 20, 60)
        assert abs(c["start_seconds"] - expected) < 0.12, opens_with


def test_only_plausible_caption_fixes_are_kept():
    (c,), _ = apply([clip()], edit(fixes=[{"heard": "400B", "correct": "400-LB"}, {"heard": "two words", "correct": "x"}, {"heard": "here", "correct": "y" * 60}]))
    assert c["edit"]["fixes"] == [{"heard": "400B", "correct": "400-LB"}]


def test_long_row_of_fillers_is_skipped():
    words = "Um and um and and this year um you know we will deliver a lot".split()
    cue = SubtitleCue(0.0, 16.0, " ".join(words), [(float(i), w) for i, w in enumerate(words)])
    for opens_with in ("this year we", "this year you know", ""):  # the first is misquoted, the second leaves out the "um"
        assert se._opening_time(cue, opens_with) == 4.92, opens_with


def test_prompt_shows_replays_and_silent_action():
    cues = [SubtitleCue(50.0, 52.0, "Get ready."), SubtitleCue(64.0, 66.0, "He did it!")]
    heat = [{"start_time": 50, "end_time": 60, "value": 0.4}, {"start_time": 60, "end_time": 70, "value": 1.0}]
    p = se.build_prompt("Race", [clip(50, 66)], se.sentences(cues), 20, 60, heatmap=heat)
    assert "replayed 100%" in p and "12 s without talking" in p
    assert "replayed" not in se.build_prompt("Race", [clip(50, 66)], se.sentences(cues), 20, 60).split("### Candidate 0")[1]


def test_story_check_is_told_what_the_first_pass_saw():
    dog = {"title": "Lone dog", "start_seconds": 0.0, "end_seconds": 5.0, "reasoning": "They spot a black dog\nin an empty factory."}
    prompt = se.build_prompt("Stream", [dog], se.sentences([SubtitleCue(0.0, 5.0, "What is that?")]), 5, 60, kind=STREAM)
    assert "They spot a black dog in an empty factory." in prompt
