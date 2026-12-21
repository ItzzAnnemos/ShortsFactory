"""Deterministic post-processing of analyzer output.

Runs after every analyzer (heuristic, Groq, Ollama, Gemini) so all providers get:
timestamp validation, overlap/duplicate removal, mid-sentence / missing-context /
incomplete-ending detection, campaign relevance & suitability scoring and a clear
selection explanation. It never replaces the analyzer: it only checks and ranks.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.video_processor import SubtitleCue, ends_sentence, timed_words

MIN_CLIP_SECONDS = 5.0
DUPLICATE_OVERLAP_RATIO = 0.5  # >= 50% of the shorter clip overlapping => same moment
SNAP_WINDOW_SECONDS = 5.0  # how far a clip edge may move to reach a sentence edge
SENTENCE_PAUSE_SECONDS = 0.3  # pauses mark sentence edges, but only in captions without punctuation
MAX_WORDS_PER_SENTENCE = 40  # fewer sentence endings than this means the captions are not punctuated
# Openers that usually refer back to something said earlier in the source video.
_CONTEXT_OPENERS = {
    "and", "but", "so", "because", "or", "which", "that", "then", "also", "plus", "anyway",
    "he", "she", "they", "it", "this", "those", "these", "him", "her", "them", "there",
}
_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "is", "are", "be", "this",
    "that", "it", "as", "at", "by", "from", "about", "your", "you", "our", "we", "their", "who", "what",
    "clips", "clip", "video", "videos", "content", "campaign", "must", "should", "not", "no",
}


def _words(text: str) -> List[str]:
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def _clock_reading(value: float) -> Optional[float]:
    """Seconds meant by a time written as one number: 709.5 for 7:09.5, or 11730 for 1:17:30."""
    hours, minutes, seconds = int(value) // 10000, int(value) // 100 % 100, value % 100
    return hours * 3600 + minutes * 60 + seconds if value >= 100 and minutes < 60 and seconds < 60 else None


def align_to_speech(clips: Sequence[Dict[str, Any]], cues: Sequence[SubtitleCue]) -> None:
    """Correct clips whose quoted opening line is said somewhere else in the video.

    AI models that watch a video sometimes give a wrong time, most often 7:09 written as 709 seconds. A clip only
    moves when its hook is clearly missing where the clip is and clearly present at the new place.
    """
    spoken = [(w.start, key) for w in timed_words(cues) for key in _words(w.text)]
    counts = Counter(key for _, key in spoken)

    def match(hook: Sequence[str], start: float, end: float) -> float:
        """Share of the hook that is said in this range; rare words count most."""
        said = {key for at, key in spoken if start <= at <= end}
        weights = {key: math.log(1 + len(spoken) / (1 + counts[key])) for key in hook}
        return sum(v for key, v in weights.items() if key in said) / sum(weights.values())

    for clip in clips:
        hook = sorted(set(_words(clip.get("hook", ""))))
        try:
            start, end = float(clip["start_seconds"]), float(clip["end_seconds"])
        except (KeyError, TypeError, ValueError):
            continue
        if len(hook) < 3 or not spoken or not (math.isfinite(start) and math.isfinite(end)) or end <= start:
            continue
        options = []
        clock_start, clock_end = _clock_reading(start), _clock_reading(end)
        if clock_start is not None:
            if clock_end is None or clock_end <= clock_start:
                clock_end = clock_start + end - start
            options.append((match(hook, clock_start - 10, clock_end), clock_start, clock_end))
        rarest = min((key for key in hook if counts[key]), key=lambda key: counts[key], default=None)
        for at in [t for t, key in spoken if key == rarest][:20]:
            options.append((match(hook, at - 8, at + 8) - 0.05, max(0.0, at - 4), max(0.0, at - 4) + end - start))
        best = max(options, default=None)
        if best and best[0] >= 0.55 and match(hook, start - 10, end) <= best[0] - 0.35:
            clip["start_seconds"], clip["end_seconds"] = round(best[1], 2), round(best[2], 2)


def validate_timestamps(
    clips: Sequence[Dict[str, Any]], video_duration: Optional[float]
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Clamp to the source duration and drop clips with impossible timestamps."""
    kept: List[Dict[str, Any]] = []
    dropped: List[str] = []
    dur = float(video_duration) if video_duration and video_duration > 0 else None
    for clip in clips:
        title = clip.get("title", "clip")
        try:
            start, end = float(clip["start_seconds"]), float(clip["end_seconds"])
        except (KeyError, TypeError, ValueError):
            dropped.append(f"'{title}': missing or non-numeric timestamps")
            continue
        if not (math.isfinite(start) and math.isfinite(end)):
            dropped.append(f"'{title}': non-finite timestamps")
            continue
        start = max(0.0, start)
        if dur is not None:
            if start >= dur:
                dropped.append(f"'{title}': starts at {start:.1f}s, after the end of the video ({dur:.1f}s)")
                continue
            end = min(end, dur)
        if end - start < MIN_CLIP_SECONDS:
            dropped.append(f"'{title}': invalid duration ({end - start:.1f}s)")
            continue
        clip["start_seconds"], clip["end_seconds"] = round(start, 2), round(end, 2)
        clip["duration"] = round(end - start, 1)
        kept.append(clip)
    return kept, dropped


