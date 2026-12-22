from __future__ import annotations

import re
from typing import Any, Dict, List

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import FileResponse

from app import config, job_store
from app.config import load_config
from app.errors import NotFoundError, ValidationError
from app.services import clip_review_service as review
from app.services import uploads
from app.services.job_service import CreateJobRequest, build_job, job_summaries, prepare_retry
from app.services.pipeline import run_pipeline
from app.services.source_info import describe_source
from app.validation import redact_with_config, validate_source_video_url
from app.video_processor import check_dependencies
from app.video_types import TYPES

router = APIRouter(prefix="/api", tags=["jobs"])
_CLIP_FILE_RE = re.compile(r"^clip_\d{1,3}\.(mp4|jpg)$")


def _require_tools() -> None:
    cfg = load_config()
    if cfg.ai_provider == "gemini" and not cfg.gemini_api_key:
        raise ValidationError("Gemini is selected, but no Gemini API key is set in Settings.")
    if cfg.ai_provider == "groq" and not cfg.groq_api_key:
        raise ValidationError("Groq is selected, but no Groq API key is set in Settings.")
    deps = check_dependencies()
    if not (deps["yt_dlp"] and deps["ffmpeg"]):
        raise ValidationError(f"Missing system tools: yt-dlp={deps['yt_dlp']}, ffmpeg={deps['ffmpeg']}.")


@router.get("/source-info")
def source_info(url: str) -> Dict[str, Any]:
    """Preview a source video (title, duration, estimated download size, long-video warning)."""
    url = validate_source_video_url(url)
    deps = check_dependencies()
    if not deps["yt_dlp"]:
        raise ValidationError("yt-dlp is required to read video information.")
    try:
        return describe_source(url)
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(f"Could not read video information: {redact_with_config(exc)}")


@router.post("/uploads")
async def upload_video(request: Request, name: str) -> Dict[str, Any]:
    """Receive a video file as the plain request body, so that hours of video never have to fit in memory."""
    # Browsers do not let other websites send this content type here.
    if request.headers.get("content-type") != "application/octet-stream":
        raise ValidationError("Send the file as application/octet-stream.")
    return await uploads.save(name, int(request.headers.get("content-length") or 0), request.stream())


@router.get("/video-types")
def list_video_types() -> List[Dict[str, str]]:
    return [{"key": t.key, "label": t.label, "hint": t.hint} for t in TYPES]


@router.get("/jobs")
def list_jobs(limit: int = 30, campaign_id: str = "") -> Dict[str, Any]:
    return {"jobs": job_summaries(limit=max(1, min(limit, 500)), campaign_id=campaign_id or None)}


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> Dict[str, Any]:
    return job_store.load_job(job_id)


@router.post("/jobs")
def create_job(req: CreateJobRequest, background_tasks: BackgroundTasks) -> Dict[str, Any]:
    job = build_job(req)  # validates URL, campaign and source authorization first
    _require_tools()
    job_store.create_job(job)
    background_tasks.add_task(run_pipeline, job["job_id"])
    return job


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: str, background_tasks: BackgroundTasks, built_in_rules: bool = False) -> Dict[str, Any]:
    _require_tools()
    job = prepare_retry(job_id, built_in_rules)
    background_tasks.add_task(run_pipeline, job_id)
    return job


@router.get("/clips/{job_id}/{filename}")
def serve_clip(job_id: str, filename: str) -> FileResponse:
    if not _CLIP_FILE_RE.match(filename):
        raise ValidationError("Invalid filename")
    if not job_store.job_exists(job_id):
        raise NotFoundError("Job not found")
    base = (config.CLIPS_DIR / job_id).resolve()
    file_path = (base / filename).resolve()
    if base not in file_path.parents or not file_path.is_file():
        raise NotFoundError("Clip file not found")
    media_type = "video/mp4" if filename.endswith(".mp4") else "image/jpeg"
    return FileResponse(path=file_path, media_type=media_type, filename=filename)


# ---- Clip review ------------------------------------------------------------------

@router.put("/jobs/{job_id}/clips/{clip_index}")
def update_clip(job_id: str, clip_index: int, req: review.ClipUpdate) -> Dict[str, Any]:
    return review.update_clip(job_id, clip_index, req)


@router.post("/jobs/{job_id}/clips/{clip_index}/approve")
def approve_clip(job_id: str, clip_index: int, req: review.ReviewDecision) -> Dict[str, Any]:
    return review.approve_clip(job_id, clip_index, req)


@router.post("/jobs/{job_id}/clips/{clip_index}/reject")
def reject_clip(job_id: str, clip_index: int, req: review.ReviewDecision) -> Dict[str, Any]:
    return review.reject_clip(job_id, clip_index, req)


@router.post("/jobs/{job_id}/clips/{clip_index}/regenerate-captions")
def regenerate_captions(job_id: str, clip_index: int) -> Dict[str, Any]:
    return review.regenerate_captions(job_id, clip_index)


@router.post("/jobs/{job_id}/clips/{clip_index}/rerender")
def rerender_clip(job_id: str, clip_index: int, req: review.RerenderRequest, background_tasks: BackgroundTasks) -> Dict[str, Any]:
    deps = check_dependencies()
    if not (deps["yt_dlp"] and deps["ffmpeg"]):
        raise ValidationError("yt-dlp and ffmpeg are required to re-render clips.")
    clip = review.request_rerender(job_id, clip_index, req)
    background_tasks.add_task(review.perform_rerender, job_id, clip_index)
    return clip
