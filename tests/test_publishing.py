from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app import buffer_client, config, job_store
from app.errors import ConflictError, ValidationError
from app.models.publishing import ConfirmPublished, PublishClipRequest, PublishTarget
from app.services import clip_review_service as review
from app.services.publishing_service import PublishingService, describe_channel
from tests.helpers import make_campaign, make_job

CHANNELS = [
    {"id": "tt", "name": "me_tt", "displayName": "@me", "service": "tiktok", "isQueuePaused": False, "organizationId": "org-1"},
    {"id": "ig", "name": "me_ig", "displayName": "me.ig", "service": "instagram", "isQueuePaused": False, "organizationId": "org-1"},
    {"id": "yt", "name": "me_yt", "displayName": "My Channel", "service": "youtube", "isQueuePaused": False, "organizationId": "org-1"},
    {"id": "li", "name": "me_li", "displayName": "LinkedIn", "service": "linkedin", "isQueuePaused": True, "organizationId": "org-1"},
]


class FakeBuffer:
    def __init__(self, fail_channels=(), upload_fails=False):
        self.posts = []
        self.uploads = 0
        self.fail_channels = set(fail_channels)
        self.upload_fails = upload_fails
        self.remote = {}
        self.assets = {}

    async def fetch_channels(self, api_key):
        await asyncio.sleep(0)  # yield so concurrent requests really interleave
        return [dict(c) for c in CHANNELS]

    async def upload_video_to_buffer(self, api_key, organization_id, video_path):
        self.uploads += 1
        await asyncio.sleep(0.01)  # a slow upload: a second click arrives meanwhile
        if self.upload_fails:
            raise RuntimeError("upload service down")
        asset_id = f"asset-{self.uploads}"
        self.assets[asset_id] = "ready"
        return asset_id

    async def fetch_asset_status(self, api_key, organization_id, asset_id):
        return self.assets.get(asset_id)

    async def create_buffer_post(self, api_key, channel_id, text, asset_id, mode="addToQueue", due_at=None, metadata=None):
        if channel_id in self.fail_channels:
            raise RuntimeError(f"Buffer API HTTP 400 Bearer {api_key}")
        self.posts.append({"channel_id": channel_id, "text": text, "asset_id": asset_id, "metadata": metadata, "mode": mode, "due_at": due_at})
        pid = f"post-{len(self.posts)}"
        self.remote[pid] = {"id": pid, "status": "scheduled", "dueAt": due_at}
        return {"id": pid, "dueAt": due_at, "status": "scheduled"}

    async def fetch_post(self, api_key, post_id):
        if post_id not in self.remote:
            raise buffer_client.PostNotFoundError("Post not found")
        return self.remote[post_id]


@pytest.fixture
def fake_buffer(monkeypatch):
    fb = FakeBuffer()
    for name in ("fetch_channels", "upload_video_to_buffer", "fetch_asset_status", "create_buffer_post", "fetch_post"):
        monkeypatch.setattr(buffer_client, name, getattr(fb, name))
    config.save_config({"buffer_api_key": "buffer-secret-key-123"})
    return fb


def _setup(campaign=None, approve=True):
    make_job(campaign=campaign)
    d = config.CLIPS_DIR / "job000000001"
    d.mkdir(parents=True)
    (d / "clip_1.mp4").write_bytes(b"fake")
    if approve:
        review.approve_clip("job000000001", 0, review.ReviewDecision())


def publish(**kw):
    req = PublishClipRequest(**kw)
    return asyncio.run(PublishingService().publish("job000000001", 0, req))


def test_describe_channel_maps_platform_and_flags_limits():
    yt = describe_channel(CHANNELS[2])
    assert yt["platform"] == "youtube" and "title" in yt["capabilities"]
    li = describe_channel(CHANNELS[3])
    assert li["supported"] is False and len(li["warnings"]) == 2


def test_unapproved_clip_cannot_be_published(fake_buffer):
    _setup(approve=False)
    with pytest.raises(ConflictError):
        publish(targets=[{"channel_id": "tt"}])
    assert fake_buffer.posts == []


