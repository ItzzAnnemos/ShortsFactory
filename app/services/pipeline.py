"""Clipping pipeline: metadata → download → transcript → analysis → render.

This is the original ShortsFactory pipeline moved out of main.py. Changes:
- Each step records completion in the job, so ``retry`` resumes instead of redoing work
  (download/whisper were already cached on disk; the analysis result and rendered clips
  are now reused too).
- ``render_job_clip`` is the single render path, shared by the pipeline and re-render.
- Campaign context goes to the analyzer; results go through clip_quality post-processing.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

from app import config, job_store, video_types
from app.analyzer import analyze_video
from app.config import load_config
from app.gemini_analyzer import MAX_VIDEO_SECONDS, GeminiUnavailable, plain_reason
from app.job_store import ClipStatus
from app.services import branding, clip_quality, uploads
from app.services.campaign_service import CampaignService, analysis_context
from app.services.caption_service import build_platform_captions
from app.services.compliance import evaluate_compliance
from app.services.source_info import (
    DOWNLOAD_PROGRESS_START,
    format_download_step,
    human_bytes,
    human_duration,
    overall_download_progress,
)
from app.services.story_editor import edit_stories
from app.shorts.composer import render_short
from app.validation import redact_with_config
from app.video_processor import (
    DownloadProgress,
    SubtitleCue,
    download_video_and_subs,
    fetch_video_metadata,
    parse_vtt_to_cues,
    transcribe_with_whisper,
)


def _set(job_id: str, **fields: Any) -> None:
    job_store.update_job(job_id, lambda j: j.update(fields))


def _mark_step(job_id: str, step: str) -> None:
    def _fn(j: Dict[str, Any]) -> None:
        if step not in j["completed_steps"]:
            j["completed_steps"].append(step)
    job_store.update_job(job_id, _fn)


PROGRESS_WRITE_INTERVAL = 2.0  # seconds between job-file writes while downloading


def download_progress_reporter(job_id: str, clock: Callable[[], float] = time.monotonic) -> Callable[[DownloadProgress, int, int], None]:
    """Build a yt-dlp progress callback that writes throttled, human-readable progress to the job."""
    last = {"at": float("-inf")}

    def report(p: DownloadProgress, stream_no: int, stream_count: int) -> None:
        now = clock()
        if p.status != "finished" and now - last["at"] < PROGRESS_WRITE_INTERVAL:
            return
        last["at"] = now
        _set(job_id, step=format_download_step(p, stream_no, stream_count),
             progress=overall_download_progress(p, stream_no, stream_count))
    return report


def load_source(job: Dict[str, Any]) -> Tuple[Path, List[SubtitleCue]]:
    """Return the cached source video and transcript cues (re-downloading only if missing)."""
    meta = job["video_meta"]
    if uploads.is_upload(job["youtube_url"]):
        source_mp4, cues = uploads.prepare(job["youtube_url"]), []
    else:
        source_mp4, vtt_path = download_video_and_subs(job["youtube_url"], meta["video_id"])
        cues = parse_vtt_to_cues(vtt_path)
    if not cues:
        cues = transcribe_with_whisper(source_mp4, meta["video_id"])
    return source_mp4, cues


def discard_source(url: str, source_mp4: Path) -> None:
    """Free the space if the user chose so. Their own files stay: those cannot be downloaded again."""
    if load_config().delete_source_after_render == "true" and not uploads.is_upload(url):
        source_mp4.unlink(missing_ok=True)


def render_job_clip(job_id: str, clip: Dict[str, Any], source_mp4: Path, cues: List[SubtitleCue]) -> None:
    """Render one clip's MP4 + thumbnail from its stored settings."""
    out_dir = config.CLIPS_DIR / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"clip_{clip['index'] + 1}"
    job = job_store.load_job(job_id)
    chosen = (job.get("options") or {}).get("video_type")
    render_short(
        source_mp4, clip["start_seconds"], clip["end_seconds"], out_dir / f"{name}.mp4", out_dir / f"{name}.jpg", cues,
        framing_mode=clip.get("framing") or "crop",
        burn_captions=bool(clip.get("burn_captions")),
        music=bool(clip.get("music", True)),
        edit=clip.get("edit"),
        music_folder=config.DATA_DIR / "music",
        # Jobs from before types existed may be streams, so there the webcam is still searched for.
        webcam_layout=video_types.get(chosen).webcam_layout if chosen else True,
        overlay=branding.for_campaign(CampaignService().find(job.get("campaign_id"))),
    )


