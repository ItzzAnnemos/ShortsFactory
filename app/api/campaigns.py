from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter

from app.models.campaign import CampaignCreate, CampaignUpdate
from app.services.campaign_service import CampaignService, check_source
from app.services.clip_review_service import campaign_changed
from app.services.job_service import job_summaries

router = APIRouter(prefix="/api/campaigns", tags=["campaigns"])


@router.get("")
def list_campaigns(include_archived: bool = False) -> Dict[str, Any]:
    return {"campaigns": CampaignService().list(include_archived=include_archived)}


@router.post("")
def create_campaign(req: CampaignCreate) -> Dict[str, Any]:
    return CampaignService().create(req)


@router.get("/{campaign_id}")
def get_campaign(campaign_id: str) -> Dict[str, Any]:
    campaign = CampaignService().get(campaign_id)
    return {**campaign, "jobs": job_summaries(limit=200, campaign_id=campaign_id)}


@router.put("/{campaign_id}")
def update_campaign(campaign_id: str, req: CampaignUpdate) -> Dict[str, Any]:
    campaign = CampaignService().update(campaign_id, req)
    campaign_changed(campaign_id)
    return campaign


@router.delete("/{campaign_id}")
def archive_campaign(campaign_id: str) -> Dict[str, Any]:
    """Archives (soft-deletes) the campaign; jobs, posts and submissions keep their history."""
    return CampaignService().archive(campaign_id)


@router.get("/{campaign_id}/check-source")
def check_campaign_source(campaign_id: str, url: str) -> Dict[str, Any]:
    return check_source(CampaignService().get(campaign_id), url)