def test_publish_to_one_channel_is_queued_not_published(fake_buffer):
    _setup()
    out = publish(targets=[{"channel_id": "tt"}])
    r = out["results"][0]
    assert r["ok"] and r["publication"]["status"] == "queued" and r["publication"]["buffer_post_id"] == "post-1"
    assert r["publication"]["published_at"] is None
    clip = job_store.load_job("job000000001")["clips"][0]
    assert clip["status"] == "scheduled" and clip["buffer_assets"] == {"org-1": "asset-1"}


def test_publish_multiple_platforms_with_platform_specific_payloads(fake_buffer):
    _setup(campaign=make_campaign())
    due = (datetime.now(timezone.utc) + timedelta(hours=3)).replace(microsecond=0).isoformat()
    out = publish(targets=[{"channel_id": "tt"}, {"channel_id": "ig"}, {"channel_id": "yt", "title": "My Short"}],
                  mode="customScheduled", due_at=due)
    assert all(r["ok"] for r in out["results"])
    assert all(r["publication"]["status"] == "scheduled" for r in out["results"])
    posts = {p["channel_id"]: p for p in fake_buffer.posts}
    assert posts["tt"]["metadata"] is None
    assert posts["ig"]["metadata"] == {"instagram": {"type": "reel", "shouldShareToFeed": True}}
    assert posts["yt"]["metadata"]["youtube"]["title"] == "My Short"
    assert "#ad" in posts["tt"]["text"] and "#ad" in posts["yt"]["text"]
    assert fake_buffer.uploads == 1  # uploaded once, reused for all channels


def test_partial_failure_is_tracked_independently_and_errors_redacted(fake_buffer):
    fake_buffer.fail_channels = {"ig"}
    _setup()
    out = publish(targets=[{"channel_id": "tt"}, {"channel_id": "ig"}, {"channel_id": "li"}, {"channel_id": "nope"}])
    by = {r["channel_id"]: r for r in out["results"]}
    assert by["tt"]["ok"] and not by["ig"]["ok"] and not by["li"]["ok"] and not by["nope"]["ok"]
    assert by["ig"]["publication"]["status"] == "failed"
    assert "buffer-secret-key-123" not in by["ig"]["error"]
    # The failed channel can be retried; the successful one is not re-sent.
    fake_buffer.fail_channels = set()
    out = publish(targets=[{"channel_id": "tt"}, {"channel_id": "ig"}])
    by = {r["channel_id"]: r for r in out["results"]}
    assert by["tt"].get("duplicate") and by["ig"]["ok"]
    assert [p["channel_id"] for p in fake_buffer.posts] == ["tt", "ig"]


def test_duplicate_publishing_prevented_including_concurrent_clicks(fake_buffer):
    _setup()

    async def two_clicks():
        svc = PublishingService()
        req = PublishClipRequest(targets=[PublishTarget(channel_id="tt")])
        return await asyncio.gather(svc.publish("job000000001", 0, req), svc.publish("job000000001", 0, req))

    results = asyncio.run(two_clicks())
    oks = [r["results"][0]["ok"] for r in results]
    assert sorted(oks) == [False, True]
    assert len(fake_buffer.posts) == 1


def test_upload_failure_marks_all_targets_failed(fake_buffer):
    fake_buffer.upload_fails = True
    _setup()
    out = publish(targets=[{"channel_id": "tt"}, {"channel_id": "yt"}])
    assert all(not r["ok"] and r["publication"]["status"] == "failed" for r in out["results"])
    assert fake_buffer.posts == []
    assert job_store.load_job("job000000001")["clips"][0]["status"] == "approved"


def test_retry_reuses_uploaded_video(fake_buffer):
    fake_buffer.fail_channels = {"tt"}
    _setup()
    publish(targets=[{"channel_id": "tt"}])
    fake_buffer.fail_channels = set()
    assert publish(targets=[{"channel_id": "tt"}])["results"][0]["ok"]
    assert fake_buffer.uploads == 1 and fake_buffer.posts[0]["asset_id"] == "asset-1"


def test_retry_uploads_again_when_buffer_deleted_the_unused_video(fake_buffer):
    fake_buffer.fail_channels = {"tt"}
    _setup()
    publish(targets=[{"channel_id": "tt"}])
    fake_buffer.fail_channels = set()
    fake_buffer.assets.clear()  # Buffer removes unattached assets after 7 days
    assert publish(targets=[{"channel_id": "tt"}])["results"][0]["ok"]
    assert fake_buffer.posts[0]["asset_id"] == "asset-2"


