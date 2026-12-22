from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

BUFFER_GRAPHQL_URL = "https://api.buffer.com"
BUFFER_UPLOAD_URL = "https://uploads.buffer.com/uploads"
MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # Buffer's limit for a single-request upload
ASSET_POLL_DELAYS = (5, 10, 20, 40, 60)  # seconds; Buffer asks for 5s first, then doubling up to 60s

_sleep = asyncio.sleep


class PostNotFoundError(RuntimeError):
    """Buffer no longer has this post (it was deleted there)."""


async def _buffer_graphql(api_key: str, query: str, variables: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if not api_key.strip():
        raise ValueError("Buffer API key is required.")
    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        body: Dict[str, Any] = {"query": query}
        if variables:
            body["variables"] = variables
        resp = await client.post(BUFFER_GRAPHQL_URL, headers=headers, json=body)
    if resp.status_code >= 400:
        raise RuntimeError(f"Buffer API HTTP {resp.status_code}: {resp.text}")
    payload = resp.json()
    if "errors" in payload and payload["errors"]:
        msgs = "; ".join(e.get("message", str(e)) for e in payload["errors"])
        raise RuntimeError(f"Buffer GraphQL error: {msgs}")
    return payload.get("data") or {}


async def fetch_channels(api_key: str) -> List[Dict[str, Any]]:
    """Fetch all connected social channels across the user's Buffer organizations."""
    org_query = """
    query GetOrganizations {
      account {
        organizations {
          id
          name
        }
      }
    }
    """
    org_data = await _buffer_graphql(api_key, org_query)
    orgs = (org_data.get("account") or {}).get("organizations") or []
    all_channels: List[Dict[str, Any]] = []

    for org in orgs:
        org_id = org.get("id")
        if not org_id:
            continue
        ch_query = f"""
        query GetChannels {{
          channels(input: {{ organizationId: {json.dumps(org_id)} }}) {{
            id
            name
            displayName
            service
            avatar
            isQueuePaused
          }}
        }}
        """
        ch_data = await _buffer_graphql(api_key, ch_query)
        for ch in ch_data.get("channels") or []:
            ch["organizationId"] = org_id
            ch["organizationName"] = org.get("name", "")
            all_channels.append(ch)

    return all_channels


async def fetch_asset_status(api_key: str, organization_id: str, asset_id: str) -> Optional[str]:
    """Return "ready" | "processing" | "failed", or None if Buffer no longer has the asset."""
    query = """
    query GetAssets($input: AssetsInput!) {
      assets(input: $input) { edges { node { id status } } }
    }
    """
    data = await _buffer_graphql(api_key, query, {"input": {"organizationId": organization_id, "ids": [asset_id]}})
    for edge in (data.get("assets") or {}).get("edges") or []:
        node = edge.get("node") or {}
        if node.get("id") == asset_id:
            return node.get("status")
    return None


async def upload_video_to_buffer(api_key: str, organization_id: str, video_path: Path) -> str:
    """Upload a local video to Buffer's media storage and return its asset id once it is ready.

    Uses the single-request upload (https://developers.buffer.com/guides/hosting-media.html).
    Buffer deletes assets that are not attached to a post after 7 days.
    """
    if not video_path.exists():
        raise FileNotFoundError(f"Clip file not found: {video_path}")
    size = video_path.stat().st_size
    if size > MAX_UPLOAD_BYTES:
        raise ValueError(f"Clip is {size / 1024 / 1024:.0f} MB; Buffer accepts at most 100 MB per upload. Shorten it and re-render.")

    def b64(value: str) -> str:
        return base64.b64encode(value.encode("utf-8")).decode("ascii")

    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        "Tus-Resumable": "1.0.0",
        "Content-Type": "application/offset+octet-stream",
        "Upload-Length": str(size),
        "Upload-Metadata": f"filename {b64(video_path.name)},organizationId {b64(organization_id)}",
    }
    async with httpx.AsyncClient(timeout=300.0) as client:
        resp = await client.post(BUFFER_UPLOAD_URL, headers=headers, content=video_path.read_bytes())
    if resp.status_code == 403:
        raise RuntimeError(
            "Buffer refused the upload: the API key needs the assets:write permission. Keys created before "
            "December 3, 2026 don't have it. Create a new key at https://publish.buffer.com/settings/api."
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"Buffer upload failed (HTTP {resp.status_code}): {resp.text}")
    asset = resp.json()
    asset_id, status = asset.get("id"), asset.get("status")
    if not asset_id:
        raise RuntimeError(f"Unexpected Buffer upload response: {asset}")

    for delay in ASSET_POLL_DELAYS:
        if status != "processing":
            break
        await _sleep(delay)
        status = await fetch_asset_status(api_key, organization_id, asset_id)
    if status == "processing":
        raise RuntimeError("Buffer is still processing the video. Try again in a few minutes.")
    if status != "ready":
        raise RuntimeError(f"Buffer could not process the video (status: {status}).")
    return asset_id


async def create_buffer_post(
    api_key: str,
    channel_id: str,
    text: str,
    asset_id: str,
    mode: str = "addToQueue",
    due_at: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Queue, schedule or immediately publish (mode "shareNow") a video post via GraphQL createPost.

    ``asset_id`` comes from ``upload_video_to_buffer``.
    ``metadata`` is Buffer's PostInputMetaData, e.g. {"youtube": {"title": ..., "categoryId": ...}}
    or {"instagram": {"type": "reel", "shouldShareToFeed": true}}. Values are sent as GraphQL
    variables (never interpolated into the query string).
    """
    scheduled = mode == "customScheduled" and bool(due_at)
    post_input: Dict[str, Any] = {
        "text": text,
        "channelId": channel_id,
        "schedulingType": "automatic",
        "mode": "customScheduled" if scheduled else "shareNow" if mode == "shareNow" else "addToQueue",
        "assets": [{"video": {"id": asset_id}}],
    }
    if scheduled:
        post_input["dueAt"] = due_at
    if metadata:
        post_input["metadata"] = metadata

    mutation = """
    mutation CreateVideoPost($input: CreatePostInput!) {
      createPost(input: $input) {
        ... on PostActionSuccess {
          post { id text dueAt status }
        }
        ... on MutationError {
          message
        }
      }
    }
    """
    data = await _buffer_graphql(api_key, mutation, {"input": post_input})
    result = data.get("createPost") or {}
    if "message" in result and result["message"]:
        raise RuntimeError(f"Buffer rejected post: {result['message']}")
    post = result.get("post")
    if not post:
        raise RuntimeError(f"Unexpected Buffer createPost response: {data}")
    return post


async def fetch_post(api_key: str, post_id: str) -> Dict[str, Any]:
    """Fetch a post's delivery state (status: draft|needs_approval|scheduled|sending|sent|error)."""
    query = """
    query GetPost($input: PostInput!) {
      post(input: $input) {
        id
        status
        dueAt
        sentAt
        externalLink
        error { message }
      }
    }
    """
    try:
        data = await _buffer_graphql(api_key, query, {"input": {"id": post_id}})
    except RuntimeError as exc:
        if "post not found" in str(exc).lower():
            raise PostNotFoundError("Buffer no longer has this post.") from exc
        raise
    post = data.get("post")
    if not post:
        raise RuntimeError("Buffer did not return the post.")
    return post
