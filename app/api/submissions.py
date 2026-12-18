from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter

from app.models.submission import MarkReviewed, MarkSubmitted, SubmissionCreate, SubmissionUpdate
from app.services.submission_service import SubmissionService

router = APIRouter(prefix="/api/submissions", tags=["submissions"])


@router.get("")
def list_submissions(campaign_id: str = "", status: str = "", job_id: str = "") -> Dict[str, Any]:
    return {"submissions": SubmissionService().list(campaign_id=campaign_id or None, status=status or None,
                                                    job_id=job_id or None)}


@router.post("")
def create_submission(req: SubmissionCreate) -> Dict[str, Any]:
    return SubmissionService().create(req)


@router.get("/{submission_id}")
def get_submission(submission_id: str) -> Dict[str, Any]:
    from app.repositories.analytics_repository import AnalyticsRepository
    from app.db import get_db

    out = SubmissionService().get(submission_id)
    out["snapshots"] = AnalyticsRepository(get_db()).snapshots(submission_id)
    return out


@router.put("/{submission_id}")
def update_submission(submission_id: str, req: SubmissionUpdate) -> Dict[str, Any]:
    return SubmissionService().update(submission_id, req)


@router.post("/{submission_id}/mark-submitted")
def mark_submitted(submission_id: str, req: MarkSubmitted) -> Dict[str, Any]:
    return SubmissionService().mark_submitted(submission_id, req)


@router.post("/{submission_id}/mark-approved")
def mark_approved(submission_id: str, req: MarkReviewed) -> Dict[str, Any]:
    return SubmissionService().mark_approved(submission_id, req)


@router.post("/{submission_id}/mark-rejected")
def mark_rejected(submission_id: str, req: MarkReviewed) -> Dict[str, Any]:
    return SubmissionService().mark_rejected(submission_id, req)
