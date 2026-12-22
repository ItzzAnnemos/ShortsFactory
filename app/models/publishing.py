from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field

# draft → uploading → queued/scheduled → published; failed/unknown are side states.
# "published" is only set from Buffer's own status=sent or a manual confirmation.
PUBLICATION_STATUSES = ("draft", "uploading", "queued", "scheduled", "published", "failed", "unknown")
SERVICE_TO_PLATFORM = {"tiktok": "tiktok", "instagram": "instagram", "youtube": "youtube"}


class PublishTarget(BaseModel):
    channel_id: str = Field(min_length=1, max_length=100)
    caption: Optional[str] = Field(default=None, max_length=10000)  # override the clip's platform caption
    title: Optional[str] = Field(default=None, max_length=100)  # YouTube only
    youtube_category_id: str = Field(default="22", pattern=r"^\d{1,3}$")


class PublishClipRequest(BaseModel):
    targets: List[PublishTarget] = []
    mode: str = Field(default="addToQueue", pattern="^(addToQueue|customScheduled|shareNow)$")
    due_at: Optional[str] = None
    # Legacy (v1 UI) shape: one caption for all channels.
    channel_ids: List[str] = []
    caption: Optional[str] = None


class ConfirmPublished(BaseModel):
    published_url: str
    published_at: str
