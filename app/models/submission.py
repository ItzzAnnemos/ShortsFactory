from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, field_validator

from app.models.campaign import PLATFORMS

SUBMISSION_STATUSES = ("pending", "submitted", "approved", "rejected")
# Allowed transitions. A rejected submission may be re-submitted (e.g. after fixing the post).
TRANSITIONS = {
    "pending": {"submitted"},
    "submitted": {"approved", "rejected"},
    "rejected": {"submitted"},
    "approved": set(),
}


class SubmissionCreate(BaseModel):
    campaign_id: str
    job_id: str
    clip_index: int = Field(ge=0)
    platform: str
    social_account: str = Field(default="", max_length=200)
    publication_id: Optional[str] = None
    buffer_post_id: Optional[str] = None
    published_url: Optional[str] = None
    published_at: Optional[str] = None
    notes: str = Field(default="", max_length=4000)

    @field_validator("platform")
    @classmethod
    def _platform(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if v not in PLATFORMS:
            raise ValueError(f"platform must be one of {', '.join(PLATFORMS)}")
        return v


class SubmissionUpdate(BaseModel):
    social_account: Optional[str] = Field(default=None, max_length=200)
    published_url: Optional[str] = None
    published_at: Optional[str] = None
    submission_url: Optional[str] = None
    notes: Optional[str] = Field(default=None, max_length=4000)


class MarkSubmitted(BaseModel):
    submitted_at: Optional[str] = None  # defaults to now
    submission_url: Optional[str] = None
    note: str = Field(default="", max_length=2000)


class MarkReviewed(BaseModel):
    reason: str = Field(default="", max_length=2000)
