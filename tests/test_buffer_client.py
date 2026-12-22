from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest

from app import buffer_client


@pytest.fixture
def http(monkeypatch):
    """Route buffer_client's real httpx calls to a handler and record every request."""
    class Recorder:
        requests = []
        handler = None

    rec = Recorder()
    rec.requests = []

    def dispatch(request):
        rec.requests.append(request)
        return rec.handler(request)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(buffer_client.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(dispatch), **kw))

    async def no_wait(seconds):
        return None

    monkeypatch.setattr(buffer_client, "_sleep", no_wait)
    return rec


@pytest.fixture
def clip(tmp_path):
    p = tmp_path / "clip_1.mp4"
    p.write_bytes(b"video-bytes")
    return p


def upload(path):
    return asyncio.run(buffer_client.upload_video_to_buffer("key-1", "org-1", path))


def assets_reply(status):
    edges = [{"node": {"id": "asset-1", "status": status}}] if status else []
    return httpx.Response(200, json={"data": {"assets": {"edges": edges}}})


def test_upload_sends_file_to_buffer_and_returns_asset_id(http, clip):
    http.handler = lambda r: httpx.Response(201, json={"id": "asset-1", "status": "ready"})
    assert upload(clip) == "asset-1"
    (req,) = http.requests
    assert (req.method, str(req.url)) == ("POST", "https://uploads.buffer.com/uploads")
    assert req.headers["Authorization"] == "Bearer key-1"
    assert req.headers["Tus-Resumable"] == "1.0.0"
    assert req.headers["Content-Type"] == "application/offset+octet-stream"
    assert req.headers["Upload-Length"] == "11"
    meta = dict(pair.split(" ") for pair in req.headers["Upload-Metadata"].split(","))
    assert {k: base64.b64decode(v).decode() for k, v in meta.items()} == {"filename": "clip_1.mp4", "organizationId": "org-1"}
    assert req.content == b"video-bytes"


def test_upload_waits_until_asset_is_ready(http, clip):
    replies = iter([httpx.Response(201, json={"id": "asset-1", "status": "processing"}),
                    assets_reply("processing"), assets_reply("ready")])
    http.handler = lambda r: next(replies)
    assert upload(clip) == "asset-1"
    assert len(http.requests) == 3


def test_upload_reports_failed_processing(http, clip):
    replies = iter([httpx.Response(201, json={"id": "asset-1", "status": "processing"}), assets_reply("failed")])
    http.handler = lambda r: next(replies)
    with pytest.raises(RuntimeError, match="could not process"):
        upload(clip)


def test_upload_without_permission_explains_how_to_fix_the_key(http, clip):
    http.handler = lambda r: httpx.Response(403, text="forbidden")
    with pytest.raises(RuntimeError, match="assets:write"):
        upload(clip)


def test_file_over_single_request_limit_is_rejected_before_uploading(http, clip):
    with clip.open("r+b") as f:
        f.truncate(buffer_client.MAX_UPLOAD_BYTES + 1)  # sparse file: uses no disk space
    with pytest.raises(ValueError, match="100 MB"):
        upload(clip)
    assert http.requests == []


def test_create_post_attaches_video_by_asset_id(http):
    http.handler = lambda r: httpx.Response(200, json={"data": {"createPost": {"post": {"id": "p1", "status": "scheduled"}}}})
    asyncio.run(buffer_client.create_buffer_post("key-1", "ch", "hi", asset_id="asset-1"))
    sent = json.loads(http.requests[0].content)["variables"]["input"]
    assert sent["assets"] == [{"video": {"id": "asset-1"}}]


def test_channels_carry_their_organization_id(http):
    def handler(request):
        if "GetOrganizations" in json.loads(request.content)["query"]:
            return httpx.Response(200, json={"data": {"account": {"organizations": [{"id": "org-1", "name": "Mine"}]}}})
        return httpx.Response(200, json={"data": {"channels": [{"id": "yt", "service": "youtube"}]}})

    http.handler = handler
    (ch,) = asyncio.run(buffer_client.fetch_channels("key-1"))
    assert ch["organizationId"] == "org-1"


@pytest.mark.parametrize("message, missing", [("Post not found", True), ("Rate limit exceeded", False)])
def test_fetch_post_tells_a_deleted_post_from_other_errors(http, message, missing):
    http.handler = lambda request: httpx.Response(200, json={"errors": [{"message": message}]})
    with pytest.raises(RuntimeError) as err:
        asyncio.run(buffer_client.fetch_post("key", "p1"))
    assert (type(err.value).__name__ == "PostNotFoundError") is missing


@pytest.mark.parametrize("mode, due_at, sent", [("shareNow", None, "shareNow"), ("addToQueue", None, "addToQueue"),
                                                ("customScheduled", "2030-01-01T10:00:00Z", "customScheduled"),
                                                ("customScheduled", None, "addToQueue")])
def test_post_mode_reaches_buffer(monkeypatch, mode, due_at, sent):
    seen = {}

    async def graphql(api_key, query, variables=None):
        seen.update(variables["input"])
        return {"createPost": {"post": {"id": "p1"}}}

    monkeypatch.setattr(buffer_client, "_buffer_graphql", graphql)
    asyncio.run(buffer_client.create_buffer_post("key-1", "ch", "hi", asset_id="asset-1", mode=mode, due_at=due_at))
    assert seen["mode"] == sent and seen.get("dueAt") == due_at
