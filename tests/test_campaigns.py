from __future__ import annotations

import os

import pydantic
import pytest

from app import job_store
from app.errors import NotFoundError, ValidationError
from app.models.campaign import CampaignCreate, CampaignUpdate
from app.services import clip_review_service as review
from app.services.campaign_service import CampaignService, check_source, effective_job_options
from tests import test_api
from tests.helpers import make_campaign, make_job

client = test_api.client


def make(svc, **kw):
    base = dict(name="Podcast clips", allowed_platforms=["tiktok", "youtube"], min_duration=15, max_duration=60,
                required_hashtags=["ad", "#BrandX"], submission_deadline_minutes=30, cpm=1.5,
                sources=[{"url": "https://youtu.be/j1pKDa1sHqI", "permission": "authorized"},
                         {"url": "https://www.youtube.com/watch?v=PHSsdHu2Er0", "permission": "unverified"}])
    base.update(kw)
    return svc.create(CampaignCreate(**base))


def test_create_and_edit_campaign():
    svc = CampaignService()
    c = make(svc)
    assert c["provider"] == "contentrewards" and c["status"] == "draft"
    assert c["required_hashtags"] == ["#ad", "#BrandX"]
    assert c["sources"][0]["permission"] == "authorized"

    c2 = svc.update(c["id"], CampaignUpdate(status="active", cpm=2.0, notes="  hi  "))
    assert c2["status"] == "active" and c2["cpm"] == 2.0 and c2["notes"] == "hi"
    assert c2["max_duration"] == 60  # untouched fields persist
    c3 = svc.update(c["id"], CampaignUpdate(cpm=None))  # optional settings can be cleared
    assert c3["cpm"] is None


def test_multiple_campaigns_coexist_and_persist(tmp_path):
    from app.db import Database

    db = Database(tmp_path / "persist.db")
    a = make(CampaignService(db), name="A")
    make(CampaignService(db), name="B")
    reopened = CampaignService(Database(tmp_path / "persist.db"))  # simulates restart
    assert {c["name"] for c in reopened.list()} == {"A", "B"}
    assert reopened.get(a["id"])["cpm"] == 1.5


@pytest.mark.parametrize("bad", [
    dict(name=""), dict(min_duration=2), dict(cpm=-1), dict(fee_percentage=150), dict(allowed_platforms=["myspace"]),
    dict(required_hashtags=["bad tag!"]), dict(status="deleted"), dict(campaign_url="http://localhost/x"),
    dict(sources=[{"url": "file:///x", "permission": "authorized"}]),
    dict(sources=[{"url": "https://youtu.be/j1pKDa1sHqI", "permission": "maybe"}]),
])
def test_invalid_campaign_settings_rejected(bad):
    with pytest.raises(pydantic.ValidationError):
        CampaignCreate(**{"name": "x", **bad})


def test_min_greater_than_max_rejected():
    svc = CampaignService()
    with pytest.raises(ValidationError):
        make(svc, min_duration=70, max_duration=30)
    c = make(svc)
    with pytest.raises(ValidationError):
        svc.update(c["id"], CampaignUpdate(min_duration=90))


def test_archive_keeps_campaign_accessible():
    svc = CampaignService()
    c = make(svc)
    archived = svc.archive(c["id"])
    assert archived["status"] == "archived" and archived["archived_at"]
    assert c["id"] not in [x["id"] for x in svc.list()]
    assert c["id"] in [x["id"] for x in svc.list(include_archived=True)]
    assert svc.get(c["id"])["name"] == "Podcast clips"  # still reachable from historical jobs
    with pytest.raises(NotFoundError):
        svc.get("missing")


def test_source_authorization_check():
    svc = CampaignService()
    c = make(svc)
    assert check_source(c, "https://www.youtube.com/watch?v=j1pKDa1sHqI&t=10")["approved"] is True
    unverified = check_source(c, "https://youtu.be/PHSsdHu2Er0")
    assert unverified["status"] == "unverified" and unverified["approved"] is False
    assert check_source(c, "https://youtu.be/aaaaaaaaaaa")["status"] == "not_listed"
    assert check_source(None, "https://youtu.be/aaaaaaaaaaa")["approved"] is False


def test_effective_job_options_apply_mandatory_duration():
    c = {"min_duration": 30, "max_duration": 45, "niche": "finance"}
    opts = effective_job_options(c, {"min_duration": 20, "max_duration": 60, "topic_focus": "", "framing": "blur"})
    assert (opts["min_duration"], opts["max_duration"]) == (30, 45)
    assert opts["topic_focus"] == "finance" and opts["framing"] == "blur"
    # User focus overrides the campaign niche.
    assert effective_job_options(c, {"min_duration": 20, "max_duration": 60, "topic_focus": "jokes"})["topic_focus"] == "jokes"
    # Non-intersecting user range falls back to the campaign range.
    opts = effective_job_options(c, {"min_duration": 50, "max_duration": 90})
    assert (opts["min_duration"], opts["max_duration"]) == (30, 45)


def test_campaign_can_allow_any_video_except_restricted_ones():
    c = make_campaign(any_source=True, sources=[{"url": "https://youtu.be/PHSsdHu2Er0", "permission": "restricted"}])
    assert check_source(c, "https://youtu.be/nxjdCLIBtZM")["approved"] is True
    assert check_source(c, "file:0123456789ab")["approved"] is True
    assert check_source(c, "https://youtu.be/PHSsdHu2Er0")["approved"] is False
    assert check_source(make_campaign(sources=[]), "https://youtu.be/nxjdCLIBtZM")["approved"] is False


def warning_codes():
    return [w["code"] for w in job_store.load_job("job000000001")["clips"][0]["compliance_warnings"]]


def test_changing_the_campaign_updates_clips_that_exist_already():
    c = make_campaign(sources=[], min_duration=None)
    make_job(campaign=c)
    review.campaign_changed(c["id"])
    job_store.update_job("job000000001", lambda j: j["source_check"].update(acknowledged=True))
    assert "source_not_authorized" in warning_codes()
    os.utime(job_store.job_path("job000000001"), (1_700_000_000, 1_700_000_000))
    CampaignService().update(c["id"], CampaignUpdate(any_source=True, min_duration=45))
    review.campaign_changed(c["id"])
    assert "source_not_authorized" not in warning_codes() and "too_short" in warning_codes()
    assert job_store.job_path("job000000001").stat().st_mtime == 1_700_000_000  # the list of videos is sorted by this
    check = job_store.load_job("job000000001")["source_check"]
    assert check["approved"] is True and check["acknowledged"] is True


def test_campaign_change_leaves_other_jobs_alone():
    c, other = make_campaign(sources=[]), make_campaign(name="Other")
    make_job(campaign=c)
    path = job_store.job_path("job000000001")
    before = path.read_bytes()
    review.campaign_changed(other["id"])
    assert path.read_bytes() == before


def test_saving_a_campaign_over_the_api_updates_its_clips(client):
    c = make_campaign(sources=[])
    make_job(campaign=c)
    review.campaign_changed(c["id"])
    assert client.put(f"/api/campaigns/{c['id']}", json={"any_source": True}).json()["any_source"] is True
    assert "source_not_authorized" not in warning_codes()
