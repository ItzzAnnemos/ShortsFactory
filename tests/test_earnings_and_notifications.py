from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pydantic
import pytest

from app.errors import ConflictError, ValidationError
from app.models.campaign import CampaignUpdate
from app.models.submission import MarkReviewed, MarkSubmitted, SubmissionCreate
from app.services import clip_review_service as review
from app.services.campaign_service import CampaignService
from app.services.earnings_service import EarningsService, MetricsRecord, actual_cpm, gross_earnings, net_earnings
from app.services.notification_service import NotificationService
from app.services.submission_service import SubmissionService
from tests.helpers import make_campaign, make_job


def test_cpm_math():
    assert gross_earnings(250_000, 1.5) == 375.0
    assert net_earnings(375.0, 10) == 337.5
    assert net_earnings(100.0, None) == 100.0
    assert gross_earnings(None, 2.0) is None and gross_earnings(1000, None) is None
    assert actual_cpm(300.0, 200_000) == 1.5
    with pytest.raises(ValidationError):
        gross_earnings(-1, 2.0)
    with pytest.raises(ValidationError):
        net_earnings(10.0, 120)


@pytest.mark.parametrize("bad", [dict(views_total=-1), dict(views_total=10, views_eligible=20),
                                 dict(views_eligible=10, views_approved=20), dict(confirmed_earnings=-5)])
def test_invalid_metrics_rejected(bad):
    with pytest.raises(pydantic.ValidationError):
        MetricsRecord(submission_id="x", **bad)


def _submitted(campaign_id, platform="tiktok", account="@me"):
    svc = SubmissionService()
    sub = svc.create(SubmissionCreate(campaign_id=campaign_id, job_id="job000000001", clip_index=0, platform=platform,
                                      social_account=account, published_url="https://www.tiktok.com/@me/video/1" if platform == "tiktok" else "https://youtube.com/shorts/j1pKDa1sHqI",
                                      published_at=(datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()))
    return svc.mark_submitted(sub["id"], MarkSubmitted())


@pytest.fixture
def campaign():
    c = make_campaign(cpm=2.0, fee_percentage=10, max_budget=1000)
    make_job(campaign=c)
    review.approve_clip("job000000001", 0, review.ReviewDecision())
    return c


def test_earnings_use_eligible_and_approved_views_not_total(campaign):
    es, ss = EarningsService(), SubmissionService()
    a = _submitted(campaign["id"], "tiktok")
    b = _submitted(campaign["id"], "youtube")
    ss.mark_approved(a["id"], MarkReviewed())
    ss.mark_rejected(b["id"], MarkReviewed(reason="late"))
    es.record_metrics(MetricsRecord(submission_id=a["id"], views_total=500_000, views_eligible=300_000, views_approved=200_000))
    es.record_metrics(MetricsRecord(submission_id=b["id"], views_total=100_000))
    with pytest.raises(ConflictError):  # rejected posts have no eligible views
        es.record_metrics(MetricsRecord(submission_id=b["id"], views_eligible=50_000))

    s = es.campaign_summary(campaign["id"])
    assert s["views_total"] == 600_000 and s["views_eligible"] == 300_000 and s["views_approved"] == 200_000
    assert s["estimated_gross"] == 600.0 and s["estimated_net"] == 540.0      # 300k eligible × $2 CPM
    assert s["approved_gross"] == 400.0 and s["approved_net"] == 360.0        # 200k approved
    assert s["confirmed_earnings"] is None and s["actual_cpm"] is None        # never inferred
    assert s["submissions_approved"] == 1 and s["submissions_rejected"] == 1 and s["clips_approved"] == 1

    es.record_metrics(MetricsRecord(submission_id=a["id"], confirmed_earnings=350.0))
    s = es.campaign_summary(campaign["id"])
    assert s["confirmed_earnings"] == 350.0 and s["actual_cpm"] == 1.75
    totals = es.overview()["totals"]
    assert totals["confirmed_earnings"] == 350.0 and totals["views_approved"] == 200_000


def test_metrics_rules(campaign):
    es = EarningsService()
    sub = SubmissionService().create(SubmissionCreate(campaign_id=campaign["id"], job_id="job000000001", clip_index=0, platform="tiktok"))
    with pytest.raises(ConflictError):
        es.record_metrics(MetricsRecord(submission_id=sub["id"], confirmed_earnings=10))  # not submitted yet
    with pytest.raises(ConflictError):
        es.record_metrics(MetricsRecord(submission_id=sub["id"], views_total=10, views_eligible=5, views_approved=5))
    es.record_metrics(MetricsRecord(submission_id=sub["id"], views_total=100, views_eligible=50))
    with pytest.raises(ValidationError):  # merged with stored values: total < eligible
        es.record_metrics(MetricsRecord(submission_id=sub["id"], views_total=10))


def test_notifications_deadlines_dedupe_and_budget(campaign):
    ss, ns = SubmissionService(), NotificationService()
    sub = ss.create(SubmissionCreate(campaign_id=campaign["id"], job_id="job000000001", clip_index=0, platform="tiktok",
                                     published_url="https://www.tiktok.com/@me/video/1",
                                     published_at=(datetime.now(timezone.utc) - timedelta(minutes=25)).isoformat()))
    kinds = [n["kind"] for n in ns.feed()["notifications"]]
    assert kinds.count("deadline_approaching") == 1
    ns.feed()  # refreshing again does not duplicate
    assert [n["kind"] for n in ns.feed()["notifications"]].count("deadline_approaching") == 1
    later = datetime.now(timezone.utc) + timedelta(minutes=10)
    assert "deadline_overdue" in [n["kind"] for n in ns.feed(now=later)["notifications"]]
    tasks = ns.tasks(now=later)
    assert tasks[0]["type"] == "submission" and tasks[0]["deadline_state"] == "overdue"

    CampaignService().update(campaign["id"], CampaignUpdate(budget_remaining=150))
    assert "budget_low" in [n["kind"] for n in ns.feed()["notifications"]]
    assert ns.mark_read() > 0 and ns.feed()["unread"] == 0
    ss.mark_rejected(ss.mark_submitted(sub["id"], MarkSubmitted())["id"], MarkReviewed(reason="bad audio"))
    assert ns.feed()["notifications"][0]["kind"] == "submission_rejected"


def test_budget_remaining_cannot_exceed_budget(campaign):
    with pytest.raises(ValidationError):
        CampaignService().update(campaign["id"], CampaignUpdate(budget_remaining=5000))
