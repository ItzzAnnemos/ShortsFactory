from __future__ import annotations

import itertools
import json
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence

import httpx
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app.video_types import ORDINARY, VideoType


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
    hook: str = Field(description="The first words spoken in the clip, quoted exactly (or the visual moment if nobody speaks).")
    start_seconds: float = Field(ge=0, description="Start as the total number of seconds from the beginning: 7:09 is 429, never 709.")
    end_seconds: float = Field(ge=0, description="End as the total number of seconds from the beginning: 12:30 is 750, never 1230.")
    virality_score: int = Field(ge=0, le=100, description="Overall virality score from 0 to 100.")
    scores: ScoreBreakdown
    reasoning: str = Field(description="Concise explanation of why this moment works as a viral short.")
    social_caption: str = Field(description="Ready-to-post caption for TikTok/Reels/Shorts including 3-5 hashtags.")


class AnalysisResult(BaseModel):
    video_summary: str = Field(description="Brief 1-2 sentence summary of the source video.")
    clips: List[ViralClip] = Field(description="List of extracted viral short candidates.")


# Gemini reads at most 1,048,576 tokens; a 3h18m video needed 1,263,591 (about 106 per second).
MAX_VIDEO_SECONDS = 9500


class GeminiUnavailable(RuntimeError):
    """Gemini is overloaded, rate limited or unreachable (as opposed to a wrong key or a bad request)."""


def _replay_block(heatmap: Optional[List[Dict[str, float]]], limit: int = 10) -> str:
    """Describe YouTube's 'Most Replayed' peaks for the prompt."""
    # The opening segment always scores high simply because every viewer starts there.
    points = [p for p in heatmap or [] if float(p.get("start_time", 0)) > 0 and float(p.get("value", 0)) > 0]
    top = sorted(sorted(points, key=lambda p: p["value"], reverse=True)[:limit], key=lambda p: p["start_time"])
    if not top:
        return ""
    merged: List[List[float]] = []
    for p in top:
        start, end, value = float(p["start_time"]), float(p["end_time"]), float(p["value"])
        if merged and start - merged[-1][1] < 0.5:
            merged[-1][1], merged[-1][2] = end, max(merged[-1][2], value)
        else:
            merged.append([start, end, value])
    lines = "\n".join(f"- {s:.0f}s-{e:.0f}s ({v * 100:.0f}%)" for s, e, v in merged)
    return (
        "\n\nViewers replay these parts of the video the most (YouTube data, 100% = most replayed):\n"
        f"{lines}\n"
        "This is real audience interest: prefer strong moments in or around these parts. The clip must still be a "
        "complete, self-contained thought, so choose a different moment if a replayed part does not work on its own.\n"
        "If the title promises an event (a race, a challenge, a reveal), at least one clip must show that event itself. "
        "Such moments often have little talking; judge them by what happens and how often viewers replay them."
    )


