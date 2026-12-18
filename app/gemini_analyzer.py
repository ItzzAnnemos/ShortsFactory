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
    opening_impact: Optional[int] = Field(default=None, ge=0, le=100, description="How compelling the first 1-3 seconds are.")
    context_completeness: Optional[int] = Field(default=None, ge=0, le=100, description="Whether the clip makes sense without the rest of the video (100 = fully self-contained).")
    campaign_relevance: Optional[int] = Field(default=None, ge=0, le=100, description="How closely the clip matches the campaign brief (omit if no campaign).")
    compliance: Optional[int] = Field(default=None, ge=0, le=100, description="Whether the clip appears to satisfy the campaign requirements (omit if no campaign). Advisory only.")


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


def _build_prompt(
    num_clips: int,
    min_duration: int,
    max_duration: int,
    topic_focus: str = "",
    campaign_context: str = "",
) -> str:
    focus_line = f"\nAdditional user focus/niche instruction: {topic_focus}" if topic_focus.strip() else ""
    campaign_block = ""
    if campaign_context.strip():
        campaign_block = (
            "\n\nThese clips are for a paid clipping campaign. Campaign brief:\n"
            f"{campaign_context.strip()}\n"
            "Also score `campaign_relevance` (fit with the brief) and `compliance` (appears to respect the "
            "requirements/restrictions) from 0 to 100. A clip can be viral but unsuitable for this campaign; "
            "score it honestly. Never pick a moment that violates the content restrictions."
        )
    return f"""You are an expert short-form video editor and viral content strategist (like OpusClip).
Analyze this video and identify the top {num_clips} most viral, self-contained moments suitable for YouTube Shorts, TikTok, and Instagram Reels.

Rules:
1. Each clip MUST be between {min_duration} and {max_duration} seconds long (end_seconds - start_seconds).
2. Each clip MUST start at a natural sentence/thought boundary with a strong hook and end at a complete, satisfying thought or punchline (never cut off mid-sentence).
3. Do NOT overlap clips significantly; pick distinct high-impact moments across the video.
4. Provide accurate timestamps in seconds (`start_seconds` and `end_seconds`).
5. Score each clip honestly from 0 to 100 on `virality_score` and the 4 sub-scores (`hook_strength`, `flow`, `value`, `shareability`). Not every clip should be 95+ — differentiate the best clip from runner-ups.
6. Write a scroll-stopping `social_caption` with 3-5 relevant hashtags for each clip.
7. Score `opening_impact` (first 1-3 seconds) and `context_completeness` (100 = understandable without the rest of the video). Avoid clips that begin mid-sentence, open with an unexplained reference ("he", "that", "so"), or end before the conclusion.
8. In `reasoning`, explain concretely why this moment was selected.
9. All timestamps MUST lie within the video's actual duration.{focus_line}{campaign_block}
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
    campaign_context: str = "",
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
    prompt = _build_prompt(num_clips, min_duration, max_duration, topic_focus, campaign_context)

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


_SCORE_KEYS = (
    "hook_strength", "flow", "value", "shareability",
    "opening_impact", "context_completeness", "campaign_relevance", "compliance",
)


def _clamp_score(value: Any) -> Optional[int]:
    try:
        return max(0, min(100, int(round(float(value)))))
    except (TypeError, ValueError):
        return None


def _extract_json(text: str) -> Any:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # Models sometimes wrap JSON in prose: take the outermost {...} block.
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise


def _parse_response(raw_text: Optional[str]) -> AnalysisResult:
    """Parse an AI analysis response tolerantly.

    Individual malformed clips are skipped instead of failing the whole analysis;
    scores are coerced and clamped to 0-100. Raises ValueError when nothing usable remains.
    """
    if not raw_text or not raw_text.strip():
        raise ValueError("AI returned an empty response.")
    try:
        data = _extract_json(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"AI returned malformed JSON: {exc}") from exc
    if isinstance(data, list):
        data = {"clips": data}
    if not isinstance(data, dict):
        raise ValueError("AI response is not a JSON object.")

    clips: List[ViralClip] = []
    for raw in data.get("clips") or []:
        if not isinstance(raw, dict):
            continue
        try:
            scores_in = raw.get("scores") if isinstance(raw.get("scores"), dict) else {}
            scores: dict = {}
            for key in _SCORE_KEYS:
                val = _clamp_score(scores_in.get(key, raw.get(key)))
                if val is not None:
                    scores[key] = val
            virality = _clamp_score(raw.get("virality_score"))
            if virality is None:
                core = [scores.get(k) for k in ("hook_strength", "flow", "value", "shareability") if scores.get(k) is not None]
                virality = int(sum(core) / len(core)) if core else 50
            for key in ("hook_strength", "flow", "value", "shareability"):
                scores.setdefault(key, virality)
            clips.append(ViralClip(
                title=str(raw.get("title") or "Untitled clip")[:100],
                hook=str(raw.get("hook") or ""),
                start_seconds=float(raw["start_seconds"]),
                end_seconds=float(raw["end_seconds"]),
                virality_score=virality,
                scores=ScoreBreakdown(**scores),
                reasoning=str(raw.get("reasoning") or ""),
                social_caption=str(raw.get("social_caption") or ""),
            ))
        except (KeyError, TypeError, ValueError):
            continue
    if not clips:
        raise ValueError("AI response contained no valid clips.")
    return AnalysisResult(video_summary=str(data.get("video_summary") or ""), clips=clips)
