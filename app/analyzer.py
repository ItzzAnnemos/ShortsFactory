from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import httpx

from app.config import AppConfig
from app.gemini_analyzer import (
    AnalysisResult,
    ScoreBreakdown,
    ViralClip,
    _build_prompt,
    _normalize_clips,
    _parse_response,
    analyze_youtube_url,
)
from app.video_processor import SubtitleCue, format_transcript_for_llm
from app.video_types import ORDINARY, VideoType

HOOK_WORDS = {
    "why", "how", "what", "secret", "truth", "mistake", "never", "always",
    "stop", "wait", "actually", "best", "worst", "crazy", "insane", "nobody",
    "everyone", "problem", "solution", "hack", "tip", "trick", "reason",
    "believe", "imagine", "realize", "learned", "changed", "money", "free",
}


def _json_schema_instructions(
    num_clips: int, min_duration: int, max_duration: int, topic_focus: str, campaign_context: str = "",
    kind: VideoType = ORDINARY,
) -> str:
    base = _build_prompt(num_clips, min_duration, max_duration, topic_focus, campaign_context, kind=kind)
    return (
        f"{base}\n"
        "Return ONLY valid JSON matching this exact structure:\n"
        "{\n"
        '  "video_summary": "1-2 sentence summary",\n'
        '  "clips": [\n'
        "    {\n"
        '      "title": "Short punchy title",\n'
        '      "hook": "Opening hook line",\n'
        '      "start_seconds": 12.5,\n'
        '      "end_seconds": 48.0,\n'
        '      "virality_score": 88,\n'
        '      "scores": {"hook_strength": 90, "flow": 85, "value": 88, "shareability": 86, "opening_impact": 87, "context_completeness": 90, "campaign_relevance": 80, "compliance": 85},\n'
        '      "reasoning": "Why this clip works as a viral short",\n'
        '      "social_caption": "Scroll-stopping caption #shorts #viral"\n'
        "    }\n"
        "  ]\n"
        "}"
    )


def _analyze_with_groq(
    cfg: AppConfig,
    transcript: str,
    num_clips: int,
    min_duration: int,
    max_duration: int,
    topic_focus: str,
    video_duration: float,
    campaign_context: str = "",
    kind: VideoType = ORDINARY,
) -> Tuple[AnalysisResult, str]:
    if not cfg.groq_api_key.strip():
        raise ValueError("Groq API key is required. Get a free key at console.groq.com.")
    if not transcript.strip():
        raise ValueError("This video has no subtitles/transcript for Groq to analyze. Use 'Smart Heatmap + Transcript' mode instead.")

    prompt = _json_schema_instructions(num_clips, min_duration, max_duration, topic_focus, campaign_context, kind)
    resp = httpx.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {cfg.groq_api_key.strip()}",
            "Content-Type": "application/json",
        },
        json={
            "model": cfg.groq_model or "llama-3.3-70b-versatile",
            "temperature": 0.4,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "You output only valid JSON."},
                {"role": "user", "content": f"{prompt}\n\nTimestamped transcript:\n{transcript[:90000]}"},
            ],
        },
        timeout=90.0,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Groq API error ({resp.status_code}): {resp.text}")
    content = resp.json()["choices"][0]["message"]["content"]
    parsed = _parse_response(content)
    return _normalize_clips(parsed, video_duration), "groq_llama"


