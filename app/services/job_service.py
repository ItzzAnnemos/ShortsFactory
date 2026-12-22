"""Job creation (campaign-aware), listing and retry."""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app import job_store
from app.errors import ConfirmationRequiredError, ConflictError, ValidationError
from app.job_store import ClipStatus
from app.services import uploads
from app.services.campaign_service import CampaignService, campaign_snapshot, check_source, effective_job_options
from app.timeutil import now_iso
from app.validation import validate_source_video_url
from app.video_types import TYPES


class CreateJobRequest(BaseModel):
    youtube_url: str
    num_clips: int = Field(default=5, ge=1, le=10)
    min_duration: int = Field(default=20, ge=10, le=90)
    max_duration: int = Field(default=60, ge=15, le=120)
    framing: str = Field(default="crop", pattern="^(crop|blur)$")
    burn_captions: bool = Field(default=True)
    music: bool = Field(default=True)
    topic_focus: str = Field(default="", max_length=500)
    campaign_id: Optional[str] = None
    video_type: Optional[str] = Field(default=None, description="Key of a type in app/video_types")
    acknowledge_source_warning: bool = False

    @field_validator("video_type")
    @classmethod
    def _known_type(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in {t.key for t in TYPES}:
            raise ValueError("Unknown kind of video.")
        return value

    @model_validator(mode="after")
    def _range(self) -> "CreateJobRequest":
        if self.min_duration > self.max_duration:
            raise ValueError("min_duration cannot be greater than max_duration")
        return self


def build_job(req: CreateJobRequest) -> Dict[str, Any]:
    url, meta = req.youtube_url, None
    if uploads.is_upload(url):
        file = uploads.info(url)
        meta = {"video_id": url[len(uploads.PREFIX):], "title": file["title"], "duration": file["duration"], "uploader": "", "thumbnail": "",
                "webpage_url": "", "heatmap": [], "tags": [], "estimated_download_bytes": None}
    else:
        url = validate_source_video_url(url)
    campaign = None
    if req.campaign_id:
        campaign = CampaignService().get(req.campaign_id)
        if campaign["status"] in ("archived", "completed"):
            raise ValidationError(f"Campaign '{campaign['name']}' is {campaign['status']}; reactivate it to create new jobs.")
    source = check_source(campaign, url)
    if campaign and not source["approved"] and not req.acknowledge_source_warning:
        raise ConfirmationRequiredError(source["message"], code="source_not_authorized")

    opts = effective_job_options(campaign, req.model_dump(exclude={"acknowledge_source_warning"}))
    opts["youtube_url"] = url
    job_id = uuid.uuid4().hex[:12]
    return {
        "job_id": job_id,
        "youtube_url": url,
        "status": "queued",
        "step": "Starting pipeline...",
        "progress": 5,
        "created_at": now_iso(),
        "options": opts,
        "campaign_id": campaign["id"] if campaign else None,
        "campaign_snapshot": campaign_snapshot(campaign) if campaign else None,
        "source_check": {**source, "acknowledged": bool(req.acknowledge_source_warning) and not source["approved"]},
        "video_meta": meta,
        "video_summary": "",
        "analysis_method": "",
        "clips": [],
        "completed_steps": ["metadata"] if meta else [],
        "error": None,
    }


def _clips_in_use(job: Dict[str, Any]) -> bool:
    return any(c["status"] not in (ClipStatus.GENERATED, ClipStatus.IN_REVIEW, ClipStatus.REJECTED)
               or c["published_posts"] or c["render_status"] == "rendering" for c in job["clips"])


def prepare_retry(job_id: str, built_in_rules: bool = False) -> Dict[str, Any]:
    """Continue a job that failed, that waits because Gemini was busy, or whose clips came from the built-in rules."""
    def _fn(job: Dict[str, Any]) -> Dict[str, Any]:
        status = job.get("status")
        if status == "paused":
            job["use_built_in_rules"] = built_in_rules
        elif status == "completed" and job.get("use_built_in_rules") and not built_in_rules:
            job.update(ask_gemini_again=True, use_built_in_rules=False)
        elif status != "failed":
            raise ConflictError(f"This job cannot be retried (it is {status}).")
        if job.get("ask_gemini_again") and _clips_in_use(job):
            raise ConflictError("Some of these clips are approved or posted, so they are not replaced. Start a new job instead.")
        job.update(status="queued", step="Retrying from the last completed step...", progress=5, error=None)
        return job
    return job_store.update_job(job_id, _fn)


def job_summaries(limit: int = 30, campaign_id: Optional[str] = None) -> List[Dict[str, Any]]:
    campaigns = {c["id"]: c for c in CampaignService().list(include_archived=True)}
    out: List[Dict[str, Any]] = []
    for data in job_store.iter_jobs():
        if campaign_id and data.get("campaign_id") != campaign_id:
            continue
        clips = data.get("clips") or []
        c = campaigns.get(data.get("campaign_id") or "")
        out.append({
            "job_id": data["job_id"],
            "youtube_url": data.get("youtube_url", ""),
            "status": data.get("status", "unknown"),
            "created_at": data.get("created_at", ""),
            "video_title": (data.get("video_meta") or {}).get("title", ""),
            "clip_count": len(clips),
            "campaign_id": data.get("campaign_id"),
            "campaign_name": c["name"] if c else None,
            "clip_status_counts": _count(c2.get("status") for c2 in clips),
        })
        if len(out) >= limit:
            break
    return out


def _count(values) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return out