def _clip_record(job_id: str, idx: int, clip: Dict[str, Any], opts: Dict[str, Any]) -> Dict[str, Any]:
    mp4_name, thumb_name = f"clip_{idx + 1}.mp4", f"clip_{idx + 1}.jpg"
    return job_store.normalize_clip({
        "index": idx,
        "rank": idx + 1,
        "title": clip["title"],
        "hook": clip.get("hook", ""),
        "start_seconds": clip["start_seconds"],
        "end_seconds": clip["end_seconds"],
        "duration": round(clip["end_seconds"] - clip["start_seconds"], 1),
        "virality_score": clip.get("virality_score", 0),
        "scores": clip.get("scores", {}),
        "reasoning": clip.get("reasoning", ""),
        "selection_explanation": clip.get("selection_explanation", ""),
        "quality_flags": clip.get("quality_flags", []),
        "campaign_suitability_score": clip.get("campaign_suitability_score"),
        "social_caption": clip.get("social_caption", ""),
        "video_url": f"/api/clips/{job_id}/{mp4_name}",
        "thumbnail_url": f"/api/clips/{job_id}/{thumb_name}",
        "filename": mp4_name,
        "framing": opts.get("framing", "crop"),
        "burn_captions": bool(opts.get("burn_captions", True)),
        "music": bool(opts.get("music", True)),
        "edit": clip.get("edit") or {},
        "render_status": "pending",
        "status": ClipStatus.GENERATED,
    })


def run_pipeline(job_id: str) -> None:
    cfg = load_config()
    try:
        job = job_store.load_job(job_id)
        opts = job["options"]
        url = job["youtube_url"]
        campaign = CampaignService().find(job.get("campaign_id"))
        done = set(job.get("completed_steps") or [])

        # 1. Metadata
        if "metadata" not in done or not job.get("video_meta"):
            _set(job_id, status="running", step="Fetching video metadata...", progress=12, error=None)
            meta = fetch_video_metadata(url)
            _set(job_id, video_meta={
                "video_id": meta.video_id, "title": meta.title, "duration": meta.duration,
                "uploader": meta.uploader, "thumbnail": meta.thumbnail, "webpage_url": meta.webpage_url,
                "heatmap": meta.heatmap, "tags": meta.tags,
                "estimated_download_bytes": meta.estimated_download_bytes,
            })
            _mark_step(job_id, "metadata")
        job = job_store.load_job(job_id)
        meta = job["video_meta"]

        # 2. Download (cached on disk) + transcript
        if uploads.is_upload(url):
            _set(job_id, status="running", step="Preparing your video file...", progress=DOWNLOAD_PROGRESS_START, error=None)
            source_mp4, cues = uploads.prepare(url), []
        else:
            size = f", ~{human_bytes(meta['estimated_download_bytes'])}" if meta.get("estimated_download_bytes") else ""
            _set(job_id, status="running", progress=DOWNLOAD_PROGRESS_START, error=None,
                 step=f"Preparing download: {meta['title']} ({human_duration(meta.get('duration'))}{size})")
            source_mp4, vtt_path = download_video_and_subs(url, meta["video_id"], on_progress=download_progress_reporter(job_id))
            _set(job_id, step="Source video ready.", progress=35)
            cues = parse_vtt_to_cues(vtt_path)
        if not cues:
            _set(job_id, step="Writing down what is said...", progress=36)
            cues = transcribe_with_whisper(source_mp4, meta["video_id"], on_progress=lambda part: _set(
                job_id, step=f"Writing down what is said: {part * 100:.0f}%...", progress=36 + int(part * 11)))
        _mark_step(job_id, "download")

        # 3. Analysis (reused on retry)
        job = job_store.load_job(job_id)
        if not job.get("analysis_result") or job.get("ask_gemini_again"):
            notice = None
            if job.get("use_built_in_rules"):
                cfg = cfg.model_copy(update={"ai_provider": "heuristic"})
                notice = "Gemini was unavailable, so the built-in rules picked these clips instead."
            _set(job_id, step=f"Analyzing video ({cfg.ai_provider}) for viral moments...", progress=48)
            kind = video_types.get(opts.get("video_type"))
            request = dict(
                youtube_url=meta.get("webpage_url") or url,
                video_title=meta["title"],
                video_duration=meta["duration"],
                cues=cues,
                heatmap=meta.get("heatmap") or [],
                tags=meta.get("tags") or [],
                num_clips=min(12, opts["num_clips"] * 2),  # extra candidates, so only the best survive
                min_duration=opts["min_duration"],
                max_duration=opts["max_duration"],
                topic_focus=opts.get("topic_focus", ""),
                campaign_context=analysis_context(campaign),
                kind=kind,
                video_file=source_mp4 if uploads.is_upload(url) else None,
            )
            try:
                analysis, method = analyze_video(cfg=cfg, **request)
            except GeminiUnavailable as exc:
                _wait_for_gemini(job_id, redact_with_config(exc)[:250])
                if job["clips"]:
                    discard_source(url, source_mp4)
                return
            if method == "gemini_transcript_fallback" and meta["duration"] <= MAX_VIDEO_SECONDS:
                notice = ("Gemini could not watch this video, so it only read what is said. "
                          "Moments without talking may be missed; a new job later may find better ones.")
            limits = dict(min_duration=opts["min_duration"], max_duration=opts["max_duration"])
            refine = dict(video_duration=meta["duration"], cues=cues, campaign=campaign, **limits)
            ranked, dropped = clip_quality.refine_clips([c.model_dump() for c in analysis.clips], **refine)
            if ranked and cues and method.startswith("gemini"):
                _set(job_id, step="Checking each story and choosing the strongest opening...", progress=52)
                try:
                    ranked, rejected = edit_stories(cfg.gemini_api_key, cfg.gemini_model, meta["title"], ranked, cues,
                                                    campaign_context=analysis_context(campaign), heatmap=meta.get("heatmap"),
                                                    kind=kind, **limits)
                    for clip in ranked:
                        clip["quality_flags"] = []
                        clip["scores"].pop("context_completeness", None)  # measured again on the new edges
                    ranked, duplicates = clip_quality.refine_clips(ranked, edited=True, **refine)
                    dropped += rejected + duplicates
                except Exception as exc:  # noqa: BLE001 — the clips are still usable without this pass
                    notice = f"The story check was skipped, so these clips are less polished. ({redact_with_config(plain_reason(exc))})"
                    for clip in ranked:
                        clip.setdefault("edit", {"hook_text": clip["title"][:70]})  # an opening headline all the same
            ranked = ranked[: opts["num_clips"]]
            if not ranked:
                raise RuntimeError("Analysis produced no valid clips. " + "; ".join(dropped[:5]))
            clips = [_clip_record(job_id, i, c, opts) for i, c in enumerate(ranked)]
            for clip in clips:
                clip["platform_captions"] = build_platform_captions(clip, campaign)
            _set(job_id, analysis_result={"method": method, "dropped": dropped}, analysis_method=method,
                 analysis_warnings=dropped, analysis_notice=notice, video_summary=analysis.video_summary, clips=clips, ask_gemini_again=False)
            _mark_step(job_id, "analysis")

        # 4. Render (skips clips already rendered by a previous attempt)
        job = job_store.load_job(job_id)
        total = max(1, len(job["clips"]))
        waiting = [c for c in job["clips"]
                   if not (c.get("render_status") == "ready" and (config.CLIPS_DIR / job_id / c["filename"]).exists())]
        finished = total - len(waiting)
        _set(job_id, step=f"Editing {len(waiting)} shorts: framing, captions and music...", progress=55 + int(finished / total * 40))
        with ThreadPoolExecutor(max_workers=2) as pool:  # two at a time keeps the computer responsive
            renders = {pool.submit(render_job_clip, job_id, c, source_mp4, cues): c for c in waiting}
            for done_render in as_completed(renders):
                done_render.result()
                _mark_clip_rendered(job_id, renders[done_render]["index"])
                finished += 1
                _set(job_id, step=f"Edited {finished} of {total} shorts...", progress=55 + int(finished / total * 40))

        discard_source(url, source_mp4)

        job = job_store.load_job(job_id)
        _set(job_id, status="completed", progress=100,
             step=f"Done! Extracted and rendered {len(job['clips'])} ranked shorts. Watch them and post the ones you like.")
        _mark_step(job_id, "render")
        _notify_ready(job_id)
    except Exception as exc:  # noqa: BLE001 — record any failure on the job
        try:
            _set(job_id, status="failed", step="Pipeline failed — use Retry to resume", progress=100,
                 error=redact_with_config(exc))
        except Exception:
            pass


