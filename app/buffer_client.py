from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

BUFFER_GRAPHQL_URL = "https://api.buffer.com"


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
            ch["organizationName"] = org.get("name", "")
            all_channels.append(ch)

    return all_channels


async def upload_video_for_buffer(
    video_path: Path,
    provider: str = "catbox",
    cloudinary_cloud_name: str = "",
    cloudinary_upload_preset: str = "",
) -> str:
    """Upload a local MP4 to a public host so Buffer's GraphQL API can fetch it."""
    if not video_path.exists():
        raise FileNotFoundError(f"Clip file not found: {video_path}")

    if provider == "cloudinary":
        if not cloudinary_cloud_name.strip() or not cloudinary_upload_preset.strip():
            raise ValueError("Cloudinary Cloud Name and Unsigned Upload Preset are required.")
        url = f"https://api.cloudinary.com/v1_1/{cloudinary_cloud_name.strip()}/video/upload"
        async with httpx.AsyncClient(timeout=180.0) as client:
            with video_path.open("rb") as f:
                resp = await client.post(
                    url,
                    data={"upload_preset": cloudinary_upload_preset.strip()},
                    files={"file": (video_path.name, f, "video/mp4")},
                )
        if resp.status_code >= 400:
            raise RuntimeError(f"Cloudinary upload failed ({resp.status_code}): {resp.text}")
        data = resp.json()
        secure_url = data.get("secure_url")
        if not secure_url:
            raise RuntimeError(f"Cloudinary did not return secure_url: {data}")
        return secure_url

    # Default: catbox.moe (zero-config free public file host)
    async with httpx.AsyncClient(timeout=180.0) as client:
        with video_path.open("rb") as f:
            resp = await client.post(
                "https://catbox.moe/user/api.php",
                data={"reqtype": "fileupload"},
                files={"fileToUpload": (video_path.name, f, "video/mp4")},
            )
    if resp.status_code >= 400:
        raise RuntimeError(f"Catbox upload failed ({resp.status_code}): {resp.text}")
    public_url = resp.text.strip()
    if not public_url.startswith("http"):
        raise RuntimeError(f"Unexpected Catbox response: {public_url}")
    return public_url


async def create_buffer_post(
    api_key: str,
    channel_id: str,
    text: str,
    video_url: str,
    mode: str = "addToQueue",
    due_at: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Schedule or queue a video post to a Buffer channel via GraphQL createPost.

    ``metadata`` is Buffer's PostInputMetaData, e.g. {"youtube": {"title": ..., "categoryId": ...}}
    or {"instagram": {"type": "reel", "shouldShareToFeed": true}}. Values are sent as GraphQL
    variables (never interpolated into the query string).
    """
    scheduled = mode == "customScheduled" and bool(due_at)
    post_input: Dict[str, Any] = {
        "text": text,
        "channelId": channel_id,
        "schedulingType": "automatic",
        "mode": "customScheduled" if scheduled else "addToQueue",
        "assets": [{"video": {"url": video_url}}],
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
    data = await _buffer_graphql(api_key, query, {"input": {"id": post_id}})
    post = data.get("post")
    if not post:
        raise RuntimeError("Buffer did not return the post.")
    return post
