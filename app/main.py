from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from app.analyzer import analyze_video
from app.buffer_client import create_buffer_post, fetch_channels, upload_video_for_buffer
from app.config import CLIPS_DIR, DOWNLOADS_DIR, JOBS_DIR, load_config, save_config
from app.video_processor import (
    check_dependencies,
    download_video_and_subs,
    fetch_video_metadata,
    generate_ass_subtitles,
    parse_vtt_to_cues,
    render_clip,
    transcribe_with_whisper,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="ShortsFactory", version="1.0.0")


class ConfigUpdateRequest(BaseModel):
    ai_provider: Optional[str] = None
    gemini_api_key: Optional[str] = None
    gemini_model: Optional[str] = None
    groq_api_key: Optional[str] = None
    groq_model: Optional[str] = None
    ollama_url: Optional[str] = None
    ollama_model: Optional[str] = None
    buffer_api_key: Optional[str] = None
    video_host_provider: Optional[str] = None
    cloudinary_cloud_name: Optional[str] = None
    cloudinary_upload_preset: Optional[str] = None
    delete_source_after_render: Optional[str] = None


class CreateJobRequest(BaseModel):
    youtube_url: str
    num_clips: int = Field(default=5, ge=1, le=10)
    min_duration: int = Field(default=20, ge=10, le=90)
    max_duration: int = Field(default=60, ge=15, le=120)
    framing: str = Field(default="crop")  # "crop" | "blur"
    burn_captions: bool = Field(default=True)
    topic_focus: str = Field(default="")


class PublishClipRequest(BaseModel):
    channel_ids: List[str]
    caption: str
    mode: str = Field(default="addToQueue")  # "addToQueue" | "customScheduled"
    due_at: Optional[str] = None


def _job_path(job_id: str) -> Path:
    if not job_id.replace("-", "").isalnum():
        raise HTTPException(status_code=400, detail="Invalid job ID")
    return JOBS_DIR / f"{job_id}.json"