def _analyze_with_ollama(
    cfg: AppConfig,
    transcript: str,
    num_clips: int,
    min_duration: int,
    max_duration: int,
    topic_focus: str,
    video_duration: float,
    campaign_context: str = "",
    kind: VideoType = ORDINARY,
) -> Tuple[AnalysisResult, str]:
    if not transcript.strip():
        raise ValueError("This video has no subtitles/transcript for Ollama to analyze.")

    prompt = _json_schema_instructions(num_clips, min_duration, max_duration, topic_focus, campaign_context, kind)
    base_url = (cfg.ollama_url or "http://localhost:11434").rstrip("/")
    resp = httpx.post(
        f"{base_url}/api/chat",
        json={
            "model": cfg.ollama_model or "llama3.1:8b",
            "stream": False,
            "format": "json",
            "messages": [
                {"role": "system", "content": "You output only valid JSON."},
                {"role": "user", "content": f"{prompt}\n\nTimestamped transcript:\n{transcript[:60000]}"},
            ],
        },
        timeout=180.0,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Ollama error ({resp.status_code}): {resp.text}")
    content = resp.json()["message"]["content"]
    parsed = _parse_response(content)
    return _normalize_clips(parsed, video_duration), "ollama_local"


def _heatmap_peak_score(heatmap: List[Dict[str, float]], start: float, end: float) -> float:
    if not heatmap:
        return 0.0
    vals = [
        float(pt.get("value", 0.0))
        for pt in heatmap
        if float(pt.get("end_time", 0.0)) >= start and float(pt.get("start_time", 0.0)) <= end
    ]
    return max(vals) if vals else 0.0


def _build_hashtags(title: str, tags: List[str]) -> str:
    clean_tags = []
    for t in tags:
        slug = re.sub(r"[^a-zA-Z0-9]", "", t)
        if 2 <= len(slug) <= 24:
            clean_tags.append(f"#{slug.lower()}")
        if len(clean_tags) >= 3:
            break
    if not clean_tags:
        words = [re.sub(r"[^a-zA-Z0-9]", "", w) for w in title.split()]
        clean_tags = [f"#{w.lower()}" for w in words if len(w) >= 4][:3]
    for fallback in ("#shorts", "#viral"):
        if fallback not in clean_tags and len(clean_tags) < 5:
            clean_tags.append(fallback)
    return " ".join(clean_tags[:5])


def _analyze_heuristic(
    video_title: str,
    video_duration: float,
    cues: List[SubtitleCue],
    heatmap: List[Dict[str, float]],
    tags: List[str],
    num_clips: int,
    min_duration: int,
    max_duration: int,
    topic_focus: str,
) -> Tuple[AnalysisResult, str]:
    """Zero-API-key viral clip detector using YouTube Most Replayed heatmap + transcript cues."""
    target_dur = (min_duration + max_duration) / 2.0
    focus_terms = {w.lower() for w in re.findall(r"\w+", topic_focus) if len(w) > 2}
    hashtags = _build_hashtags(video_title, tags)

    candidates: List[Tuple[float, ViralClip]] = []

    if cues:
        # Build candidate windows starting at natural sentence/pause boundaries
        step = max(1, len(cues) // 160)
        for i in range(0, len(cues), step):
            # Snap start forward up to 2 cues if needed to begin on a clean sentence/pause boundary
            start_idx = i
            if start_idx > 0:
                for offset in range(3):
                    idx_try = i + offset
                    if idx_try >= len(cues):
                        break
                    prev_cue = cues[idx_try - 1]
                    cur_cue = cues[idx_try]
                    if (cur_cue.start - prev_cue.end) >= 0.4 or prev_cue.text.strip().endswith((".", "!", "?")):
                        start_idx = idx_try
                        break

            start = cues[start_idx].start
            if video_duration and start + min_duration > video_duration:
                break

            # Evaluate candidate end points in [min_duration, max_duration] and stop at natural topic/sentence ends
            best_end_idx: Optional[int] = None
            best_boundary_score = -999.0
            for j in range(start_idx, len(cues)):
                dur_j = cues[j].end - start
                if dur_j < min_duration:
                    continue
                if dur_j > max_duration:
                    break

                txt_j = cues[j].text.strip()
                gap_after = (cues[j + 1].start - cues[j].end) if (j + 1 < len(cues)) else 1.5
                ends_sentence = txt_j.endswith((".", "!", "?"))

                b_score = 0.0
                if ends_sentence:
                    b_score += 14.0
                if gap_after >= 0.9:
                    b_score += 16.0
                elif gap_after >= 0.4:
                    b_score += 9.0
                if not ends_sentence and gap_after < 0.25:
                    b_score -= 8.0

                # Slight preference for tighter clips once a strong topic boundary is reached
                b_score -= abs(dur_j - target_dur) * 0.12

                if b_score > best_boundary_score:
                    best_boundary_score = b_score
                    best_end_idx = j

                # Hard stop if there's a clear topic pause (>= 1.1s) after a complete sentence
                if ends_sentence and gap_after >= 1.1 and dur_j >= min_duration:
                    best_end_idx = j
                    break

            if best_end_idx is None:
                continue

            end_idx = best_end_idx
            end = cues[end_idx].end
            dur = end - start
            if dur < min_duration:
                continue

            window_cues = cues[start_idx : end_idx + 1]
            full_text = " ".join(c.text for c in window_cues).strip()
            first_line = window_cues[0].text.strip()
            words = re.findall(r"\w+", full_text.lower())

            # 1. Hook strength (opening question, numbers, power words, retention peak)
            first_words = set(re.findall(r"\w+", first_line.lower()))
            hook_hits = len(first_words & HOOK_WORDS)
            has_question = 1 if "?" in first_line else 0
            has_number = 1 if re.search(r"\d", first_line) else 0
            heat = _heatmap_peak_score(heatmap, start, end)

            hook_score = min(98, int(58 + hook_hits * 9 + has_question * 12 + has_number * 8 + heat * 20))

            # 2. Flow (speech density & clean sentence ending)
            wps = len(words) / max(1.0, dur)
            pacing_bonus = 15 if 1.8 <= wps <= 3.6 else 6
            ends_cleanly = 10 if window_cues[-1].text.strip().endswith((".", "!", "?")) else 0
            flow_score = min(96, int(62 + pacing_bonus + ends_cleanly + heat * 10))

            # 3. Value (unique content words + topic focus match)
            unique_ratio = len(set(words)) / max(1, len(words))
            focus_hits = len(set(words) & focus_terms) if focus_terms else 0
            value_score = min(97, int(60 + unique_ratio * 25 + focus_hits * 10 + heat * 12))

            # 4. Shareability (heatmap + total hook power)
            all_hook_hits = len(set(words) & HOOK_WORDS)
            share_score = min(98, int(56 + min(18, all_hook_hits * 3) + heat * 24))

            overall = int(round(0.32 * hook_score + 0.23 * flow_score + 0.23 * value_score + 0.22 * share_score))

            short_title = " ".join(first_line.split()[:7]).strip(".,!?")
            if len(short_title) < 8:
                short_title = f"{video_title[:40]} ({int(start)}s)"

            reason_parts = []
            if heat >= 0.65:
                reason_parts.append(f"High YouTube 'Most Replayed' retention peak ({int(heat * 100)}%)")
            if hook_hits or has_question:
                reason_parts.append("strong scroll-stopping opening hook")
            if focus_hits:
                reason_parts.append("matches your topic focus")
            if not reason_parts:
                reason_parts.append("well-paced, self-contained segment")

            clip = ViralClip(
                title=short_title[:60],
                hook=first_line[:140],
                start_seconds=round(start, 2),
                end_seconds=round(end, 2),
                virality_score=overall,
                scores=ScoreBreakdown(
                    hook_strength=hook_score,
                    flow=flow_score,
                    value=value_score,
                    shareability=share_score,
                ),
                reasoning="; ".join(reason_parts).capitalize() + ".",
                social_caption=f"{first_line[:140]}\n\n{hashtags}",
            )
            candidates.append((overall + heat * 15, clip))
    else:
        # No subtitles fallback: use heatmap peaks or evenly spaced windows
        dur = max(float(max_duration), video_duration or 120.0)
        if heatmap:
            sorted_hm = sorted(heatmap, key=lambda h: float(h.get("value", 0)), reverse=True)
            for pt in sorted_hm:
                mid = (float(pt["start_time"]) + float(pt["end_time"])) / 2.0
                start = max(0.0, mid - target_dur / 2.0)
                end = min(dur, start + target_dur)
                val = float(pt.get("value", 0.5))
                score = min(96, int(62 + val * 34))
                clip = ViralClip(
                    title=f"Peak Moment at {int(start)}s",
                    hook=f"Most replayed moment ({int(val * 100)}% retention)",
                    start_seconds=round(start, 2),
                    end_seconds=round(end, 2),
                    virality_score=score,
                    scores=ScoreBreakdown(hook_strength=score, flow=75, value=78, shareability=score),
                    reasoning=f"Selected from YouTube 'Most Replayed' retention peak ({int(val * 100)}%).",
                    social_caption=f"{video_title}\n\n{hashtags}",
                )
                candidates.append((score, clip))
        else:
            step = max(float(min_duration), dur / max(1, num_clips))
            for idx in range(num_clips):
                start = min(dur - min_duration, idx * step)
                end = min(dur, start + target_dur)
                if end - start < 10:
                    continue
                score = 72 - idx * 3
                clip = ViralClip(
                    title=f"Highlight #{idx + 1} ({int(start)}s)",
                    hook=video_title[:100],
                    start_seconds=round(start, 2),
                    end_seconds=round(end, 2),
                    virality_score=score,
                    scores=ScoreBreakdown(hook_strength=70, flow=74, value=72, shareability=70),
                    reasoning="Evenly sampled highlight (no transcript or heatmap available on this video).",
                    social_caption=f"{video_title}\n\n{hashtags}",
                )
                candidates.append((score, clip))

    # Deduplicate overlapping windows and keep top num_clips
    candidates.sort(key=lambda x: x[0], reverse=True)
    selected: List[ViralClip] = []
    for _, cand in candidates:
        overlaps = any(
            min(cand.end_seconds, s.end_seconds) - max(cand.start_seconds, s.start_seconds) > 8.0
            for s in selected
        )
        if not overlaps:
            selected.append(cand)
        if len(selected) >= num_clips:
            break

    selected.sort(key=lambda c: c.virality_score, reverse=True)
    summary_src = "YouTube 'Most Replayed' retention heatmap + transcript" if heatmap else "transcript pacing & hook analysis"
    result = AnalysisResult(
        video_summary=f"Extracted {len(selected)} ranked shorts using local {summary_src}.",
        clips=selected,
    )
    return result, "local_heatmap_transcript"


def analyze_video(
    cfg: AppConfig,
    youtube_url: str,
    video_title: str,
    video_duration: float,
    cues: List[SubtitleCue],
    heatmap: List[Dict[str, float]],
    tags: List[str],
    num_clips: int = 5,
    min_duration: int = 20,
    max_duration: int = 60,
    topic_focus: str = "",
    campaign_context: str = "",
    kind: VideoType = ORDINARY,
    video_file: Optional[Path] = None,
) -> Tuple[AnalysisResult, str]:
    """Dispatch clip analysis to the configured provider (heuristic, groq, ollama, or gemini)."""
    transcript = format_transcript_for_llm(cues) if cues else ""
    provider = (cfg.ai_provider or "heuristic").lower()

    if provider == "gemini":
        return analyze_youtube_url(
            api_key=cfg.gemini_api_key,
            youtube_url=youtube_url,
            num_clips=num_clips,
            min_duration=min_duration,
            max_duration=max_duration,
            topic_focus=topic_focus,
            model=cfg.gemini_model,
            transcript_fallback=transcript,
            video_duration=video_duration,
            campaign_context=campaign_context,
            heatmap=heatmap,
            kind=kind,
            video_file=video_file,
        )

    if provider == "groq":
        return _analyze_with_groq(
            cfg=cfg,
            transcript=transcript,
            num_clips=num_clips,
            min_duration=min_duration,
            max_duration=max_duration,
            topic_focus=topic_focus,
            video_duration=video_duration,
            campaign_context=campaign_context,
            kind=kind,
        )

    if provider == "ollama":
        return _analyze_with_ollama(
            cfg=cfg,
            transcript=transcript,
            num_clips=num_clips,
            min_duration=min_duration,
            max_duration=max_duration,
            topic_focus=topic_focus,
            video_duration=video_duration,
            campaign_context=campaign_context,
            kind=kind,
        )

    return _analyze_heuristic(
        video_title=video_title,
        video_duration=video_duration,
        cues=cues,
        heatmap=heatmap,
        tags=tags,
        num_clips=num_clips,
        min_duration=min_duration,
        max_duration=max_duration,
        topic_focus=topic_focus,
    )