def test_rerender_discards_the_uploaded_video(fake_buffer):
    fake_buffer.fail_channels = {"tt"}
    _setup()
    publish(targets=[{"channel_id": "tt"}])
    job = job_store.load_job("job000000001")
    start = job["clips"][0]["start_seconds"]
    review.request_rerender("job000000001", 0, review.RerenderRequest(start_seconds=start, end_seconds=start + 20))
    assert job_store.load_job("job000000001")["clips"][0]["buffer_assets"] == {}


def test_schedule_validation(fake_buffer):
    _setup()
    with pytest.raises(ValidationError):
        publish(targets=[{"channel_id": "tt"}], mode="customScheduled")
    with pytest.raises(ValidationError):
        publish(targets=[{"channel_id": "tt"}], mode="customScheduled", due_at="2020-01-01T00:00:00Z")
    with pytest.raises(ValidationError):
        publish(targets=[{"channel_id": "tt"}, {"channel_id": "tt"}])


def test_campaign_platform_restrictions(fake_buffer):
    _setup(campaign=make_campaign(allowed_platforms=["tiktok"]))
    out = publish(targets=[{"channel_id": "ig"}])
    assert "does not allow" in out["results"][0]["error"]


def test_legacy_request_shape_still_works(fake_buffer):
    _setup()
    out = publish(channel_ids=["tt"], caption="hello #x")
    assert out["results"][0]["ok"] and fake_buffer.posts[0]["text"] == "hello #x"


def test_manual_confirmation_creates_submission_with_deadline(fake_buffer):
    _setup(campaign=make_campaign())
    pub = publish(targets=[{"channel_id": "tt"}])["results"][0]["publication"]
    svc = PublishingService()
    with pytest.raises(ValidationError):  # URL required for manual confirmation
        svc.confirm_published(pub["id"], ConfirmPublished(published_url="", published_at="2026-12-01T12:00:00Z"))
    published = (datetime.now(timezone.utc) - timedelta(minutes=2)).replace(microsecond=0)
    out = svc.confirm_published(pub["id"], ConfirmPublished(published_url="https://www.tiktok.com/@me/video/9",
                                                            published_at=published.isoformat()))
    assert out["status"] == "published" and out["published_source"] == "manual"
    sub = out["submission"]
    assert sub["status"] == "pending" and sub["social_account"] == "@me"
    assert sub["deadline_at"] == (published + timedelta(minutes=30)).isoformat()
    assert job_store.load_job("job000000001")["clips"][0]["status"] == "submission_required"


def test_buffer_sync_only_marks_published_when_sent(fake_buffer):
    _setup(campaign=make_campaign())
    pub = publish(targets=[{"channel_id": "tt"}])["results"][0]["publication"]
    svc = PublishingService()
    out = asyncio.run(svc.refresh_from_buffer(pub["id"]))
    assert out["status"] == "queued" and out["sync"] == "scheduled"
    sent_at = (datetime.now(timezone.utc) - timedelta(minutes=1)).replace(microsecond=0).isoformat()
    fake_buffer.remote[pub["buffer_post_id"]] = {"id": pub["buffer_post_id"], "status": "sent", "sentAt": sent_at,
                                                 "externalLink": "https://www.tiktok.com/@me/video/5"}
    out = asyncio.run(svc.refresh_from_buffer(pub["id"]))
    assert out["status"] == "published" and out["published_source"] == "buffer"
    assert out["submission"]["published_at"] == sent_at


def test_buffer_unavailable_keeps_status(fake_buffer, monkeypatch):
    _setup()
    pub = publish(targets=[{"channel_id": "tt"}])["results"][0]["publication"]

    async def down(api_key, post_id):
        raise RuntimeError("503 Service Unavailable")

    monkeypatch.setattr(buffer_client, "fetch_post", down)
    out = asyncio.run(PublishingService().refresh_from_buffer(pub["id"]))
    assert out["sync"] == "unavailable" and out["status"] == "queued"


def post(**kw):
    return asyncio.run(PublishingService().post_everywhere("job000000001", 0, **kw))


