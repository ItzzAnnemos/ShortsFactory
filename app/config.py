"""Application configuration.

Precedence (highest first), applied per key:
  1. config.json  — values saved from the Settings UI (non-empty values only)
  2. environment  — process env / .env file
  3. built-in defaults

Clearing a key from the Settings UI removes it from config.json, so the value
falls back to the environment (if set there) or to the default. Secrets are never
returned to the frontend; only whether they are set, their source and a short hint.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from dotenv import load_dotenv
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("SHORTSFACTORY_DATA_DIR") or (BASE_DIR / "data"))
DOWNLOADS_DIR = DATA_DIR / "downloads"
CLIPS_DIR = DATA_DIR / "clips"
JOBS_DIR = DATA_DIR / "jobs"
DB_FILE = DATA_DIR / "shortsfactory.db"
CONFIG_FILE = Path(os.getenv("SHORTSFACTORY_CONFIG_FILE") or (BASE_DIR / "config.json"))

load_dotenv(BASE_DIR / ".env")

for _d in (DATA_DIR, DOWNLOADS_DIR, CLIPS_DIR, JOBS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

SECRET_KEYS = ("gemini_api_key", "groq_api_key", "buffer_api_key")

_DEFAULTS: Dict[str, str] = {
    "ai_provider": "heuristic",
    "gemini_api_key": "",
    "gemini_model": "gemini-3.8-flash",
    "groq_api_key": "",
    "groq_model": "llama-3.3-70b-versatile",
    "ollama_url": "http://localhost:11434",
    "ollama_model": "llama3.1:8b",
    "buffer_api_key": "",
    "video_host_provider": "catbox",
    "cloudinary_cloud_name": "",
    "cloudinary_upload_preset": "",
    "delete_source_after_render": "false",
}

_config_lock = threading.Lock()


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


def _read_saved() -> Dict[str, Any]:
    if not CONFIG_FILE.exists():
        return {}
    try:
        saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except Exception:
        return {}


def _write_saved(saved: Dict[str, Any]) -> None:
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)


def _resolve() -> Dict[str, Dict[str, str]]:
    """Return {key: {"value": ..., "source": "config"|"env"|"default"}}."""
    saved = _read_saved()
    out: Dict[str, Dict[str, str]] = {}
    for key, default in _DEFAULTS.items():
        saved_val = saved.get(key)
        env_val = os.getenv(key.upper())
        if isinstance(saved_val, str) and saved_val.strip():
            out[key] = {"value": saved_val.strip(), "source": "config"}
        elif env_val is not None and env_val.strip():
            out[key] = {"value": env_val.strip(), "source": "env"}
        else:
            out[key] = {"value": default, "source": "default"}
    return out


def load_config() -> AppConfig:
    """Load configuration from config.json, environment variables and defaults."""
    return AppConfig(**{k: v["value"] for k, v in _resolve().items()})


def config_sources() -> Dict[str, str]:
    return {k: v["source"] for k, v in _resolve().items()}


def save_config(updates: Dict[str, Optional[str]], clear: Iterable[str] = ()) -> AppConfig:
    """Persist explicit updates to config.json and remove cleared keys.

    Only keys the user actually saved are written (environment values are never
    copied into config.json). Empty-string updates are ignored; use ``clear``.
    """
    with _config_lock:
        saved = _read_saved()
        for key in clear:
            if key in _DEFAULTS:
                saved.pop(key, None)
        for key, val in updates.items():
            if key in _DEFAULTS and val is not None and str(val).strip():
                saved[key] = str(val).strip()
        _write_saved(saved)
    return load_config()
