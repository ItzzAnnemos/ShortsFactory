"""Platform-specific publishing through Buffer, with idempotency and honest status tracking.

- One publication record per (clip, Buffer channel). A partial unique index allows at most
  one non-failed record, so double clicks / retries can't create duplicate posts; failed
  attempts can be retried.
- The record is reserved (status "uploading") *before* the upload, so a second click
  during a slow upload is already rejected.
- Buffer accepting a post means "queued"/"scheduled", never "published". Published is set
  only from Buffer's own status (sent + sentAt) or a manual confirmation by the user.
- Per-platform requirements (Buffer docs): YouTube needs metadata.youtube.title + categoryId;
  Instagram needs metadata.instagram.type + shouldShareToFeed; TikTok needs nothing extra.
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

from app import buffer_client, config, job_store
from app.config import load_config
from app.db import Database, get_db
from app.errors import ConflictError, NotFoundError, ValidationError
from app.job_store import ClipStatus
from app.models.publishing import SERVICE_TO_PLATFORM, ConfirmPublished, PublishClipRequest, PublishTarget
from app.models.submission import SubmissionCreate
from app.repositories.publication_repository import PublicationRepository
from app.services.campaign_service import CampaignService
from app.services.caption_service import caption_problems, compose_post_text
from app.services.clip_review_service import ReviewDecision, advance_clip_status, approve_clip, assert_publishable, unschedule_clip
from app.timeutil import iso, now_iso, parse_dt, utcnow
from app.validation import redact_with_config, validate_post_url

PLATFORM_NOTES = {
    "tiktok": "Video post. Caption up to 2,200 characters.",
    "instagram": "Published as a Reel (also shared to feed). Caption up to 2,200 characters, max 30 hashtags.",
    "youtube": "Published as a Short. Requires a title (max 100 characters) and a category.",
}


def describe_channel(ch: Dict[str, Any]) -> Dict[str, Any]:
    """Annotate a Buffer channel with the platform it maps to and known limitations."""
    service = (ch.get("service") or "").lower()
    platform = SERVICE_TO_PLATFORM.get(service)
    warnings: List[str] = []
    if platform is None:
        warnings.append(f"'{service}' channels are not supported by the clipping workflow.")
    if ch.get("isQueuePaused"):
        warnings.append("This channel's Buffer queue is paused: scheduled posts will not be published.")
    return {
        **ch,
        "platform": platform,
        "supported": platform is not None,
        "capabilities": PLATFORM_NOTES.get(platform or "", ""),
        "warnings": warnings,
    }


def _metadata(platform: str, title: str, category_id: str) -> Optional[Dict[str, Any]]:
    if platform == "youtube":
        return {"youtube": {"title": title, "categoryId": category_id}}
    if platform == "instagram":
        return {"instagram": {"type": "reel", "shouldShareToFeed": True}}
    return None


class PublishingService:
    def __init__(self, db: Optional[Database] = None) -> None:
        self.db = db or get_db()
        self.repo = PublicationRepository(self.db)

    # ---- publish -----------------------------------------------------------------
    async def publish(self, job_id: str, clip_index: int, req: PublishClipRequest) -> Dict[str, Any]:
        cfg = load_config()
        if not cfg.buffer_api_key:
            raise ValidationError("Buffer API key is not configured in Settings.")
        targets = list(req.targets) or [PublishTarget(channel_id=c, caption=req.caption) for c in req.channel_ids]
        if not targets:
            raise ValidationError("Select at least one Buffer channel.")
        if len({t.channel_id for t in targets}) != len(targets):
            raise ValidationError("Each channel can only be selected once.")

        due_at: Optional[str] = None
        if req.mode == "customScheduled":
            due = parse_dt(req.due_at, "due_at")
            if due is None:
                raise ValidationError("Pick a date and time to schedule the post.")
            if due < utcnow() + timedelta(minutes=1):
                raise ValidationError("The scheduled time must be in the future.")
            due_at = iso(due)

        job = job_store.load_job(job_id)
        clip = job_store.get_clip(job, clip_index)
        assert_publishable(clip)
        clip_path = config.CLIPS_DIR / job_id / clip["filename"]
        if not clip_path.exists():
            raise NotFoundError("Rendered clip file is missing.")
        campaign = CampaignService(self.db).find(job.get("campaign_id"))
        allowed = (campaign or {}).get("allowed_platforms") or []

        try:
            channels = {ch["id"]: describe_channel(ch) for ch in await buffer_client.fetch_channels(cfg.buffer_api_key)}
        except Exception as exc:  # noqa: BLE001
            raise ValidationError(f"Could not load Buffer channels: {redact_with_config(exc)}")

        results: List[Dict[str, Any]] = []
        reserved: List[Dict[str, Any]] = []
        for target in targets:
            res: Dict[str, Any] = {"channel_id": target.channel_id, "ok": False}
            results.append(res)
            ch = channels.get(target.channel_id)
            if not ch:
                res["error"] = "Channel not found in your Buffer account."
                continue
            platform = ch["platform"]
            res.update(platform=platform, channel_name=ch.get("displayName") or ch.get("name"))
            if not platform:
                res["error"] = ch["warnings"][0]
                continue
            if allowed and platform not in allowed:
                res["error"] = f"This campaign does not allow {platform}."
                continue
            cap_cfg = dict((clip.get("platform_captions") or {}).get(platform) or {})
            if platform == "youtube":
                post_cfg = {
                    "title": target.title or cap_cfg.get("title") or clip.get("title") or "",
                    "description": cap_cfg.get("description", clip.get("social_caption", "")),
                    "tags": cap_cfg.get("tags") or [],
                }
                if target.caption is not None:
                    post_cfg.update(description=target.caption, tags=[])
            elif target.caption is not None:
                post_cfg = {"caption": target.caption, "hashtags": []}
            else:
                post_cfg = cap_cfg or {"caption": clip.get("social_caption") or "", "hashtags": []}
            problems = caption_problems(platform, post_cfg)
            if problems:
                res["error"] = " ".join(problems)
                continue
            text = compose_post_text(platform, post_cfg)
            title = post_cfg.get("title") if platform == "youtube" else None
            pub = {
                "id": uuid.uuid4().hex[:12], "job_id": job_id, "clip_index": clip_index,
                "campaign_id": job.get("campaign_id"), "platform": platform, "channel_id": target.channel_id,
                "channel_name": res["channel_name"], "caption": text, "title": title,
                "tags": post_cfg.get("tags") or post_cfg.get("hashtags") or [], "mode": req.mode,
                "scheduled_at": due_at, "status": "uploading", "created_at": now_iso(), "updated_at": now_iso(),
            }
            try:
                self.repo.insert(pub)  # idempotency gate
            except sqlite3.IntegrityError:
                existing = self.repo.find_active(job_id, clip_index, target.channel_id)
                res.update(duplicate=True, publication=existing,
                           error=f"Already {existing['status'] if existing else 'sent'} on this channel; not sent again.")
                continue
            reserved.append({"pub": pub, "res": res, "organization_id": ch["organizationId"], "metadata": _metadata(platform, title or "", target.youtube_category_id)})

        # A Buffer asset belongs to one organization, so upload once per organization.
        for org_id in dict.fromkeys(item["organization_id"] for item in reserved):
            items = [item for item in reserved if item["organization_id"] == org_id]
            asset_id = await self._ensure_asset(job_id, clip_index, clip, clip_path, cfg.buffer_api_key, org_id, items)
            if asset_id:
                for item in items:
                    await self._send(item, cfg.buffer_api_key, asset_id, req.mode, due_at)

        succeeded = [r for r in results if r.get("ok")]
        if succeeded:
            self._record_on_clip(job_id, clip_index, results)
            advance_clip_status(job_id, clip_index, ClipStatus.SCHEDULED, "Sent to Buffer")
            self._notify_scheduled(job_id, clip, succeeded)
        return {"results": results}

    async def post_everywhere(self, job_id: str, clip_index: int, acknowledge_warnings: bool = False,
                              immediately: bool = False, channel_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        """One click: approve the clip and queue it (or publish it right away) on the chosen channels, or on every connected one its campaign allows."""
        cfg = load_config()
        if not cfg.buffer_api_key:
            raise ValidationError("Add your Buffer API key in Settings to post.")
        job = job_store.load_job(job_id)
        clip = job_store.get_clip(job, clip_index)
        allowed = (CampaignService(self.db).find(job.get("campaign_id")) or {}).get("allowed_platforms") or []
        try:
            channels = [describe_channel(ch) for ch in await buffer_client.fetch_channels(cfg.buffer_api_key)]
        except Exception as exc:  # noqa: BLE001
            raise ValidationError(f"Could not load Buffer channels: {redact_with_config(exc)}")
        targets = [PublishTarget(channel_id=ch["id"]) for ch in channels if ch["supported"] and (not allowed or ch["platform"] in allowed)]
        if not targets:
            raise ValidationError("No connected Buffer channel can be used for this clip.")
        if channel_ids is not None:
            if not channel_ids or set(channel_ids) - {t.channel_id for t in targets}:
                raise ValidationError("Choose at least one channel." if not channel_ids else "One of the chosen channels cannot be used for this clip.")
            targets = [t for t in targets if t.channel_id in channel_ids]
        if clip["status"] not in ClipStatus.PUBLISHABLE:
            approve_clip(job_id, clip_index, ReviewDecision(note="Posted with one click", acknowledge_warnings=acknowledge_warnings))
        return await self.publish(job_id, clip_index, PublishClipRequest(targets=targets, mode="shareNow" if immediately else "addToQueue"))

    async def _ensure_asset(self, job_id: str, clip_index: int, clip: Dict[str, Any], clip_path,
                            api_key: str, org_id: str, items: List[Dict[str, Any]]) -> Optional[str]:
        """Return a ready Buffer asset id for the clip, reusing an earlier upload if Buffer still has it."""
        try:
            asset_id = clip["buffer_assets"].get(org_id)
            if asset_id and await buffer_client.fetch_asset_status(api_key, org_id, asset_id) == "ready":
                return asset_id
            asset_id = await buffer_client.upload_video_to_buffer(api_key, org_id, clip_path)
        except Exception as exc:  # noqa: BLE001
            msg = f"Video upload to Buffer failed: {redact_with_config(exc)}"
            for item in items:
                self.repo.update(item["pub"]["id"], {"status": "failed", "error": msg, "updated_at": now_iso()})
                item["res"].update(error=msg, publication=self.repo.get(item["pub"]["id"]))
            return None
        job_store.update_job(job_id, lambda j: job_store.get_clip(j, clip_index)["buffer_assets"].__setitem__(org_id, asset_id))
        return asset_id

    async def _send(self, item: Dict[str, Any], api_key: str, asset_id: str, mode: str, due_at: Optional[str]) -> None:
        pub, res = item["pub"], item["res"]
        try:
            post = await buffer_client.create_buffer_post(
                api_key=api_key, channel_id=pub["channel_id"], text=pub["caption"], asset_id=asset_id,
                mode=mode, due_at=due_at, metadata=item["metadata"],
            )
            status = "scheduled" if mode == "customScheduled" else "queued"
            self.repo.update(pub["id"], {
                "status": status, "buffer_post_id": post.get("id"), "buffer_status": post.get("status"),
                "scheduled_at": post.get("dueAt") or due_at, "error": None, "updated_at": now_iso(),
            })
            res["ok"] = True
        except Exception as exc:  # noqa: BLE001
            self.repo.update(pub["id"], {"status": "failed", "error": redact_with_config(exc), "updated_at": now_iso()})
            res["error"] = redact_with_config(exc)
        res["publication"] = self.repo.get(pub["id"])

    def _record_on_clip(self, job_id: str, clip_index: int, results: List[Dict[str, Any]]) -> None:
        def _fn(job: Dict[str, Any]) -> None:
            clip = job_store.get_clip(job, clip_index)
            for r in results:
                if r.get("ok"):
                    p = r["publication"]
                    clip["published_posts"].append({"channel_id": p["channel_id"], "ok": True, "publication_id": p["id"],
                                                    "platform": p["platform"], "post": {"id": p["buffer_post_id"]}})
        job_store.update_job(job_id, _fn)

    def _notify_scheduled(self, job_id: str, clip: Dict[str, Any], succeeded: List[Dict[str, Any]]) -> None:
        from app.services.notification_service import NotificationService

        for r in succeeded:
            p = r["publication"]
            NotificationService(self.db).emit(
                "post_scheduled", f"Post {p['status']} on {p['platform']}",
                f"{clip.get('title')} → {p.get('channel_name') or p['channel_id']}. Not published yet: confirm once it is live.",
                "info", "publication", p["id"], f"post_scheduled:{p['id']}",
            )

    # ---- status & confirmation ---------------------------------------------------------
    def get(self, pub_id: str) -> Dict[str, Any]:
        pub = self.repo.get(pub_id)
        if not pub:
            raise NotFoundError("Publication not found")
        from app.repositories.submission_repository import SubmissionRepository

        sub = SubmissionRepository(self.db).find_by_publication(pub_id)
        return {**pub, "submission_id": sub["id"] if sub else None}

    def list(self, **filters: Any) -> List[Dict[str, Any]]:
        return self.repo.list(**filters)

    def confirm_published(self, pub_id: str, req: ConfirmPublished, source: str = "manual") -> Dict[str, Any]:
        pub = self.get(pub_id)
        if pub["status"] in ("uploading", "failed", "draft"):
            raise ConflictError(f"A '{pub['status']}' post cannot be confirmed as published.")
        published_url = validate_post_url(req.published_url, pub["platform"]) if req.published_url else None
        published_at = parse_dt(req.published_at, "published_at")
        if published_at is None:
            raise ValidationError("The actual publication time is required.")
        if published_at > utcnow() + timedelta(minutes=5):
            raise ValidationError("Publication time cannot be in the future.")
        if source == "manual" and not published_url:
            raise ValidationError("The public post URL is required.")
        self.repo.update(pub_id, {"status": "published", "published_url": published_url, "published_at": iso(published_at),
                                  "published_source": source, "error": None, "updated_at": now_iso()})
        advance_clip_status(pub["job_id"], pub["clip_index"], ClipStatus.PUBLISHED, f"Confirmed published ({source})")
        submission = self._ensure_submission(self.repo.get(pub_id), source)
        from app.services.notification_service import NotificationService

        NotificationService(self.db).emit(
            "post_published", f"Published on {pub['platform']}",
            "Submission deadline started." if submission else "Not linked to a campaign: no submission needed.",
            "success", "publication", pub_id, f"post_published:{pub_id}",
        )
        out = self.get(pub_id)
        out["submission"] = submission
        return out

    def _ensure_submission(self, pub: Dict[str, Any], source: str) -> Optional[Dict[str, Any]]:
        """Create (or update) the submission task for a confirmed publication of a campaign clip."""
        if not pub.get("campaign_id"):
            return None
        from app.services.submission_service import SubmissionService

        subs = SubmissionService(self.db)
        existing = subs.repo.find_by_publication(pub["id"])
        if existing:
            from app.models.submission import SubmissionUpdate

            upd = SubmissionUpdate(published_at=pub["published_at"])
            if pub.get("published_url"):
                upd.published_url = pub["published_url"]
            return subs.update(existing["id"], upd, source=source)
        return subs.create(SubmissionCreate(
            campaign_id=pub["campaign_id"], job_id=pub["job_id"], clip_index=pub["clip_index"], platform=pub["platform"],
            social_account=pub.get("channel_name") or pub["channel_id"], publication_id=pub["id"],
            buffer_post_id=pub.get("buffer_post_id"), published_url=pub.get("published_url"),
            published_at=pub["published_at"],
        ), source=source)

    def mark_failed(self, pub_id: str, reason: str) -> Dict[str, Any]:
        pub = self.get(pub_id)
        if pub["status"] == "published":
            raise ConflictError("A confirmed published post cannot be marked failed.")
        self.repo.update(pub_id, {"status": "failed", "error": (reason or "Marked failed by user")[:2000], "updated_at": now_iso()})
        return self.get(pub_id)

    async def release_deleted(self, job_id: str, clip_index: int) -> Dict[str, Any]:
        """Forget queued posts the user deleted in Buffer. Buffer is asked about each one, so a post that is
        still there keeps its duplicate protection; if Buffer cannot be asked, nothing changes."""
        cfg = load_config()
        waiting = [p for p in self.repo.list(job_id=job_id, clip_index=clip_index)
                   if p["status"] in ("queued", "scheduled", "unknown") and p["buffer_post_id"]]
        gone, still = [], []
        for pub in waiting:
            try:
                await buffer_client.fetch_post(cfg.buffer_api_key, pub["buffer_post_id"])
                still.append(pub)
            except buffer_client.PostNotFoundError:
                gone.append(pub)
            except Exception as exc:  # noqa: BLE001
                raise ValidationError(f"Could not check with Buffer, so nothing was changed: {redact_with_config(exc)}")
        for pub in gone:
            self.repo.update(pub["id"], {"status": "failed", "buffer_status": "deleted", "error": None, "updated_at": now_iso()})
        if gone and all(p["status"] == "failed" for p in self.repo.list(job_id=job_id, clip_index=clip_index)):
            unschedule_clip(job_id, clip_index, "Deleted in Buffer")
        return {"removed": [p["platform"] for p in gone], "still_in_buffer": [p["platform"] for p in still]}

    async def refresh_from_buffer(self, pub_id: str) -> Dict[str, Any]:
        """Sync one post's state from Buffer. Only Buffer's status=sent marks it published."""
        pub = self.get(pub_id)
        if not pub.get("buffer_post_id") or pub["status"] in ("published", "failed"):
            return {**pub, "sync": "skipped"}
        cfg = load_config()
        try:
            post = await buffer_client.fetch_post(cfg.buffer_api_key, pub["buffer_post_id"])
        except Exception as exc:  # noqa: BLE001
            # Status stays as it was; the manual confirmation workflow remains available.
            return {**pub, "sync": "unavailable", "sync_error": redact_with_config(exc)}
        status = (post.get("status") or "").lower()
        self.repo.update(pub_id, {"buffer_status": status, "updated_at": now_iso()})
        if status == "sent" and post.get("sentAt"):
            url = post.get("externalLink")
            try:
                if url:
                    validate_post_url(url, pub["platform"])
            except ValidationError:
                url = None
            return {**self.confirm_published(pub_id, ConfirmPublished(published_url=url or "", published_at=post["sentAt"]),
                                             source="buffer"), "sync": "published"}
        if status == "error":
            msg = ((post.get("error") or {}).get("message")) or "Buffer reported a publishing error."
            self.repo.update(pub_id, {"status": "failed", "error": msg[:2000], "updated_at": now_iso()})
        elif status == "scheduled" and post.get("dueAt"):
            self.repo.update(pub_id, {"scheduled_at": post["dueAt"]})
        elif status not in ("scheduled", "sending", "draft", "needs_approval"):
            self.repo.update(pub_id, {"status": "unknown"})
        return {**self.get(pub_id), "sync": status or "unknown"}