def overlap_seconds(a: Dict[str, Any], b: Dict[str, Any]) -> float:
    return max(0.0, min(a["end_seconds"], b["end_seconds"]) - max(a["start_seconds"], b["start_seconds"]))


def remove_overlaps(clips: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Keep the stronger of two clips covering essentially the same moment; flag partial overlaps."""
    ordered = sorted(clips, key=lambda c: c.get("virality_score", 0), reverse=True)
    kept: List[Dict[str, Any]] = []
    dropped: List[str] = []
    for clip in ordered:
        dup_of = None
        for other in kept:
            ov = overlap_seconds(clip, other)
            shorter = min(clip["end_seconds"] - clip["start_seconds"], other["end_seconds"] - other["start_seconds"])
            if shorter > 0 and ov / shorter >= DUPLICATE_OVERLAP_RATIO:
                dup_of = other
                break
        if dup_of is not None:
            dropped.append(f"'{clip.get('title')}': covers the same moment as '{dup_of.get('title')}'")
            continue
        kept.append(clip)
    for clip in kept:
        for other in kept:
            if other is not clip and overlap_seconds(clip, other) > 0:
                clip.setdefault("quality_flags", []).append({
                    "code": "partial_overlap",
                    "message": f"Partially overlaps '{other.get('title')}' ({overlap_seconds(clip, other):.1f}s).",
                })
    return kept, dropped


def sentence_ends(words: Sequence[SubtitleCue]) -> List[bool]:
    """For each word, whether it finishes a sentence."""
    ends = [ends_sentence(w.text) for w in words]
    if sum(ends) * MAX_WORDS_PER_SENTENCE < len(words):
        ends = [e or nxt.start - w.end >= SENTENCE_PAUSE_SECONDS for e, w, nxt in zip(ends, words, words[1:])] + [True]
    if ends:
        ends[-1] = True
    return ends


def snap_to_sentences(
    clip: Dict[str, Any],
    words: Sequence[SubtitleCue],
    min_duration: Optional[float] = None,
    max_duration: Optional[float] = None,
) -> None:
    """Move the clip's edges to the nearest sentence edges, keeping it within the allowed length.

    An edge with no sentence edge within SNAP_WINDOW_SECONDS stays where it is (and gets flagged later).
    """
    start, end = clip["start_seconds"], clip["end_seconds"]
    length = end - start
    shortest = min(min_duration or MIN_CLIP_SECONDS, length)
    longest = max(max_duration or length + 2 * SNAP_WINDOW_SECONDS, length)

    # Staying put costs a full window, so any reachable sentence edge is preferred.
    starts, ends = [(SNAP_WINDOW_SECONDS, start)], [(SNAP_WINDOW_SECONDS, end)]
    finishes = sentence_ends(words)
    for i, w in enumerate(words):
        if abs(w.start - start) <= SNAP_WINDOW_SECONDS and (i == 0 or finishes[i - 1]):
            # A little lead-in so the first sound isn't clipped, without reaching into the previous word.
            lead = min(0.1, max(0.0, w.start - words[i - 1].start - 0.1)) if i else min(0.1, w.start)
            starts.append((abs(w.start - start), w.start - lead))
        if abs(w.end - end) <= SNAP_WINDOW_SECONDS and finishes[i]:
            ends.append((abs(w.end - end), w.end))
    options = [(cs + ce, s, e) for cs, s in starts for ce, e in ends if shortest <= e - s <= longest + 0.1]
    if not options:
        return
    _, start, end = min(options)
    clip["start_seconds"], clip["end_seconds"] = round(start, 2), round(end, 2)
    clip["duration"] = round(end - start, 1)


def detect_context_issues(clip: Dict[str, Any], cues: Sequence[SubtitleCue]) -> List[Dict[str, str]]:
    """Flag clips that start mid-sentence, open with a back-reference, or end before the conclusion."""
    flags: List[Dict[str, str]] = []
    if not cues:
        return flags
    start, end = clip["start_seconds"], clip["end_seconds"]
    words = timed_words(cues)
    # 0.15s tolerance: snapped clips start up to 0.1s before their first word.
    inside = [i for i, w in enumerate(words) if w.end > start + 0.15 and w.start < end - 0.05]
    if not inside:
        return flags
    first, last = inside[0], inside[-1]
    finishes = sentence_ends(words)

    if words[first].start < start - 0.35 or (first > 0 and not finishes[first - 1]):
        flags.append({"code": "mid_sentence_start", "message": "May begin mid-sentence (previous sentence is not finished)."})

    first_word = next(iter(_words(words[first].text)), "")
    if first_word in _CONTEXT_OPENERS:
        flags.append({
            "code": "needs_prior_context",
            "message": f"Opens with '{first_word}', which may refer to something said earlier in the video.",
        })

    if words[last].end > end + 0.35 or not finishes[last]:
        flags.append({"code": "incomplete_ending", "message": "May end before the thought or punchline is finished."})
    return flags


def _clip_text(clip: Dict[str, Any], cues: Sequence[SubtitleCue]) -> str:
    spoken = " ".join(c.text for c in cues if c.end > clip["start_seconds"] and c.start < clip["end_seconds"])
    return f"{clip.get('title', '')} {clip.get('hook', '')} {spoken or clip.get('reasoning', '')}"


def campaign_terms(campaign: Optional[Dict[str, Any]]) -> set:
    if not campaign:
        return set()
    text = " ".join(str(campaign.get(k) or "") for k in ("niche", "description", "target_audience", "preferred_style"))
    return {w for w in _words(text) if len(w) > 3 and w not in _STOPWORDS}


def heuristic_relevance(clip: Dict[str, Any], cues: Sequence[SubtitleCue], terms: set) -> Optional[int]:
    if not terms:
        return None
    words = set(_words(_clip_text(clip, cues)))
    hits = len(words & terms)
    return int(min(95, 40 + hits * 12))


def score_and_rank(
    clips: List[Dict[str, Any]],
    cues: Sequence[SubtitleCue],
    campaign: Optional[Dict[str, Any]],
    edited: bool = False,
) -> List[Dict[str, Any]]:
    """Fill the extended score breakdown, campaign suitability and a selection explanation."""
    terms = campaign_terms(campaign)
    for clip in clips:
        scores = clip.setdefault("scores", {})
        flags = clip.setdefault("quality_flags", [])
        flags.extend(f for f in detect_context_issues(clip, cues) if not (edited and f["code"] == "mid_sentence_start"))
        codes = {f["code"] for f in flags}

        heuristic_context = 95 - 30 * ("mid_sentence_start" in codes) - 20 * ("needs_prior_context" in codes) \
            - 25 * ("incomplete_ending" in codes)
        ai_context = scores.get("context_completeness")
        scores["context_completeness"] = int(min(ai_context, heuristic_context) if ai_context is not None else heuristic_context)
        if scores.get("opening_impact") is None:
            scores["opening_impact"] = int(scores.get("hook_strength", clip.get("virality_score", 50)))

        if campaign:
            if scores.get("campaign_relevance") is None:
                rel = heuristic_relevance(clip, cues, terms)
                scores["campaign_relevance"] = rel if rel is not None else 60
            if scores.get("compliance") is None:
                scores["compliance"] = 70  # unknown until the user reviews; never "passes" on its own
            suitability = (
                0.35 * scores["campaign_relevance"] + 0.25 * scores["compliance"]
                + 0.20 * scores["context_completeness"] + 0.20 * scores["opening_impact"]
            )
            clip["campaign_suitability_score"] = int(round(suitability))
        else:
            scores.pop("campaign_relevance", None)
            scores.pop("compliance", None)
            clip["campaign_suitability_score"] = None

        context_penalty = (100 - scores["context_completeness"]) * 0.3
        if campaign:
            clip["rank_score"] = round(0.5 * clip.get("virality_score", 0) + 0.5 * clip["campaign_suitability_score"] - context_penalty * 0.5, 2)
        else:
            clip["rank_score"] = round(clip.get("virality_score", 0) - context_penalty, 2)
        clip["selection_explanation"] = _explain(clip, campaign)

    clips.sort(key=lambda c: c["rank_score"], reverse=True)
    return clips


def _explain(clip: Dict[str, Any], campaign: Optional[Dict[str, Any]]) -> str:
    s = clip["scores"]
    parts = [clip.get("reasoning") or "Selected by the analyzer."]
    parts.append(
        f"Virality {clip.get('virality_score')}/100 (hook {s.get('hook_strength')}, flow {s.get('flow')}, "
        f"value {s.get('value')}, shareability {s.get('shareability')}); opening impact {s.get('opening_impact')}, "
        f"context completeness {s.get('context_completeness')}."
    )
    if campaign:
        parts.append(
            f"Campaign suitability {clip['campaign_suitability_score']}/100 "
            f"(relevance {s.get('campaign_relevance')}, AI compliance estimate {s.get('compliance')} — advisory only)."
        )
    issues = [f["message"] for f in clip.get("quality_flags", [])]
    if issues:
        parts.append("Watch out: " + " ".join(issues))
    return " ".join(parts)


def refine_clips(
    clips: List[Dict[str, Any]],
    *,
    video_duration: Optional[float],
    cues: Sequence[SubtitleCue],
    campaign: Optional[Dict[str, Any]],
    num_clips: Optional[int] = None,
    min_duration: Optional[float] = None,
    max_duration: Optional[float] = None,
    edited: bool = False,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Full post-processing pipeline. Returns (ranked clips, human-readable notes about dropped clips).

    ``edited`` clips had their first and last words chosen deliberately, so their edges stay put.
    """
    if not edited:
        align_to_speech(clips, cues)
    kept, dropped = validate_timestamps(clips, video_duration)
    words = timed_words(cues)
    for clip in kept if not edited else []:
        snap_to_sentences(clip, words, min_duration, max_duration)
    kept, dup_dropped = remove_overlaps(kept)
    ranked = score_and_rank(kept, cues, campaign, edited)
    if num_clips:
        ranked = ranked[:num_clips]
    return ranked, dropped + dup_dropped
