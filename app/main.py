from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import config, job_store
from app.api import analytics as analytics_api
from app.api import campaigns as campaigns_api
from app.api import jobs as jobs_api
from app.api import publishing as publishing_api
from app.api import submissions as submissions_api
from app.buffer_client import fetch_channels
from app.config import SECRET_KEYS, config_sources, load_config, save_config
from app.db import get_db
from app.errors import ConfirmationRequiredError, DomainError, ValidationError
from app.validation import redact_with_config
from app.video_processor import check_dependencies

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="ShortsFactory", version="2.0.0")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.exception_handler(DomainError)
async def _domain_error_handler(_: Request, exc: DomainError) -> JSONResponse:
    body: Dict[str, Any] = {"detail": exc.message}
    if isinstance(exc, ConfirmationRequiredError):
        body["confirmation_required"] = exc.code
    return JSONResponse(status_code=exc.status_code, content=body)


@app.on_event("startup")
def _startup() -> None:
    get_db()  # creates / migrates data/shortsfactory.db
    job_store.recover_interrupted_jobs()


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
    clear: List[str] = []


def _secret_hint(value: str) -> str:
    """Never return a secret; only enough to recognise which key is saved."""
    if not value:
        return ""
    return f"••••{value[-4:]}" if len(value) >= 12 else "••••"


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse(content=(STATIC_DIR / "index.html").read_text(encoding="utf-8"))


@app.get("/api/health")
def health() -> Dict[str, Any]:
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
def get_config() -> Dict[str, Any]:
    cfg = load_config()
    sources = config_sources()
    out: Dict[str, Any] = {
        "ai_provider": cfg.ai_provider,
        "gemini_model": cfg.gemini_model,
        "groq_model": cfg.groq_model,
        "ollama_url": cfg.ollama_url,
        "ollama_model": cfg.ollama_model,
        "video_host_provider": cfg.video_host_provider,
        "cloudinary_cloud_name": cfg.cloudinary_cloud_name,
        "cloudinary_upload_preset": cfg.cloudinary_upload_preset,
        "delete_source_after_render": cfg.delete_source_after_render,
        "sources": sources,
    }
    for key in SECRET_KEYS:
        short = key.replace("_api_key", "")
        value = getattr(cfg, key)
        out[f"has_{short}_key"] = bool(value)
        out[f"{short}_key_masked"] = _secret_hint(value)
        out[f"{short}_key_source"] = sources[key] if value else "unset"
    return out


@app.post("/api/config")
def update_config(req: ConfigUpdateRequest) -> Dict[str, Any]:
    data = req.model_dump()
    clear = data.pop("clear") or []
    unknown = [k for k in clear if k not in config_sources()]
    if unknown:
        raise ValidationError(f"Unknown setting(s): {', '.join(unknown)}")
    if data.get("ai_provider") and data["ai_provider"] not in ("heuristic", "groq", "ollama", "gemini"):
        raise ValidationError("Unknown AI provider.")
    if data.get("video_host_provider") and data["video_host_provider"] not in ("catbox", "cloudinary"):
        raise ValidationError("Unknown video host provider.")
    save_config({k: v for k, v in data.items() if v is not None}, clear=clear)
    return get_config()


@app.get("/api/cache/downloads")
def get_download_cache() -> Dict[str, Any]:
    files = [p for p in config.DOWNLOADS_DIR.iterdir() if p.is_file()]
    return {"files_count": len(files), "total_bytes": sum(p.stat().st_size for p in files)}


@app.delete("/api/cache/downloads")
def clear_download_cache() -> Dict[str, Any]:
    files = [p for p in config.DOWNLOADS_DIR.iterdir() if p.is_file()]
    freed = 0
    for p in files:
        freed += p.stat().st_size
        p.unlink(missing_ok=True)
    return {"deleted_files": len(files), "freed_bytes": freed}


@app.get("/api/buffer/channels")
async def list_buffer_channels() -> Dict[str, Any]:
    cfg = load_config()
    if not cfg.buffer_api_key:
        raise ValidationError("Buffer API key is not configured.")
    try:
        channels = await fetch_channels(cfg.buffer_api_key)
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(redact_with_config(exc))
    from app.services.publishing_service import describe_channel

    return {"channels": [describe_channel(ch) for ch in channels]}


app.include_router(campaigns_api.router)
app.include_router(jobs_api.router)
app.include_router(publishing_api.router)
app.include_router(submissions_api.router)
app.include_router(analytics_api.router)
