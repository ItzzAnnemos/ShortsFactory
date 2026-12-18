"""ContentRewards (or other provider) submission tracking with deadline management.

Rules enforced here:
- deadline = confirmed published_at + campaign deadline (minutes). Never the scheduled time.
- Without a confirmed publication time the deadline is unknown ("awaiting_publication_time").
- A submission is never marked submitted just because the post was published.
- Status changes follow TRANSITIONS and every change is recorded in submission_events.
- Works entirely offline: no ContentRewards API is assumed.
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from app import job_store
from app.db import Database, get_db
from app.errors import ConflictError, NotFoundError, ValidationError
from app.job_store import ClipStatus
from app.models.submission import (
    TRANSITIONS,
    MarkReviewed,
    MarkSubmitted,
    SubmissionCreate,
    SubmissionUpdate,
)
from app.repositories.submission_repository import SubmissionRepository
from app.services.campaign_service import CampaignService
from app.timeutil import iso, now_iso, parse_dt, utcnow
from app.validation import validate_post_url, validate_public_url

APPROACHING_MIN_SECONDS = 10 * 60
APPROACHING_FRACTION = 0.25


def deadline_info(sub: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Compute deadline_at, seconds_remaining and deadline_state for a submission."""
    now = now or utcnow()
    minutes = sub.get("deadline_minutes")
    published_at = parse_dt(sub.get("published_at"))
    if not minutes:
        return {"deadline_at": None, "seconds_remaining": None, "deadline_state": "no_deadline"}
    if published_at is None:
        return {"deadline_at": None, "seconds_remaining": None, "deadline_state": "awaiting_publication_time"}
    deadline = published_at + timedelta(minutes=int(minutes))
    submitted_at = parse_dt(sub.get("submitted_at"))
    if submitted_at is not None:
        state = "met" if submitted_at <= deadline else "missed"
        return {"deadline_at": iso(deadline), "seconds_remaining": None, "deadline_state": state}
    remaining = (deadline - now).total_seconds()
    window = int(minutes) * 60
    if remaining < 0:
        state = "overdue"
    elif remaining <= max(APPROACHING_MIN_SECONDS, window * APPROACHING_FRACTION) and remaining <= window:
        state = "approaching"
    else:
        state = "open"
    return {"deadline_at": iso(deadline), "seconds_remaining": int(remaining), "deadline_state": state}


