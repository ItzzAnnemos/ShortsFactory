"""Clip review: edit, approve/reject, re-render, regenerate captions, lifecycle status."""
from __future__ import annotations

import os
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field

from app import job_store
from app.errors import ConfirmationRequiredError, ConflictError, ValidationError
from app.job_store import ClipStatus
from app.services import clip_quality
from app.services.campaign_service import CampaignService, check_source
from app.services.caption_service import build_platform_captions, sanitize_platform_captions
from app.services.compliance import evaluate_compliance
from app.timeutil import now_iso
from app.validation import redact_with_config

MAX_RENDER_SECONDS = 180.0
LOCKED_FOR_RENDER = {ClipStatus.SCHEDULED, ClipStatus.PUBLISHED, ClipStatus.SUBMISSION_REQUIRED,
                     ClipStatus.SUBMITTED, ClipStatus.VERIFIED}


class ClipUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    social_caption: Optional[str] = Field(default=None, max_length=5000)
    notes: Optional[str] = Field(default=None, max_length=8000)
    platform_captions: Optional[Dict[str, Dict[str, Any]]] = None


class ReviewDecision(BaseModel):
    note: str = Field(default="", max_length=2000)
    acknowledge_warnings: bool = False


class RerenderRequest(BaseModel):
    start_seconds: Optional[float] = None
    end_seconds: Optional[float] = None
    framing: Optional[str] = Field(default=None, pattern="^(crop|blur)$")
    burn_captions: Optional[bool] = None
    music: Optional[bool] = None
    hook_text: Optional[str] = Field(default=None, max_length=70)