def _wait_for_gemini(job_id: str, reason: str) -> None:
    """Let the person decide what to do, or keep the clips they already have."""
    def _fn(j: Dict[str, Any]) -> None:
        if j["clips"]:
            j.update(status="completed", step="Gemini is still unavailable.", progress=100, ask_gemini_again=False, use_built_in_rules=True,
                     analysis_notice=f"Gemini is still unavailable, so these are the clips you already had. ({reason})")
        else:
            j.update(status="paused", step="Gemini is unavailable right now", error=reason)
    job_store.update_job(job_id, _fn)


def _mark_clip_rendered(job_id: str, idx: int) -> None:
    def _fn(j: Dict[str, Any]) -> None:
        campaign = CampaignService().find(j.get("campaign_id"))  # it may have changed meanwhile
        c = job_store.get_clip(j, idx)
        job_store.mark_clip_rendered(c)
        c.update(evaluate_compliance(c, campaign, j.get("source_check")))
    job_store.update_job(job_id, _fn)


def _notify_ready(job_id: str) -> None:
    try:
        from app.services.notification_service import NotificationService

        job = job_store.load_job(job_id)
        title = (job.get("video_meta") or {}).get("title") or job["youtube_url"]
        NotificationService().emit(
            kind="clips_ready", title=f"{len(job['clips'])} clips ready for review",
            body=title, link_type="job", link_id=job_id, dedupe_key=f"clips_ready:{job_id}:{job.get('created_at')}",
        )
    except Exception:
        pass
