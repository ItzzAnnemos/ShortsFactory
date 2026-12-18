from __future__ import annotations

import pytest

from app import job_store
from app.errors import ConfirmationRequiredError, ConflictError, ValidationError
from app.services import clip_review_service as review
from app.services.caption_service import build_platform_captions, compose_post_text
from app.services.compliance import evaluate_compliance
from tests.helpers import make_campaign, make_clip, make_job


def test_platform_captions_include_campaign_requirements():
    campaign = make_campaign(required_caption_text="Sponsored by BrandX", allowed_platforms=["tiktok", "youtube"])
    caps = build_platform_captions(make_clip(0), campaign)
    assert set(caps) == {"tiktok", "youtube"}
    assert caps["tiktok"]["hashtags"][0] == "#ad" and "#money" in caps["tiktok"]["hashtags"]
    assert "Sponsored by BrandX" in caps["tiktok"]["caption"]
    assert caps["youtube"]["title"] == "Clip 1" and "shorts" in caps["youtube"]["tags"]
    assert "#ad" in compose_post_text("youtube", caps["youtube"])


def test_compliance_never_reports_compliant_and_flags_problems():
    campaign = make_campaign(max_duration=20)
    clip = make_clip(0)  # 30s long
    clip["platform_captions"] = {"tiktok": {"caption": "hi", "hashtags": []}}
    res = evaluate_compliance(clip, campaign, {"approved": False, "message": "Source is NOT listed"})
    codes = {w["code"] for w in res["compliance_warnings"]}
    assert {"source_not_authorized", "too_long", "hashtags_missing", "caption_missing"} <= codes
    assert res["compliance_status"] == "issues_found"
    clean = make_clip(0)
    clean["platform_captions"] = build_platform_captions(clean, make_campaign())
    ok = evaluate_compliance(clean, make_campaign(), {"approved": True})
    assert ok["compliance_status"] == "needs_manual_review"  # never auto-"compliant"


def test_review_flow_edit_approve_reject():
    make_job()
    clip = review.update_clip("job000000001", 0, review.ClipUpdate(title=" New title ", notes="check audio"))
    assert clip["status"] == "in_review" and clip["title"] == "New title" and clip["notes"] == "check audio"
    clip = review.approve_clip("job000000001", 0, review.ReviewDecision(note="looks good"))
    assert clip["status"] == "approved" and clip["review_history"][-1]["note"] == "looks good"
    with pytest.raises(ConflictError):
        review.approve_clip("job000000001", 0, review.ReviewDecision())
    clip = review.reject_clip("job000000001", 0, review.ReviewDecision(note="off-brand"))
    assert clip["status"] == "rejected"
    with pytest.raises(ValidationError):
        review.update_clip("job000000001", 1, review.ClipUpdate(title="  "))


def test_approval_requires_acknowledging_serious_warnings():
    campaign = make_campaign()
    make_job(campaign=campaign, source_approved=False)
    with pytest.raises(ConfirmationRequiredError) as exc:
        review.approve_clip("job000000001", 0, review.ReviewDecision())
    assert exc.value.code == "compliance_warnings"
    clip = review.approve_clip("job000000001", 0, review.ReviewDecision(acknowledge_warnings=True))
    assert clip["status"] == "approved" and "source_not_authorized" in clip["approved_with_warnings"]


def test_unrendered_clip_cannot_be_approved():
    make_job(clips=[make_clip(0, render_status="failed")])
    with pytest.raises(ConflictError):
        review.approve_clip("job000000001", 0, review.ReviewDecision())


def test_rerender_validates_timestamps_and_resets_approval():
    make_job()
    review.approve_clip("job000000001", 0, review.ReviewDecision())
    for start, end in ((-1, 20), (30, 20), (590, 610), (10, 12), (0, 300)):
        with pytest.raises(ValidationError):
            review.request_rerender("job000000001", 0, review.RerenderRequest(start_seconds=start, end_seconds=end))
    clip = review.request_rerender("job000000001", 0, review.RerenderRequest(start_seconds=12, end_seconds=42, framing="blur"))
    assert clip["status"] == "in_review" and clip["render_status"] == "rendering" and clip["framing"] == "blur"
    assert clip["duration"] == 30.0
    with pytest.raises(ConflictError):  # double click while rendering
        review.request_rerender("job000000001", 0, review.RerenderRequest())


def test_rerender_failure_is_recorded(monkeypatch):
    make_job()
    review.request_rerender("job000000001", 0, review.RerenderRequest())
    import app.services.pipeline as pipeline

    def boom(job):
        raise RuntimeError("download failed with key=SECRETSECRET")

    monkeypatch.setattr(pipeline, "load_source", boom)
    review.perform_rerender("job000000001", 0)
    clip = job_store.load_job("job000000001")["clips"][0]
    assert clip["render_status"] == "failed" and "SECRETSECRET" not in clip["render_error"]


def test_lifecycle_only_moves_forward_and_publish_gate():
    make_job()
    with pytest.raises(ConflictError):
        review.assert_publishable(job_store.load_job("job000000001")["clips"][0])
    review.approve_clip("job000000001", 0, review.ReviewDecision())
    review.assert_publishable(job_store.load_job("job000000001")["clips"][0])
    review.advance_clip_status("job000000001", 0, "published")
    review.advance_clip_status("job000000001", 0, "scheduled")  # backwards: ignored
    assert job_store.load_job("job000000001")["clips"][0]["status"] == "published"
    with pytest.raises(ConflictError):
        review.reject_clip("job000000001", 0, review.ReviewDecision())
    with pytest.raises(ConflictError):
        review.request_rerender("job000000001", 0, review.RerenderRequest())