def _build_prompt(
    num_clips: int,
    min_duration: int,
    max_duration: int,
    topic_focus: str = "",
    campaign_context: str = "",
    heatmap: Optional[List[Dict[str, float]]] = None,
    kind: VideoType = ORDINARY,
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
    type_rules = "".join(f"\n{n}. {rule.format(num_clips=num_clips)}" for n, rule in enumerate(kind.find_rules, 11))
    return f"""You are an expert short-form video editor and viral content strategist (like OpusClip).
Analyze this video and identify the top {num_clips} most viral, self-contained moments suitable for YouTube Shorts, TikTok, and Instagram Reels.

Rules:
1. Each clip MUST be between {min_duration} and {max_duration} seconds long (end_seconds - start_seconds).
2. Each clip MUST start at a natural sentence/thought boundary with a strong hook and end at a complete, satisfying thought or punchline (never cut off mid-sentence).
3. Do NOT overlap clips significantly; pick distinct high-impact moments across the video.
4. Provide accurate timestamps as total seconds (`start_seconds` and `end_seconds`): minutes x 60 + seconds, so 7:09 is 429 and not 709. `hook` must quote the words spoken at `start_seconds` exactly.
5. Score each clip honestly from 0 to 100 on `virality_score` and the 4 sub-scores (`hook_strength`, `flow`, `value`, `shareability`). Not every clip should be 95+ — differentiate the best clip from runner-ups.
6. Write a scroll-stopping `social_caption` with 3-5 relevant hashtags for each clip.
7. Score `opening_impact` (first 1-3 seconds) and `context_completeness` (100 = understandable without the rest of the video). Avoid clips that begin mid-sentence, open with an unexplained reference ("he", "that", "so"), or end before the conclusion.
8. In `reasoning`, explain concretely why this moment was selected.
9. All timestamps MUST lie within the video's actual duration.
10. No swear words in `title` or `social_caption`, not even with asterisks.{type_rules}{focus_line}{campaign_block}{_replay_block(heatmap)}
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
    return isinstance(exc, (ConnectionError, TimeoutError, httpx.TransportError)) or any(
        code in msg for code in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "DEADLINE_EXCEEDED")
    )


# Asked in turn when the chosen model is overloaded or its daily allowance is used up. Both have their own
# free allowance; gemini-3.7-flash is left out because it shares the one of gemini-3.8-flash.
BACKUP_MODELS = ("gemini-3.6-flash", "gemini-3.5-flash")
REQUEST_TIMEOUT_SECONDS = 240  # normal answers take 10-170 s; without a limit an unanswered request hangs the job
UPLOAD_READY_SECONDS = 300  # how long Google may take to prepare an uploaded video
TOTAL_WAIT_SECONDS = 480  # no new attempt after this


def make_client(api_key: str) -> genai.Client:
    return genai.Client(api_key=api_key.strip(), http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_SECONDS * 1000))


def _daily_limit_reached(exc: Exception) -> bool:
    return "PerDay" in str(exc)


def plain_reason(exc: Exception) -> str:
    """Explain a Gemini failure without the raw error dump."""
    text = str(exc)
    if _daily_limit_reached(exc):
        return "today's free Gemini requests are used up; they come back at midnight Pacific time"
    if "503" in text or "UNAVAILABLE" in text:
        return "Google's servers are overloaded"
    if "429" in text:
        return "too many requests in a short time"
    return text[:200]


def _generate_with_retry(
    client: genai.Client,
    model: str,
    contents: Any,
    config: types.GenerateContentConfig,
    delays: Sequence[float] = (3, 8, 15, 30),
) -> Any:
    """Ask Gemini, waiting and switching to a backup model while the chosen one is overloaded."""
    order = [model]
    for backup in (m for m in BACKUP_MODELS if m != model):
        order += [backup, model]
    unusable: set = set()  # out of daily allowance, or not available for this key
    busy: Optional[Exception] = None
    started = time.monotonic()
    waits = 0
    for current in itertools.cycle(order):
        if unusable.issuperset(order):
            break
        if current in unusable:
            continue
        try:
            return client.models.generate_content(model=current, contents=contents, config=config)
        except Exception as exc:
            if _is_transient_error(exc):
                busy = busy or exc
            elif current == model:
                raise
            if _daily_limit_reached(exc) or not _is_transient_error(exc):
                unusable.add(current)
                continue  # waiting would not help: ask the next model right away
        if waits >= len(delays) or time.monotonic() - started > TOTAL_WAIT_SECONDS:
            break
        time.sleep(delays[waits])
        waits += 1
    raise busy  # type: ignore[misc]


def small_copy(source: Path) -> Path:
    """A light version for Gemini, which looks at about one picture per second."""
    copy = source.with_suffix(".small.mp4")
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(source), "-map", "0:v:0", "-map", "0:a:0?",
         "-vf", "fps=5,scale='if(gt(iw,ih),-2,min(iw,480))':'if(gt(iw,ih),min(ih,480),-2)'",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "1", "-b:a", "64k", str(copy)],
        check=True, capture_output=True)
    return copy


@contextmanager
def _shared_with_gemini(client: genai.Client, source: Path) -> Iterator[types.Part]:
    """Upload a small copy of a video file for as long as it is needed."""
    copy, remote = source.with_suffix(".small.mp4"), None
    try:
        small_copy(source)
        remote = client.files.upload(file=str(copy), config=types.UploadFileConfig(mime_type="video/mp4"))
        started = time.monotonic()
        while remote.state.name == "PROCESSING" and time.monotonic() - started < UPLOAD_READY_SECONDS:
            time.sleep(3)
            remote = client.files.get(name=remote.name)
        if remote.state.name != "ACTIVE":
            raise RuntimeError("Google could not read the uploaded video.")
        yield types.Part.from_uri(file_uri=remote.uri, mime_type="video/mp4")
    finally:
        copy.unlink(missing_ok=True)
        if remote is not None:
            try:
                client.files.delete(name=remote.name)
            except Exception:  # noqa: BLE001 — Google removes it by itself after two days
                pass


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
    heatmap: Optional[List[Dict[str, float]]] = None,
    kind: VideoType = ORDINARY,
    video_file: Optional[Path] = None,
) -> tuple[AnalysisResult, str]:
    """Analyze a YouTube video, or a file on this computer, with Gemini and return ranked viral clip candidates.

    Tries direct YouTube URL multimodal understanding first (free tier supports up to 8h/day
    of public YouTube videos). Falls back to timestamped transcript analysis if provided.
    Returns (AnalysisResult, method_used).
    """
    if not api_key.strip():
        raise ValueError("Google Gemini API key is required.")

    client = make_client(api_key)
    prompt = _build_prompt(num_clips, min_duration, max_duration, topic_focus, campaign_context, heatmap, kind)

    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=AnalysisResult,
        temperature=0.4,
    )

    last_error: Optional[Exception] = None
    has_transcript = bool(transcript_fallback and transcript_fallback.strip())

    # Primary: Direct YouTube URL understanding (sees visuals + audio)
    try:
        if has_transcript and (video_duration or 0) > MAX_VIDEO_SECONDS:
            raise ValueError("The video is too long for Gemini to watch directly.")
        # With a transcript to fall back on, one quick retry is enough.
        patience = {"delays": (3,)} if has_transcript else {}
        if video_file:
            with _shared_with_gemini(client, video_file) as video:
                response = _generate_with_retry(client, model, [video, prompt], config, **patience)
        else:
            video = types.Part.from_uri(file_uri=youtube_url, mime_type="video/*")
            response = _generate_with_retry(client, model, [video, prompt], config, **patience)
        parsed = _parse_response(response.text)
        return _normalize_clips(parsed, video_duration), "gemini_video_file" if video_file else "gemini_youtube_multimodal"
    except Exception as exc:
        last_error = exc

    # Fallback: Timestamped transcript extracted via yt-dlp
    if has_transcript:
        transcript_prompt = (
            f"{prompt}\n\nHere is the timestamped transcript of the video (timestamps in seconds):\n\n"
            f"{transcript_fallback}"
        )
        try:
            response = _generate_with_retry(client, model, transcript_prompt, config)
            parsed = _parse_response(response.text)
            return _normalize_clips(parsed, video_duration), "gemini_transcript_fallback"
        except Exception as exc:
            last_error = exc

    failure = GeminiUnavailable if last_error is not None and _is_transient_error(last_error) else RuntimeError
    raise failure(f"Gemini analysis failed: {plain_reason(last_error) if last_error else ''}")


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
