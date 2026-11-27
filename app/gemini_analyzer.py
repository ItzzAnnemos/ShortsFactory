from __future__ import annotations

import json
import re
import time
from typing import Any, List, Optional

from google import genai
from google.genai import types
from pydantic import BaseModel, Field


class ScoreBreakdown(BaseModel):
    hook_strength: int = Field(ge=0, le=100, description="How strong the first 3 seconds are at stopping the scroll.")
    flow: int = Field(ge=0, le=100, description="Narrative pacing, coherence, and satisfying ending.")
    value: int = Field(ge=0, le=100, description="Educational, emotional, or entertainment punch.")
    shareability: int = Field(ge=0, le=100, description="Likelihood viewers will share, comment, or rewatch.")


class ViralClip(BaseModel):
    title: str = Field(description="Short, punchy title for the clip (max 60 chars).")
    hook: str = Field(description="The opening hook line or visual moment in the first 3 seconds.")
    start_seconds: float = Field(ge=0, description="Exact start timestamp in seconds.")
    end_seconds: float = Field(ge=0, description="Exact end timestamp in seconds.")
    virality_score: int = Field(ge=0, le=100, description="Overall virality score from 0 to 100.")
    scores: ScoreBreakdown
    reasoning: str = Field(description="Concise explanation of why this moment works as a viral short.")
    social_caption: str = Field(description="Ready-to-post caption for TikTok/Reels/Shorts including 3-5 hashtags.")


class AnalysisResult(BaseModel):
    video_summary: str = Field(description="Brief 1-2 sentence summary of the source video.")
    clips: List[ViralClip] = Field(description="List of extracted viral short candidates.")


def _build_prompt(num_clips: int, min_duration: int, max_duration: int, topic_focus: str = "") -> str:
    focus_line = f"\nAdditional user focus/niche instruction: {topic_focus}" if topic_focus.strip() else ""
    return f"""You are an expert short-form video editor and viral content strategist (like OpusClip).
Analyze this video and identify the top {num_clips} most viral, self-contained moments suitable for YouTube Shorts, TikTok, and Instagram Reels.

Rules:
1. Each clip MUST be between {min_duration} and {max_duration} seconds long (end_seconds - start_seconds).
2. Each clip MUST start at a natural sentence/thought boundary with a strong hook and end at a complete, satisfying thought or punchline (never cut off mid-sentence).
3. Do NOT overlap clips significantly; pick distinct high-impact moments across the video.
4. Provide accurate timestamps in seconds (`start_seconds` and `end_seconds`).
5. Score each clip honestly from 0 to 100 on `virality_score` and the 4 sub-scores (`hook_strength`, `flow`, `value`, `shareability`). Not every clip should be 95+ — differentiate the best clip from runner-ups.
6. Write a scroll-stopping `social_caption` with 3-5 relevant hashtags for each clip.{focus_line}
"""


def _normalize_clips(result: AnalysisResult, video_duration: Optional[float] = None) -> AnalysisResult:
    valid_clips: List[ViralClip] = []
    for clip in result.clips:
        start = max(0.0, float(clip.start_seconds))
        end = float(clip.end_seconds)
        if video_duration and video_duration > 0:
            end = min(end, float(video_duration))
        if end - start < 5.0:
            continue
        clip.start_seconds = round(start, 2)
        clip.end_seconds = round(end, 2)
        valid_clips.append(clip)

    valid_clips.sort(key=lambda c: c.virality_score, reverse=True)
    result.clips = valid_clips
    return result


def _is_transient_error(exc: Exception) -> bool:
    msg = str(exc).upper()
    return any(code in msg for code in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "DEADLINE_EXCEEDED"))


def _generate_with_retry(
    client: genai.Client,
    model: str,
    contents: Any,
    config: types.GenerateContentConfig,
) -> Any:
    delays = (3, 8, 15)
    last_exc: Optional[Exception] = None
    for attempt in range(len(delays) + 1):
        try:
            return client.models.generate_content(model=model, contents=contents, config=config)
        except Exception as exc:
            last_exc = exc
            if attempt < len(delays) and _is_transient_error(exc):
                time.sleep(delays[attempt])
                continue
            raise
    raise last_exc  # pragma: no cover


def analyze_youtube_url(
    api_key: str,
    youtube_url: str,
    num_clips: int = 5,
    min_duration: int = 20,
    max_duration: int = 60,
    topic_focus: str = "",
    model: str = "gemini-3.8-flash",
    transcript_fallback: Optional[str] = None,
    video_duration: Optional[float] = None,
) -> tuple[AnalysisResult, str]:
    """Analyze a YouTube video with Gemini and return ranked viral clip candidates.

    Tries direct YouTube URL multimodal understanding first (free tier supports up to 8h/day
    of public YouTube videos). Falls back to timestamped transcript analysis if provided.
    Returns (AnalysisResult, method_used).
    """
    if not api_key.strip():
        raise ValueError("Google Gemini API key is required.")

    client = genai.Client(api_key=api_key.strip())
    prompt = _build_prompt(num_clips, min_duration, max_duration, topic_focus)

    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=AnalysisResult,
        temperature=0.4,
    )

    last_error: Optional[Exception] = None

    # Primary: Direct YouTube URL understanding (sees visuals + audio)
    try:
        response = _generate_with_retry(
            client,
            model,
            [
                types.Part.from_uri(file_uri=youtube_url, mime_type="video/*"),
                prompt,
            ],
            config,
        )
        parsed = _parse_response(response.text)
        return _normalize_clips(parsed, video_duration), "gemini_youtube_multimodal"
    except Exception as exc:
        last_error = exc

    # Fallback: Timestamped transcript extracted via yt-dlp
    if transcript_fallback and transcript_fallback.strip():
        transcript_prompt = (
            f"{prompt}\n\nHere is the timestamped transcript of the video (timestamps in seconds):\n\n"
            f"{transcript_fallback[:120000]}"
        )
        response = _generate_with_retry(client, model, transcript_prompt, config)
        parsed = _parse_response(response.text)
        return _normalize_clips(parsed, video_duration), "gemini_transcript_fallback"

    raise RuntimeError(f"Gemini analysis failed: {last_error}")


def _parse_response(raw_text: Optional[str]) -> AnalysisResult:
    if not raw_text:
        raise ValueError("Gemini returned an empty response.")
    cleaned = raw_text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    data = json.loads(cleaned)
    return AnalysisResult(**data)
