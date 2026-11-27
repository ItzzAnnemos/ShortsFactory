from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DOWNLOADS_DIR = DATA_DIR / "downloads"
CLIPS_DIR = DATA_DIR / "clips"
JOBS_DIR = DATA_DIR / "jobs"
CONFIG_FILE = BASE_DIR / "config.json"

load_dotenv(BASE_DIR / ".env")

for _d in (DATA_DIR, DOWNLOADS_DIR, CLIPS_DIR, JOBS_DIR):
    _d.mkdir(parents=True, exist_ok=True)


class AppConfig(BaseModel):
    ai_provider: str = "heuristic"  # "heuristic" | "groq" | "ollama" | "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1:8b"
    buffer_api_key: str = ""
    video_host_provider: str = "catbox"  # "catbox" | "cloudinary"
    cloudinary_cloud_name: str = ""
    cloudinary_upload_preset: str = ""
    delete_source_after_render: str = "false"


def load_config() -> AppConfig:
    """Load configuration from environment variables and local config.json."""
    data: Dict[str, Any] = {
        "ai_provider": os.getenv("AI_PROVIDER", "heuristic"),
        "gemini_api_key": os.getenv("GEMINI_API_KEY", ""),
        "gemini_model": os.getenv("GEMINI_MODEL", "gemini-3.8-flash"),
        "groq_api_key": os.getenv("GROQ_API_KEY", ""),
        "groq_model": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
        "ollama_url": os.getenv("OLLAMA_URL", "http://localhost:11434"),
        "ollama_model": os.getenv("OLLAMA_MODEL", "llama3.1:8b"),
        "buffer_api_key": os.getenv("BUFFER_API_KEY", ""),
        "video_host_provider": os.getenv("VIDEO_HOST_PROVIDER", "catbox"),
        "cloudinary_cloud_name": os.getenv("CLOUDINARY_CLOUD_NAME", ""),
        "cloudinary_upload_preset": os.getenv("CLOUDINARY_UPLOAD_PRESET", ""),
        "delete_source_after_render": os.getenv("DELETE_SOURCE_AFTER_RENDER", "false"),
    }
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            for key, val in saved.items():
                if key in data and isinstance(val, str) and val.strip():
                    data[key] = val.strip()
        except Exception:
            pass
    return AppConfig(**data)


def save_config(updates: Dict[str, Optional[str]]) -> AppConfig:
    """Persist non-empty configuration updates to config.json."""
    current = load_config().model_dump()
    for key, val in updates.items():
        if key in current and val is not None:
            current[key] = val.strip()
    CONFIG_FILE.write_text(json.dumps(current, indent=2), encoding="utf-8")
    return AppConfig(**current)