def test_one_click_approves_and_posts_to_every_supported_channel(fake_buffer):
    _setup(approve=False)
    out = post()
    assert all(r["ok"] for r in out["results"]) and [p["channel_id"] for p in fake_buffer.posts] == ["tt", "ig", "yt"]
    assert job_store.load_job("job000000001")["clips"][0]["status"] == "scheduled"
    assert all(r.get("duplicate") for r in post()["results"]) and len(fake_buffer.posts) == 3  # a second click sends nothing
    assert {p["mode"] for p in fake_buffer.posts} == {"addToQueue"}


def test_posts_go_to_the_queue_unless_asked_to_post_immediately(fake_buffer):
    _setup(approve=False)
    out = post(immediately=True)
    assert {p["mode"] for p in fake_buffer.posts} == {"shareNow"}
    assert all(r["publication"]["mode"] == "shareNow" and r["publication"]["status"] == "queued" for r in out["results"])
    assert all(r.get("duplicate") for r in post(immediately=True)["results"]) and len(fake_buffer.posts) == 3


@pytest.mark.parametrize("immediately", [False, True])
def test_only_the_chosen_channels_are_used_and_the_rest_can_follow(fake_buffer, immediately):
    _setup(approve=False)
    post(channel_ids=["yt"], immediately=immediately)
    assert [p["channel_id"] for p in fake_buffer.posts] == ["yt"]
    assert all(r["ok"] for r in post(channel_ids=["tt"], immediately=immediately)["results"])
    assert [p["channel_id"] for p in fake_buffer.posts] == ["yt", "tt"]


@pytest.mark.parametrize("chosen", [["ig"], ["tt", "ig"], ["gone"], []])
def test_a_channel_that_cannot_be_used_stops_the_post(fake_buffer, chosen):
    _setup(campaign=make_campaign(allowed_platforms=["tiktok"]), approve=False)
    with pytest.raises(ValidationError):
        post(channel_ids=chosen, acknowledge_warnings=True)
    assert fake_buffer.posts == [] and clip_status() == "generated"


def test_one_click_respects_campaign_platforms(fake_buffer):
    _setup(campaign=make_campaign(allowed_platforms=["tiktok"]), approve=False)
    post(acknowledge_warnings=True)
    assert [p["channel_id"] for p in fake_buffer.posts] == ["tt"]


def test_one_click_without_channels_does_not_approve(fake_buffer, monkeypatch):
    async def none(api_key):
        return []

    monkeypatch.setattr(buffer_client, "fetch_channels", none)
    _setup(approve=False)
    with pytest.raises(ValidationError):
        post()
    assert job_store.load_job("job000000001")["clips"][0]["status"] == "generated"


def released():
    return asyncio.run(PublishingService().release_deleted("job000000001", 0))


def clip_status():
    return job_store.load_job("job000000001")["clips"][0]["status"]


def test_clip_deleted_in_buffer_can_be_posted_again(fake_buffer):
    _setup()
    post()
    fake_buffer.remote.clear()
    out = released()
    assert sorted(out["removed"]) == ["instagram", "tiktok", "youtube"] and out["still_in_buffer"] == []
    assert clip_status() == "approved"
    assert all(r["ok"] for r in post()["results"]) and len(fake_buffer.posts) == 6


def test_post_still_in_buffer_is_not_released(fake_buffer):
    _setup()
    post()
    del fake_buffer.remote["post-1"]  # only the TikTok post was deleted
    out = released()
    assert out["removed"] == ["tiktok"] and sorted(out["still_in_buffer"]) == ["instagram", "youtube"]
    assert clip_status() == "scheduled"
    assert [r["ok"] for r in post()["results"]] == [True, False, False]  # the other two are not sent twice


def test_nothing_is_released_when_buffer_cannot_be_asked(fake_buffer, monkeypatch):
    _setup()
    post()
    fake_fetch = fake_buffer.fetch_post
    del fake_buffer.remote["post-1"]

    async def flaky(api_key, post_id):
        if post_id == "post-3":
            raise RuntimeError("503 Service Unavailable")
        return await fake_fetch(api_key, post_id)

    monkeypatch.setattr(buffer_client, "fetch_post", flaky)
    with pytest.raises(ValidationError):
        released()
    assert clip_status() == "scheduled"
    assert {p["status"] for p in PublishingService().list(job_id="job000000001")} == {"queued"}
