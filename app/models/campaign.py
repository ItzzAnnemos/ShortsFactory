from __future__ import annotations

import re
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

PLATFORMS = ("tiktok", "instagram", "youtube")
CAMPAIGN_STATUSES = ("draft", "active", "paused", "completed", "archived")
SOURCE_PERMISSIONS = ("authorized", "restricted", "unverified")
PROVIDERS = ("contentrewards", "other")

_HASHTAG_RE = re.compile(r"^#[\w]{1,100}$", re.UNICODE)


def _as_value_error(url: str, field: str) -> str:
    from app.errors import ValidationError
    from app.validation import validate_public_url

    try:
        return validate_public_url(url, field)
    except ValidationError as exc:
        raise ValueError(exc.message)


class CampaignSource(BaseModel):
    url: str
    permission: str = "unverified"
    note: str = ""

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        return _as_value_error(v, "Source URL")

    @field_validator("permission")
    @classmethod
    def _perm(cls, v: str) -> str:
        v = (v or "unverified").strip().lower()
        if v not in SOURCE_PERMISSIONS:
            raise ValueError(f"permission must be one of {', '.join(SOURCE_PERMISSIONS)}")
        return v


OverlayPosition = Literal["top", "top_left", "top_right", "bottom", "bottom_left", "bottom_right", "full"]
OverlaySize = Literal["small", "medium", "large"]


class CampaignOverlay(BaseModel):
    image: str = Field(pattern=r"^[0-9a-f]{12}$")
    position: OverlayPosition = "top"
    size: OverlaySize = "medium"
    shadow: bool = False


def _normalize_hashtags(values: List[str]) -> List[str]:
    out: List[str] = []
    for raw in values:
        for token in re.split(r"[\s,]+", raw or ""):
            token = token.strip()
            if not token:
                continue
            tag = token if token.startswith("#") else f"#{token}"
            if not _HASHTAG_RE.match(tag):
                raise ValueError(f"Invalid hashtag: {token!r}")
            if tag.lower() not in {t.lower() for t in out}:
                out.append(tag)
    return out


class CampaignFields(BaseModel):
    """Every campaign setting is optional unless the campaign specifies it."""

    name: Optional[str] = Field(default=None, max_length=120)
    provider: Optional[str] = None
    campaign_url: Optional[str] = None
    status: Optional[str] = None
    sources: Optional[List[CampaignSource]] = None
    allowed_platforms: Optional[List[str]] = None
    min_duration: Optional[int] = Field(default=None, ge=5, le=600)
    max_duration: Optional[int] = Field(default=None, ge=5, le=600)
    required_hashtags: Optional[List[str]] = None
    required_caption_text: Optional[str] = Field(default=None, max_length=2000)
    required_branding: Optional[str] = Field(default=None, max_length=2000)
    overlay: Optional[CampaignOverlay] = None
    any_source: Optional[bool] = None
    content_restrictions: Optional[str] = Field(default=None, max_length=4000)
    max_submissions: Optional[int] = Field(default=None, ge=0, le=100000)
    submission_deadline_minutes: Optional[int] = Field(default=None, ge=1, le=60 * 24 * 30)
    cpm: Optional[float] = Field(default=None, ge=0, le=10000)
    max_budget: Optional[float] = Field(default=None, ge=0)
    fee_percentage: Optional[float] = Field(default=None, ge=0, le=100)
    budget_remaining: Optional[float] = Field(default=None, ge=0)
    # Analysis context
    description: Optional[str] = Field(default=None, max_length=4000)
    niche: Optional[str] = Field(default=None, max_length=300)
    target_audience: Optional[str] = Field(default=None, max_length=500)
    preferred_style: Optional[str] = Field(default=None, max_length=500)
    required_hook: Optional[str] = Field(default=None, max_length=500)
    notes: Optional[str] = Field(default=None, max_length=8000)

    @field_validator("name")
    @classmethod
    def _name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip()
        if not v:
            raise ValueError("name must not be empty")
        return v

    @field_validator("provider")
    @classmethod
    def _provider(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip().lower()
        if v not in PROVIDERS:
            raise ValueError(f"provider must be one of {', '.join(PROVIDERS)}")
        return v

    @field_validator("status")
    @classmethod
    def _status(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip().lower()
        if v not in CAMPAIGN_STATUSES:
            raise ValueError(f"status must be one of {', '.join(CAMPAIGN_STATUSES)}")
        return v

    @field_validator("campaign_url")
    @classmethod
    def _campaign_url(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        return _as_value_error(v, "Campaign URL")

    @field_validator("allowed_platforms")
    @classmethod
    def _platforms(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        out: List[str] = []
        for p in v:
            p = (p or "").strip().lower()
            if p not in PLATFORMS:
                raise ValueError(f"platform must be one of {', '.join(PLATFORMS)}")
            if p not in out:
                out.append(p)
        return out

    @field_validator("required_hashtags")
    @classmethod
    def _hashtags(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        return None if v is None else _normalize_hashtags(v)

    @field_validator(
        "required_caption_text", "required_branding", "content_restrictions", "description",
        "niche", "target_audience", "preferred_style", "required_hook", "notes",
    )
    @classmethod
    def _strip(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None


class CampaignCreate(CampaignFields):
    name: str = Field(max_length=120)


class CampaignUpdate(CampaignFields):
    pass
