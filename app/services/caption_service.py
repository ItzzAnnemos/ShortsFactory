"""Platform-specific captions (TikTok, Instagram Reels, YouTube Shorts)."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from app.models.campaign import PLATFORMS

# Limits from Buffer's documentation (developers.buffer.com/guides/character-limits.html).
LIMITS = {
    "tiktok": {"caption": 2200},  # 2,200 when the post has a video
    "instagram": {"caption": 2200, "hashtags": 30},
    "youtube": {"title": 100, "description": 5000},
}
_HASHTAG_RE = re.compile(r"(?<!\w)#[\w]+", re.UNICODE)


def split_hashtags(text: str) -> Tuple[str, List[str]]:
    tags: List[str] = []
    for t in _HASHTAG_RE.findall(text or ""):
        if t.lower() not in {x.lower() for x in tags}:
            tags.append(t)
    body = _HASHTAG_RE.sub("", text or "")
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return body, tags


def _merge_tags(*groups: List[str]) -> List[str]:
    out: List[str] = []
    for group in groups:
        for t in group or []:
            t = t if t.startswith("#") else f"#{t}"
            if t.lower() not in {x.lower() for x in out}:
                out.append(t)
    return out


def target_platforms(campaign: Optional[Dict[str, Any]]) -> List[str]:
    allowed = (campaign or {}).get("allowed_platforms") or []
    return list(allowed) if allowed else list(PLATFORMS)


def build_platform_captions(clip: Dict[str, Any], campaign: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Generate editable per-platform captions from the clip caption and campaign requirements."""
    body, tags = split_hashtags(clip.get("social_caption") or clip.get("hook") or clip.get("title") or "")
    required = (campaign or {}).get("required_hashtags") or []
    required_text = ((campaign or {}).get("required_caption_text") or "").strip()
    if required_text and required_text.lower() not in body.lower():
        body = f"{body}\n\n{required_text}".strip()

    out: Dict[str, Dict[str, Any]] = {}
    for platform in target_platforms(campaign):
        if platform == "youtube":
            yt_tags = _merge_tags(required, tags, ["#shorts"])
            out["youtube"] = {
                "title": (clip.get("title") or body.split("\n")[0])[: LIMITS["youtube"]["title"]],
                "description": body,
                "tags": [t.lstrip("#") for t in yt_tags],
            }
        else:
            out[platform] = {"caption": body, "hashtags": _merge_tags(required, tags)}
    return out


def compose_post_text(platform: str, cfg: Dict[str, Any]) -> str:
    """The text that is actually sent to Buffer for a platform."""
    if platform == "youtube":
        tags = " ".join(f"#{t.lstrip('#')}" for t in cfg.get("tags") or [])
        return f"{cfg.get('description', '').strip()}\n\n{tags}".strip()
    tags = " ".join(cfg.get("hashtags") or [])
    return f"{cfg.get('caption', '').strip()}\n\n{tags}".strip()


def caption_problems(platform: str, cfg: Dict[str, Any]) -> List[str]:
    problems: List[str] = []
    limits = LIMITS.get(platform, {})
    if platform == "youtube":
        title = (cfg.get("title") or "").strip()
        if not title:
            problems.append("YouTube Shorts needs a title.")
        elif len(title) > limits["title"]:
            problems.append(f"YouTube title is {len(title)} characters (max {limits['title']}).")
        text = compose_post_text(platform, cfg)
        if len(text) > limits["description"]:
            problems.append(f"YouTube description is {len(text)} characters (max {limits['description']}).")
    else:
        text = compose_post_text(platform, cfg)
        if not text:
            problems.append(f"{platform.title()} caption is empty.")
        if len(text) > limits.get("caption", 10**9):
            problems.append(f"{platform.title()} caption is {len(text)} characters (max {limits['caption']}).")
        max_tags = limits.get("hashtags")
        if max_tags and len(cfg.get("hashtags") or []) > max_tags:
            problems.append(f"{platform.title()} allows at most {max_tags} hashtags.")
    return problems


def sanitize_platform_captions(raw: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Validate user-edited platform captions (unknown platforms/fields are rejected)."""
    from app.errors import ValidationError

    out: Dict[str, Dict[str, Any]] = {}
    for platform, cfg in (raw or {}).items():
        if platform not in PLATFORMS:
            raise ValidationError(f"Unknown platform '{platform}'.")
        if not isinstance(cfg, dict):
            raise ValidationError(f"Caption settings for {platform} must be an object.")
        if platform == "youtube":
            tags = cfg.get("tags") or []
            if isinstance(tags, str):
                tags = [t for t in re.split(r"[\s,]+", tags) if t]
            out[platform] = {
                "title": str(cfg.get("title") or "")[:500],
                "description": str(cfg.get("description") or "")[:10000],
                "tags": [str(t).lstrip("#")[:100] for t in tags][:60],
            }
        else:
            tags = cfg.get("hashtags") or []
            if isinstance(tags, str):
                tags = [t for t in re.split(r"[\s,]+", tags) if t]
            out[platform] = {
                "caption": str(cfg.get("caption") or "")[:10000],
                "hashtags": _merge_tags([str(t)[:100] for t in tags][:60]),
            }
    return out