def _load_job(job_id: str) -> Dict[str, Any]:
    path = _job_path(job_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Job not found")
    return json.loads(path.read_text(encoding="utf-8"))


def _save_job(job_id: str, data: Dict[str, Any]) -> None:
    _job_path(job_id).write_text(json.dumps(data, indent=2), encoding="utf-8")


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    html_file = STATIC_DIR / "index.html"
    return HTMLResponse(content=html_file.read_text(encoding="utf-8"))


@app.get("/api/health")
async def health() -> Dict[str, Any]:
    cfg = load_config()
    deps = check_dependencies()
    return {
        "dependencies": deps,
        "ready": deps["yt_dlp"] and deps["ffmpeg"],
        "ai_provider": cfg.ai_provider,
        "has_gemini_key": bool(cfg.gemini_api_key),
        "has_groq_key": bool(cfg.groq_api_key),
        "has_buffer_key": bool(cfg.buffer_api_key),
    }


@app.get("/api/config")
async def get_config() -> Dict[str, Any]:
    cfg = load_config()
    return {
        "ai_provider": cfg.ai_provider,
        "has_gemini_key": bool(cfg.gemini_api_key),
        "gemini_key_masked": _mask_secret(cfg.gemini_api_key),
        "gemini_model": cfg.gemini_model,
        "has_groq_key": bool(cfg.groq_api_key),
        "groq_key_masked": _mask_secret(cfg.groq_api_key),
        "groq_model": cfg.groq_model,
        "ollama_url": cfg.ollama_url,
        "ollama_model": cfg.ollama_model,
        "has_buffer_key": bool(cfg.buffer_api_key),
        "buffer_key_masked": _mask_secret(cfg.buffer_api_key),
        "video_host_provider": cfg.video_host_provider,
        "cloudinary_cloud_name": cfg.cloudinary_cloud_name,
        "cloudinary_upload_preset": cfg.cloudinary_upload_preset,
        "delete_source_after_render": cfg.delete_source_after_render,
    }


@app.post("/api/config")
async def update_config(req: ConfigUpdateRequest) -> Dict[str, Any]:
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    save_config(updates)
    return await get_config()


@app.get("/api/cache/downloads")
async def get_download_cache() -> Dict[str, Any]:
    files = [p for p in DOWNLOADS_DIR.iterdir() if p.is_file()]
    total_bytes = sum(p.stat().st_size for p in files)
    return {"files_count": len(files), "total_bytes": total_bytes}


@app.delete("/api/cache/downloads")
async def clear_download_cache() -> Dict[str, Any]:
    files = [p for p in DOWNLOADS_DIR.iterdir() if p.is_file()]
    freed = 0
    for p in files:
        freed += p.stat().st_size
        p.unlink(missing_ok=True)
    return {"deleted_files": len(files), "freed_bytes": freed}


@app.get("/api/buffer/channels")
async def list_buffer_channels() -> Dict[str, Any]:
    cfg = load_config()
    if not cfg.buffer_api_key:
        raise HTTPException(status_code=400, detail="Buffer API key is not configured.")
    try:
        channels = await fetch_channels(cfg.buffer_api_key)
        return {"channels": channels}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/jobs")
async def list_jobs() -> Dict[str, Any]:
    jobs: List[Dict[str, Any]] = []
    for p in sorted(JOBS_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            jobs.append({
                "job_id": data["job_id"],
                "youtube_url": data.get("youtube_url", ""),
                "status": data.get("status", "unknown"),
                "created_at": data.get("created_at", ""),
                "video_title": (data.get("video_meta") or {}).get("title", ""),
                "clip_count": len(data.get("clips") or []),
            })
        except Exception:
            continue
    return {"jobs": jobs}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str) -> Dict[str, Any]:
    return _load_job(job_id)


@app.post("/api/jobs")
async def create_job(req: CreateJobRequest, background_tasks: BackgroundTasks) -> Dict[str, Any]:
    cfg = load_config()
    if cfg.ai_provider == "gemini" and not cfg.gemini_api_key:
        raise HTTPException(status_code=400, detail="Gemini is selected, but no Gemini API key is set in Settings.")
    if cfg.ai_provider == "groq" and not cfg.groq_api_key:
        raise HTTPException(status_code=400, detail="Groq is selected, but no Groq API key is set in Settings.")

    deps = check_dependencies()
    if not (deps["yt_dlp"] and deps["ffmpeg"]):
        raise HTTPException(
            status_code=500,
            detail=f"Missing system tools: yt-dlp={deps['yt_dlp']}, ffmpeg={deps['ffmpeg']}.",
        )

    job_id = uuid.uuid4().hex[:12]
    job_data: Dict[str, Any] = {
        "job_id": job_id,
        "youtube_url": req.youtube_url.strip(),
        "status": "queued",
        "step": "Starting pipeline...",
        "progress": 5,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "options": req.model_dump(),
        "video_meta": None,
        "video_summary": "",
        "analysis_method": "",
        "clips": [],
        "error": None,
    }
    _save_job(job_id, job_data)
    background_tasks.add_task(_run_pipeline, job_id, req)
    return job_data


def _run_pipeline(job_id: str, req: CreateJobRequest) -> None:
    job = _load_job(job_id)
    cfg = load_config()

    def update(status: str, step: str, progress: int, **extra: Any) -> None:
        job["status"] = status
        job["step"] = step
        job["progress"] = progress
        job.update(extra)
        _save_job(job_id, job)

    try:
        update("running", "Fetching YouTube video metadata...", 12)
        meta = fetch_video_metadata(req.youtube_url.strip())
        update(
            "running",
            f"Downloading source video & subtitles: {meta.title}",
            25,
            video_meta={
                "video_id": meta.video_id,
                "title": meta.title,
                "duration": meta.duration,
                "uploader": meta.uploader,
                "thumbnail": meta.thumbnail,
                "webpage_url": meta.webpage_url,
            },
        )

        source_mp4, vtt_path = download_video_and_subs(req.youtube_url.strip(), meta.video_id)
        cues = parse_vtt_to_cues(vtt_path)
        if not cues:
            update("running", "YouTube captions unavailable — transcribing audio locally with Whisper...", 36)
            cues = transcribe_with_whisper(source_mp4, meta.video_id)

        update("running", f"Analyzing video ({cfg.ai_provider}) for viral moments...", 48)
        analysis, method = analyze_video(
            cfg=cfg,
            youtube_url=meta.webpage_url,
            video_title=meta.title,
            video_duration=meta.duration,
            cues=cues,
            heatmap=meta.heatmap,
            tags=meta.tags,
            num_clips=req.num_clips,
            min_duration=req.min_duration,
            max_duration=req.max_duration,
            topic_focus=req.topic_focus,
        )

        clip_out_dir = CLIPS_DIR / job_id
        clip_out_dir.mkdir(parents=True, exist_ok=True)

        total = max(1, len(analysis.clips))
        rendered_clips: List[Dict[str, Any]] = []

        for idx, clip in enumerate(analysis.clips):
            pct = 55 + int((idx / total) * 40)
            update("running", f"Rendering vertical clip {idx + 1}/{total}: {clip.title}", pct)

            mp4_name = f"clip_{idx + 1}.mp4"
            thumb_name = f"clip_{idx + 1}.jpg"
            ass_name = f"clip_{idx + 1}.ass"

            ass_path: Optional[Path] = None
            if req.burn_captions and cues:
                ass_path = generate_ass_subtitles(
                    cues,
                    clip.start_seconds,
                    clip.end_seconds,
                    clip_out_dir / ass_name,
                )

            render_clip(
                source_mp4=source_mp4,
                start_sec=clip.start_seconds,
                end_sec=clip.end_seconds,
                output_mp4=clip_out_dir / mp4_name,
                thumb_jpg=clip_out_dir / thumb_name,
                framing=req.framing,
                ass_path=ass_path,
                cues=cues if req.burn_captions else None,
            )

            rendered_clips.append({
                "index": idx,
                "rank": idx + 1,
                "title": clip.title,
                "hook": clip.hook,
                "start_seconds": clip.start_seconds,
                "end_seconds": clip.end_seconds,
                "duration": round(clip.end_seconds - clip.start_seconds, 1),
                "virality_score": clip.virality_score,
                "scores": clip.scores.model_dump(),
                "reasoning": clip.reasoning,
                "social_caption": clip.social_caption,
                "video_url": f"/api/clips/{job_id}/{mp4_name}",
                "thumbnail_url": f"/api/clips/{job_id}/{thumb_name}",
                "filename": mp4_name,
                "public_url": None,
                "published_posts": [],
            })

        if cfg.delete_source_after_render == "true" and source_mp4.exists():
            source_mp4.unlink(missing_ok=True)

        update(
            "completed",
            f"Done! Extracted and rendered {len(rendered_clips)} ranked shorts.",
            100,
            video_summary=analysis.video_summary,
            analysis_method=method,
            clips=rendered_clips,
        )
    except Exception as exc:
        update("failed", "Pipeline failed", 100, error=str(exc))


@app.get("/api/clips/{job_id}/{filename}")
async def serve_clip(job_id: str, filename: str) -> FileResponse:
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    _job_path(job_id)  # validates job_id
    file_path = CLIPS_DIR / job_id / filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Clip file not found")
    media_type = "video/mp4" if filename.endswith(".mp4") else "image/jpeg"
    return FileResponse(path=file_path, media_type=media_type, filename=filename)


@app.post("/api/jobs/{job_id}/clips/{clip_index}/publish")
async def publish_clip(job_id: str, clip_index: int, req: PublishClipRequest) -> Dict[str, Any]:
    cfg = load_config()
    if not cfg.buffer_api_key:
        raise HTTPException(status_code=400, detail="Buffer API key is not configured in Settings.")
    if not req.channel_ids:
        raise HTTPException(status_code=400, detail="Select at least one Buffer channel.")

    job = _load_job(job_id)
    clips = job.get("clips") or []
    if clip_index < 0 or clip_index >= len(clips):
        raise HTTPException(status_code=404, detail="Clip not found")

    clip = clips[clip_index]
    clip_path = CLIPS_DIR / job_id / clip["filename"]

    # Reuse public_url if already uploaded for this clip
    public_url = clip.get("public_url")
    if not public_url:
        try:
            public_url = await upload_video_for_buffer(
                video_path=clip_path,
                provider=cfg.video_host_provider,
                cloudinary_cloud_name=cfg.cloudinary_cloud_name,
                cloudinary_upload_preset=cfg.cloudinary_upload_preset,
            )
            clip["public_url"] = public_url
            _save_job(job_id, job)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Public video upload failed: {exc}")

    results: List[Dict[str, Any]] = []
    for channel_id in req.channel_ids:
        try:
            post = await create_buffer_post(
                api_key=cfg.buffer_api_key,
                channel_id=channel_id,
                text=req.caption,
                video_url=public_url,
                mode=req.mode,
                due_at=req.due_at,
            )
            entry = {"channel_id": channel_id, "ok": True, "post": post}
            clip.setdefault("published_posts", []).append(entry)
            results.append(entry)
        except Exception as exc:
            results.append({"channel_id": channel_id, "ok": False, "error": str(exc)})

    _save_job(job_id, job)
    return {"public_url": public_url, "results": results}
