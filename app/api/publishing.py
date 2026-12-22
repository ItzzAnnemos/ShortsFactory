from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.models.publishing import ConfirmPublished, PublishClipRequest
from app.services.publishing_service import PublishingService

router = APIRouter(prefix="/api", tags=["publishing"])


class MarkFailed(BaseModel):
    reason: str = Field(default="", max_length=2000)


@router.post("/jobs/{job_id}/clips/{clip_index}/publish")
async def publish_clip(job_id: str, clip_index: int, req: PublishClipRequest) -> Dict[str, Any]:
    return await PublishingService().publish(job_id, clip_index, req)


class PostEverywhere(BaseModel):
    acknowledge_warnings: bool = False
    immediately: bool = False
    channel_ids: Optional[List[str]] = None  # None means every channel that can be used


@router.post("/jobs/{job_id}/clips/{clip_index}/post")
async def post_everywhere(job_id: str, clip_index: int, req: PostEverywhere) -> Dict[str, Any]:
    return await PublishingService().post_everywhere(job_id, clip_index, req.acknowledge_warnings, req.immediately, req.channel_ids)


@router.post("/jobs/{job_id}/clips/{clip_index}/deleted-in-buffer")
async def deleted_in_buffer(job_id: str, clip_index: int) -> Dict[str, Any]:
    return await PublishingService().release_deleted(job_id, clip_index)


@router.get("/publishing")
def list_publications(job_id: str = "", clip_index: Optional[int] = None, campaign_id: str = "", status: str = "") -> Dict[str, Any]:
    return {"publications": PublishingService().list(job_id=job_id or None, clip_index=clip_index,
                                                     campaign_id=campaign_id or None, status=status or None)}


@router.get("/publishing/{post_id}")
def get_publication(post_id: str) -> Dict[str, Any]:
    return PublishingService().get(post_id)


@router.post("/publishing/{post_id}/refresh")
async def refresh_publication(post_id: str) -> Dict[str, Any]:
    return await PublishingService().refresh_from_buffer(post_id)


@router.post("/publishing/{post_id}/confirm-published")
def confirm_published(post_id: str, req: ConfirmPublished) -> Dict[str, Any]:
    return PublishingService().confirm_published(post_id, req)


@router.post("/publishing/{post_id}/mark-failed")
def mark_failed(post_id: str, req: MarkFailed) -> Dict[str, Any]:
    return PublishingService().mark_failed(post_id, req.reason)
