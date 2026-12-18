from __future__ import annotations

import json

import pytest

from app import config
from app.errors import ValidationError
from app.validation import (
    redact,
    source_key,
    validate_post_url,
    validate_public_url,
    validate_source_video_url,
    youtube_video_id,
)


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/x", "http://localhost:8000/", "http://127.0.0.1/",
    "http://10.0.0.5/v", "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data",
    "http://[::1]/", "http://2130706433/", "http://0x7f.1/", "http://intranet/", "http://nas.local/v",
    "https://user:pw@youtube.com/watch?v=abcdefghijk", "javascript:alert(1)", "",
])
def test_rejects_unsafe_urls(url):
    with pytest.raises(ValidationError):
        validate_public_url(url)


def test_accepts_public_urls():
    assert validate_public_url(" https://www.youtube.com/watch?v=dQw4w9WgXcQ ") == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    validate_public_url("https://vimeo.com/12345")


def test_youtube_ids_and_source_keys():
    assert youtube_video_id("https://youtu.be/j1pKDa1sHqI?si=abc") == "j1pKDa1sHqI"
    assert youtube_video_id("https://www.youtube.com/watch?v=j1pKDa1sHqI&t=3") == "j1pKDa1sHqI"
    assert youtube_video_id("https://youtube.com/shorts/j1pKDa1sHqI") == "j1pKDa1sHqI"
    assert source_key("https://youtu.be/j1pKDa1sHqI?si=x") == source_key("https://m.youtube.com/watch?v=j1pKDa1sHqI")
    with pytest.raises(ValidationError):
        validate_source_video_url("https://www.youtube.com/watch?v=short")


def test_post_url_must_match_platform():
    validate_post_url("https://www.tiktok.com/@me/video/123", "tiktok")
    validate_post_url("https://youtube.com/shorts/j1pKDa1sHqI", "youtube")
    with pytest.raises(ValidationError):
        validate_post_url("https://www.instagram.com/reel/abc", "tiktok")


def test_redact_removes_secrets_and_auth_headers():
    msg = "HTTP 401 Authorization: Bearer abc.def-123 for key=SECRET123 and sk-live-SECRETVALUE"
    out = redact(msg, ["sk-live-SECRETVALUE"])
    assert "abc.def-123" not in out and "SECRET123" not in out and "SECRETVALUE" not in out


def test_config_precedence_and_clearing(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "env-groq-key")
    assert config.load_config().groq_api_key == "env-groq-key"
    assert config.config_sources()["groq_api_key"] == "env"

    config.save_config({"groq_api_key": "ui-groq-key", "buffer_api_key": "ui-buffer-key"})
    assert config.load_config().groq_api_key == "ui-groq-key"  # config.json beats env
    assert config.config_sources()["groq_api_key"] == "config"
    saved = json.loads(config.CONFIG_FILE.read_text())
    assert "gemini_api_key" not in saved  # env/default values are never copied into config.json

    config.save_config({}, clear=["groq_api_key", "buffer_api_key"])
    assert config.load_config().groq_api_key == "env-groq-key"  # falls back to env
    assert config.load_config().buffer_api_key == ""  # fully cleared
    assert config.config_sources()["buffer_api_key"] == "default"

    config.save_config({"buffer_api_key": "   "})  # blank update keeps current value
    assert config.load_config().buffer_api_key == ""