def _campaign(job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return CampaignService().find(job.get("campaign_id"))


def _history(clip: Dict[str, Any], action: str, to_status: str, note: str = "") -> None:
    clip["review_history"].append({"at": now_iso(), "action": action, "from": clip.get("status"), "to": to_status, "note": note})
    clip["status"] = to_status


def _reevaluate(job: Dict[str, Any], clip: Dict[str, Any], campaign: Optional[Dict[str, Any]]) -> None:
    clip.update(evaluate_compliance(clip, campaign, job.get("source_check")))


def campaign_changed(campaign_id: str) -> None:
    """Check the clips a campaign already has against its new requirements."""
    campaign = CampaignService().get(campaign_id)

    def _fn(job: Dict[str, Any]) -> None:
        check = check_source(campaign, job["youtube_url"])
        acknowledged = bool((job.get("source_check") or {}).get("acknowledged"))
        job["source_check"] = {**check, "acknowledged": acknowledged}
        for clip in job["clips"]:
            _reevaluate(job, clip, campaign)

    for job in list(job_store.iter_jobs()):
        if job.get("campaign_id") == campaign_id:
            with job_store.job_lock(job["job_id"]):
                path = job_store.job_path(job["job_id"])
                changed_at = path.stat().st_mtime
                job_store.update_job(job["job_id"], _fn)
                os.utime(path, (changed_at, changed_at))  # keeps its place in the list of videos


def update_clip(job_id: str, clip_index: int, req: ClipUpdate) -> Dict[str, Any]:
    changes = req.model_dump(exclude_unset=True)
    if "platform_captions" in changes:
        changes["platform_captions"] = sanitize_platform_captions(changes["platform_captions"] or {})
    if "title" in changes and not (changes["title"] or "").strip():
        raise ValidationError("Title must not be empty.")

    def _fn(job: Dict[str, Any]) -> Dict[str, Any]:
        clip = job_store.get_clip(job, clip_index)
        for key, val in changes.items():
            if key == "platform_captions":
                clip["platform_captions"] = {**clip.get("platform_captions", {}), **val}
            elif val is not None:
                clip[key] = val.strip() if key == "title" else val
        if clip["status"] == ClipStatus.GENERATED:
            _history(clip, "edit", ClipStatus.IN_REVIEW)
        _reevaluate(job, clip, _campaign(job))
        return clip
    return job_store.update_job(job_id, _fn)


def approve_clip(job_id: str, clip_index: int, req: ReviewDecision) -> Dict[str, Any]:
    def _fn(job: Dict[str, Any]) -> Dict[str, Any]:
        clip = job_store.get_clip(job, clip_index)
        if clip["status"] not in (ClipStatus.GENERATED, ClipStatus.IN_REVIEW, ClipStatus.REJECTED):
            raise ConflictError(f"Clip cannot be approved from status '{clip['status']}'.")
        if clip.get("render_status") != "ready":
            raise ConflictError("Clip is not rendered yet (or the last render failed).")
        _reevaluate(job, clip, _campaign(job))
        serious = [w for w in clip["compliance_warnings"] if w["severity"] == "high"]
        if serious and not req.acknowledge_warnings:
            raise ConfirmationRequiredError(
                "This clip has serious compliance warnings: " + " ".join(w["message"] for w in serious),
                code="compliance_warnings",
            )
        _history(clip, "approve", ClipStatus.APPROVED, req.note)
        clip["approved_at"] = now_iso()
        clip["approved_with_warnings"] = [w["code"] for w in serious]
        return clip
    return job_store.update_job(job_id, _fn)


def reject_clip(job_id: str, clip_index: int, req: ReviewDecision) -> Dict[str, Any]:
    def _fn(job: Dict[str, Any]) -> Dict[str, Any]:
        clip = job_store.get_clip(job, clip_index)
        if clip["status"] not in (ClipStatus.GENERATED, ClipStatus.IN_REVIEW, ClipStatus.APPROVED, ClipStatus.FAILED):
            raise ConflictError(f"Clip cannot be rejected from status '{clip['status']}' (it is already scheduled or published).")
        _history(clip, "reject", ClipStatus.REJECTED, req.note)
        return clip
    return job_store.update_job(job_id, _fn)


def regenerate_captions(job_id: str, clip_index: int) -> Dict[str, Any]:
    def _fn(job: Dict[str, Any]) -> Dict[str, Any]:
        clip = job_store.get_clip(job, clip_index)
        campaign = _campaign(job)
        clip["platform_captions"] = build_platform_captions(clip, campaign)
        if clip["status"] == ClipStatus.GENERATED:
            _history(clip, "edit", ClipStatus.IN_REVIEW)
        _reevaluate(job, clip, campaign)
        return clip
    return job_store.update_job(job_id, _fn)


def request_rerender(job_id: str, clip_index: int, req: RerenderRequest) -> Dict[str, Any]:
    """Validate new settings and mark the clip for re-rendering. The caller runs ``perform_rerender``."""
    def _fn(job: Dict[str, Any]) -> Dict[str, Any]:
        clip = job_store.get_clip(job, clip_index)
        if clip["status"] in LOCKED_FOR_RENDER:
            raise ConflictError("Clip is already scheduled/published; it can no longer be re-rendered.")
        if clip.get("render_status") == "rendering":
            raise ConflictError("Clip is already being re-rendered.")
        start = clip["start_seconds"] if req.start_seconds is None else float(req.start_seconds)
        end = clip["end_seconds"] if req.end_seconds is None else float(req.end_seconds)
        duration_limit = float((job.get("video_meta") or {}).get("duration") or 0)
        if start < 0:
            raise ValidationError("Start timestamp cannot be negative.")
        if end <= start:
            raise ValidationError("End timestamp must be after the start timestamp.")
        if duration_limit and end > duration_limit + 0.01:
            raise ValidationError(f"End timestamp exceeds the source video duration ({duration_limit:.1f}s).")
        if end - start < clip_quality.MIN_CLIP_SECONDS:
            raise ValidationError(f"Clip must be at least {clip_quality.MIN_CLIP_SECONDS:.0f}s long.")
        if end - start > MAX_RENDER_SECONDS:
            raise ValidationError(f"Clip must be at most {MAX_RENDER_SECONDS:.0f}s long.")
        clip["start_seconds"], clip["end_seconds"] = round(start, 2), round(end, 2)
        clip["duration"] = round(end - start, 1)
        if req.framing is not None:
            clip["framing"] = req.framing
        if req.burn_captions is not None:
            clip["burn_captions"] = req.burn_captions
        if req.music is not None:
            clip["music"] = req.music
        if req.hook_text is not None:
            clip["edit"]["hook_text"] = req.hook_text.strip()
        clip["render_status"] = "rendering"
        clip["render_error"] = None
        clip["buffer_assets"] = {}  # the uploaded copy no longer matches the clip
        if clip["status"] in (ClipStatus.APPROVED, ClipStatus.GENERATED, ClipStatus.FAILED):
            _history(clip, "rerender", ClipStatus.IN_REVIEW, "Re-render requires a fresh review")
        return clip
    return job_store.update_job(job_id, _fn)


def perform_rerender(job_id: str, clip_index: int) -> None:
    from app.services.pipeline import discard_source, load_source, render_job_clip

    try:
        job = job_store.load_job(job_id)
        clip = job_store.get_clip(job, clip_index)
        source_mp4, cues = load_source(job)
        render_job_clip(job_id, clip, source_mp4, cues)
        campaign = _campaign(job)

        def _done(j: Dict[str, Any]) -> None:
            c = job_store.get_clip(j, clip_index)
            job_store.mark_clip_rendered(c)
            c["quality_flags"] = clip_quality.detect_context_issues(c, cues)
            _reevaluate(j, c, campaign)
        job_store.update_job(job_id, _done)
        discard_source(job["youtube_url"], source_mp4)
    except Exception as exc:  # noqa: BLE001
        msg = redact_with_config(exc)

        def _fail(j: Dict[str, Any]) -> None:
            c = job_store.get_clip(j, clip_index)
            c["render_status"] = "failed"
            c["render_error"] = msg
        job_store.update_job(job_id, _fail)


def advance_clip_status(job_id: str, clip_index: int, target: str, note: str = "") -> None:
    """Move a clip forward in the lifecycle (never backwards, never out of rejected/failed)."""
    def _fn(job: Dict[str, Any]) -> None:
        clip = job_store.get_clip(job, clip_index)
        if clip["status"] in (ClipStatus.REJECTED, ClipStatus.FAILED):
            return
        if ClipStatus.rank(target) > ClipStatus.rank(clip["status"]):
            _history(clip, "lifecycle", target, note)
    job_store.update_job(job_id, _fn)


def unschedule_clip(job_id: str, clip_index: int, note: str) -> None:
    """Take a clip whose queued posts are all gone back to approved, so it can be posted again."""
    def _fn(job: Dict[str, Any]) -> None:
        clip = job_store.get_clip(job, clip_index)
        if clip["status"] == ClipStatus.SCHEDULED:
            _history(clip, "lifecycle", ClipStatus.APPROVED, note)
    job_store.update_job(job_id, _fn)


def assert_publishable(clip: Dict[str, Any]) -> None:
    if clip.get("status") not in ClipStatus.PUBLISHABLE:
        raise ConflictError("Only approved clips can be published. Review and approve the clip first.")
    if clip.get("render_status") != "ready":
        raise ConflictError("Clip is not rendered (or is being re-rendered).")
