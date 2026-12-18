from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app import job_store
from app.errors import ConflictError, ValidationError
from app.models.campaign import CampaignUpdate
from app.models.submission import MarkReviewed, MarkSubmitted, SubmissionCreate, SubmissionUpdate
from app.services import clip_review_service as review
from app.services.campaign_service import CampaignService
from app.services.submission_service import SubmissionService, deadline_info
from tests.helpers import make_campaign, make_job

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def _approved_job(campaign):
    make_job(campaign=campaign)
    review.approve_clip("job000000001", 0, review.ReviewDecision())


def _create(svc, campaign, **kw):
    base = dict(campaign_id=campaign["id"], job_id="job000000001", clip_index=0, platform="tiktok", social_account="@me")
    base.update(kw)
    return svc.create(SubmissionCreate(**base))


@pytest.mark.parametrize("minutes,expected", [(30, "2026-12-01T12:30:00+00:00"), (60 * 24, "2026-12-02T12:00:00+00:00"), (1, "2026-12-01T12:01:00+00:00")])
def test_deadline_from_actual_publication_time(minutes, expected):
    sub = {"deadline_minutes": minutes, "published_at": T0.isoformat(), "submitted_at": None}
    assert deadline_info(sub, now=T0)["deadline_at"] == expected


def test_deadline_states():
    sub = {"deadline_minutes": 30, "published_at": T0.isoformat(), "submitted_at": None}
    assert deadline_info(sub, now=T0 + timedelta(minutes=5))["deadline_state"] == "open"
    assert deadline_info(sub, now=T0 + timedelta(minutes=22))["deadline_state"] == "approaching"
    late = deadline_info(sub, now=T0 + timedelta(minutes=31))
    assert late["deadline_state"] == "overdue" and late["seconds_remaining"] < 0
    assert deadline_info({**sub, "submitted_at": (T0 + timedelta(minutes=10)).isoformat()})["deadline_state"] == "met"
    assert deadline_info({**sub, "submitted_at": (T0 + timedelta(minutes=40)).isoformat()})["deadline_state"] == "missed"
    assert deadline_info({**sub, "published_at": None})["deadline_state"] == "awaiting_publication_time"
    assert deadline_info({**sub, "deadline_minutes": None})["deadline_state"] == "no_deadline"


def test_scheduled_time_is_never_used_for_deadline():
    campaign = make_campaign()
    _approved_job(campaign)
    svc = SubmissionService()
    sub = _create(svc, campaign)  # e.g. created from a queued/scheduled post: no publication time yet
    assert sub["deadline_state"] == "awaiting_publication_time" and sub["deadline_at"] is None
    assert sub["status"] == "pending"


def test_full_submission_workflow_and_history():
    campaign = make_campaign()
    _approved_job(campaign)
    svc = SubmissionService()
    sub = _create(svc, campaign)
    with pytest.raises(ValidationError):  # cannot submit without URL + publication time
        svc.mark_submitted(sub["id"], MarkSubmitted())
    published = (datetime.now(timezone.utc) - timedelta(minutes=5)).replace(microsecond=0)
    sub = svc.confirm_publication(sub["id"], "https://www.tiktok.com/@me/video/1", published.isoformat())
    assert sub["published_at_source"] == "manual" and sub["deadline_state"] in ("open", "approaching")
    assert sub["status"] == "pending"  # publishing alone never completes the submission
    assert job_store.load_job("job000000001")["clips"][0]["status"] == "submission_required"

    sub = svc.mark_submitted(sub["id"], MarkSubmitted(submission_url="https://contentrewards.com/s/123"))
    assert sub["status"] == "submitted" and sub["submitted_at"] and sub["deadline_state"] == "met"
    sub = svc.mark_rejected(sub["id"], MarkReviewed(reason="Watermark visible"))
    assert sub["status"] == "rejected" and sub["rejection_reason"] == "Watermark visible"
    sub = svc.mark_submitted(sub["id"], MarkSubmitted(note="re-uploaded"))
    sub = svc.mark_approved(sub["id"], MarkReviewed())
    assert sub["status"] == "approved"
    assert job_store.load_job("job000000001")["clips"][0]["status"] == "verified"
    events = [e["event"] for e in svc.get(sub["id"])["events"]]
    assert events == ["created", "updated", "submitted", "rejected", "submitted", "approved"]


def test_invalid_transitions_rejected():
    campaign = make_campaign()
    _approved_job(campaign)
    svc = SubmissionService()
    sub = _create(svc, campaign)
    with pytest.raises(ConflictError):
        svc.mark_approved(sub["id"], MarkReviewed())
    with pytest.raises(ConflictError):
        svc.mark_rejected(sub["id"], MarkReviewed(reason="x"))
    with pytest.raises(ValidationError):  # rejection needs a reason
        svc.mark_rejected(sub["id"], MarkReviewed(reason=" "))


def test_validation_of_urls_times_and_links():
    campaign = make_campaign(allowed_platforms=["tiktok", "youtube"])
    _approved_job(campaign)
    svc = SubmissionService()
    with pytest.raises(ValidationError):
        _create(svc, campaign, platform="instagram")  # not allowed by campaign
    with pytest.raises(ValidationError):
        _create(svc, campaign, published_url="https://instagram.com/reel/x")  # wrong platform host
    with pytest.raises(ValidationError):
        _create(svc, campaign, published_at=(datetime.now(timezone.utc) + timedelta(hours=2)).isoformat())
    with pytest.raises(ValidationError):
        _create(svc, campaign, published_at="2026-12-01T12:00:00")  # no timezone: ambiguous
    other = make_campaign(name="Other")
    with pytest.raises(ValidationError):
        _create(svc, other)  # job belongs to a different campaign
    _create(svc, campaign)
    with pytest.raises(ConflictError):
        _create(svc, campaign)  # duplicate clip+campaign+platform+account


def test_unapproved_clip_cannot_get_submission():
    campaign = make_campaign()
    make_job(campaign=campaign)
    with pytest.raises(ConflictError):
        _create(SubmissionService(), campaign)


def test_max_submissions_warning_and_deadline_snapshot():
    campaign = make_campaign(max_submissions=1)
    _approved_job(campaign)
    svc = SubmissionService()
    first = _create(svc, campaign)
    assert first["warnings"] == []
    second = _create(svc, campaign, platform="youtube")
    assert "limit" in second["warnings"][0]
    CampaignService().update(campaign["id"], CampaignUpdate(submission_deadline_minutes=5))
    assert svc.get(first["id"])["deadline_minutes"] == 30  # history keeps the rule it was created under


def test_history_survives_campaign_archive():
    campaign = make_campaign()
    _approved_job(campaign)
    svc = SubmissionService()
    sub = _create(svc, campaign)
    CampaignService().archive(campaign["id"])
    assert svc.get(sub["id"])["campaign_name"] == "Podcast campaign"
    assert len(svc.list(campaign_id=campaign["id"])) == 1


def test_update_clearing_publication_time_resets_deadline():
    campaign = make_campaign()
    _approved_job(campaign)
    svc = SubmissionService()
    sub = _create(svc, campaign, published_at=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())
    assert sub["deadline_at"]
    sub = svc.update(sub["id"], SubmissionUpdate(published_at=None))
    assert sub["deadline_state"] == "awaiting_publication_time"