class SubmissionService:
    def __init__(self, db: Optional[Database] = None) -> None:
        self.db = db or get_db()
        self.repo = SubmissionRepository(self.db)
        self.campaigns = CampaignService(self.db)

    # ---- views ----------------------------------------------------------------
    def view(self, sub: Dict[str, Any], now: Optional[datetime] = None, with_events: bool = False) -> Dict[str, Any]:
        out = {**sub, **deadline_info(sub, now)}
        campaign = self.campaigns.find(sub["campaign_id"])
        out["campaign_name"] = campaign["name"] if campaign else None
        try:
            clip = job_store.get_clip(job_store.load_job(sub["job_id"]), sub["clip_index"])
            out["clip_title"] = clip.get("title")
            out["clip_thumbnail_url"] = clip.get("thumbnail_url")
        except Exception:
            out["clip_title"] = None
            out["clip_thumbnail_url"] = None
        if with_events:
            out["events"] = self.repo.events(sub["id"])
        return out

    def get(self, submission_id: str, with_events: bool = True) -> Dict[str, Any]:
        sub = self.repo.get(submission_id)
        if not sub:
            raise NotFoundError("Submission not found")
        return self.view(sub, with_events=with_events)

    def list(self, campaign_id: Optional[str] = None, status: Optional[str] = None,
             job_id: Optional[str] = None, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        return [self.view(s, now) for s in self.repo.list(campaign_id=campaign_id, status=status, job_id=job_id)]

    # ---- create ------------------------------------------------------------------
    def create(self, req: SubmissionCreate, source: str = "manual") -> Dict[str, Any]:
        campaign = self.campaigns.get(req.campaign_id)
        job = job_store.load_job(req.job_id)
        clip = job_store.get_clip(job, req.clip_index)
        if job.get("campaign_id") != campaign["id"]:
            raise ValidationError("This clip's job is not linked to that campaign.")
        if clip.get("status") not in ClipStatus.PUBLISHABLE:
            raise ConflictError("Only approved/published clips can have submissions.")
        allowed = campaign.get("allowed_platforms") or []
        if allowed and req.platform not in allowed:
            raise ValidationError(f"Campaign does not allow {req.platform}.")
        published_url = validate_post_url(req.published_url, req.platform) if req.published_url else None
        published_at = parse_dt(req.published_at, "published_at")
        if published_at and published_at > utcnow() + timedelta(minutes=5):
            raise ValidationError("Publication time cannot be in the future.")

        now = now_iso()
        sub_id = uuid.uuid4().hex[:12]
        warnings: List[str] = []
        try:
            with self.db.transaction() as conn:
                count = self.repo.count_for_campaign(conn, campaign["id"])
                if campaign.get("max_submissions") is not None and count >= campaign["max_submissions"]:
                    warnings.append(f"Campaign limit of {campaign['max_submissions']} submissions already reached.")
                self.repo.insert(conn, {
                    "id": sub_id, "campaign_id": campaign["id"], "job_id": req.job_id, "clip_index": req.clip_index,
                    "publication_id": req.publication_id, "platform": req.platform,
                    "social_account": req.social_account.strip(), "buffer_post_id": req.buffer_post_id,
                    "published_url": published_url, "published_at": iso(published_at),
                    "published_at_source": source if published_at else None,
                    "deadline_minutes": campaign.get("submission_deadline_minutes"),
                    "status": "pending", "notes": req.notes.strip() or None,
                    "created_at": now, "updated_at": now,
                })
                self.repo.add_event(conn, sub_id, now, "created", None, "pending",
                                    f"published_at source: {source}" if published_at else "awaiting publication time")
        except sqlite3.IntegrityError:
            raise ConflictError("A submission for this clip, campaign, platform and account already exists.")
        if published_at:
            self._advance_clip(req.job_id, req.clip_index, ClipStatus.SUBMISSION_REQUIRED)
        out = self.get(sub_id)
        out["warnings"] = warnings
        return out

    # ---- update -----------------------------------------------------------------
    def update(self, submission_id: str, req: SubmissionUpdate, source: str = "manual") -> Dict[str, Any]:
        changes = req.model_dump(exclude_unset=True)
        with self.db.transaction() as conn:
            sub = self._get_for_update(conn, submission_id)
            values: Dict[str, Any] = {}
            details: List[str] = []
            if "published_url" in changes:
                values["published_url"] = validate_post_url(changes["published_url"], sub["platform"]) if changes["published_url"] else None
                details.append("published URL updated")
            if "published_at" in changes:
                published_at = parse_dt(changes["published_at"], "published_at")
                if published_at and published_at > utcnow() + timedelta(minutes=5):
                    raise ValidationError("Publication time cannot be in the future.")
                values["published_at"] = iso(published_at)
                values["published_at_source"] = source if published_at else None
                details.append(f"publication time set ({source}): {iso(published_at)}")
            if "submission_url" in changes:
                values["submission_url"] = validate_public_url(changes["submission_url"], "Submission URL") if changes["submission_url"] else None
            if "notes" in changes:
                values["notes"] = (changes["notes"] or "").strip() or None
            if "social_account" in changes and changes["social_account"] is not None:
                values["social_account"] = changes["social_account"].strip()
            values["updated_at"] = now_iso()
            try:
                self.repo.update(conn, submission_id, values)
            except sqlite3.IntegrityError:
                raise ConflictError("Another submission already uses that platform/account for this clip.")
            if details:
                self.repo.add_event(conn, submission_id, values["updated_at"], "updated", sub["status"], sub["status"], "; ".join(details))
        if values.get("published_at"):
            self._advance_clip(sub["job_id"], sub["clip_index"], ClipStatus.SUBMISSION_REQUIRED)
        return self.get(submission_id)

    def confirm_publication(self, submission_id: str, published_url: str, published_at: str, source: str = "manual") -> Dict[str, Any]:
        if not published_url or not published_at:
            raise ValidationError("Both the public post URL and the actual publication time are required.")
        return self.update(submission_id, SubmissionUpdate(published_url=published_url, published_at=published_at), source=source)

    # ---- transitions ---------------------------------------------------------------
    def _transition(self, submission_id: str, to_status: str, extra: Dict[str, Any], detail: str,
                    check=None) -> Dict[str, Any]:
        with self.db.transaction() as conn:
            sub = self._get_for_update(conn, submission_id)
            if to_status not in TRANSITIONS.get(sub["status"], set()):
                raise ConflictError(f"Cannot change submission from '{sub['status']}' to '{to_status}'.")
            if check:
                check(sub)
            now = now_iso()
            self.repo.update(conn, submission_id, {**extra, "status": to_status, "updated_at": now})
            self.repo.add_event(conn, submission_id, now, to_status, sub["status"], to_status, detail)
        return sub

    def mark_submitted(self, submission_id: str, req: MarkSubmitted) -> Dict[str, Any]:
        submitted_at = parse_dt(req.submitted_at, "submitted_at") or utcnow()
        if submitted_at > utcnow() + timedelta(minutes=5):
            raise ValidationError("Submission time cannot be in the future.")
        submission_url = validate_public_url(req.submission_url, "Submission URL") if req.submission_url else None

        def check(sub: Dict[str, Any]) -> None:
            if not sub.get("published_url"):
                raise ValidationError("Add the public post URL before marking the submission as submitted.")
            if not sub.get("published_at"):
                raise ValidationError("Confirm the actual publication time before marking the submission as submitted.")
            if submitted_at < parse_dt(sub["published_at"]):
                raise ValidationError("Submission time cannot be before the publication time.")

        extra: Dict[str, Any] = {"submitted_at": iso(submitted_at), "rejection_reason": None}
        if submission_url:
            extra["submission_url"] = submission_url
        sub = self._transition(submission_id, "submitted", extra, req.note, check)
        self._advance_clip(sub["job_id"], sub["clip_index"], ClipStatus.SUBMITTED)
        return self.get(submission_id)

    def mark_approved(self, submission_id: str, req: MarkReviewed) -> Dict[str, Any]:
        sub = self._transition(submission_id, "approved", {}, req.reason)
        self._advance_clip(sub["job_id"], sub["clip_index"], ClipStatus.VERIFIED)
        return self.get(submission_id)

    def mark_rejected(self, submission_id: str, req: MarkReviewed) -> Dict[str, Any]:
        if not req.reason.strip():
            raise ValidationError("A rejection reason is required.")
        self._transition(submission_id, "rejected", {"rejection_reason": req.reason.strip()}, req.reason.strip())
        try:
            from app.services.notification_service import NotificationService

            NotificationService(self.db).emit(
                kind="submission_rejected", severity="warning", title="Submission rejected",
                body=req.reason.strip(), link_type="submission", link_id=submission_id,
                dedupe_key=f"submission_rejected:{submission_id}:{now_iso()}",
            )
        except Exception:
            pass
        return self.get(submission_id)

    # ---- helpers -------------------------------------------------------------------
    def _get_for_update(self, conn: sqlite3.Connection, submission_id: str) -> Dict[str, Any]:
        sub = self.repo.get_in(conn, submission_id)
        if not sub:
            raise NotFoundError("Submission not found")
        return sub

    @staticmethod
    def _advance_clip(job_id: str, clip_index: int, target: str) -> None:
        from app.services.clip_review_service import advance_clip_status

        try:
            advance_clip_status(job_id, clip_index, target)
        except Exception:
            pass  # job file missing/corrupt must not block submission tracking
