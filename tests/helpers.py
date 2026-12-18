from __future__ import annotations

from typing import Any, Dict, List, Optional

from app import job_store
from app.models.campaign import CampaignCreate
from app.services.campaign_service import CampaignService


def make_campaign(**kw: Any) -> Dict[str, Any]:
    base = dict(
        name="Podcast campaign", status="active", allowed_platforms=["tiktok", "instagram", "youtube"],
        min_duration=15, max_duration=60, required_hashtags=["#ad"], submission_deadline_minutes=30,
        cpm=2.0, max_budget=1000, fee_percentage=10, niche="personal finance investing",
        sources=[{"url": "https://youtu.be/j1pKDa1sHqI", "permission": "authorized"}],
    )
    base.update(kw)
    return CampaignService().create(CampaignCreate(**base))


def make_clip(idx: int = 0, **kw: Any) -> Dict[str, Any]:
    clip = {
        "index": idx, "rank": idx + 1, "title": f"Clip {idx + 1}", "hook": "Why most people lose money",
        "start_seconds": 10.0 + idx * 100, "end_seconds": 40.0 + idx * 100, "duration": 30.0,
        "virality_score": 80, "scores": {"hook_strength": 80, "flow": 80, "value": 80, "shareability": 80},
        "reasoning": "Strong hook", "social_caption": "Why most people lose money #money",
        "video_url": f"/api/clips/x/clip_{idx + 1}.mp4", "thumbnail_url": f"/api/clips/x/clip_{idx + 1}.jpg",
        "filename": f"clip_{idx + 1}.mp4", "render_status": "ready", "framing": "crop", "burn_captions": True,
    }
    clip.update(kw)
    return job_store.normalize_clip(clip)


def make_job(job_id: str = "job000000001", campaign: Optional[Dict[str, Any]] = None,
             clips: Optional[List[Dict[str, Any]]] = None, source_approved: bool = True) -> Dict[str, Any]:
    from app.services.caption_service import build_platform_captions

    clips = clips if clips is not None else [make_clip(0), make_clip(1)]
    for c in clips:
        if not c.get("platform_captions"):
            c["platform_captions"] = build_platform_captions(c, campaign)
    job = {
        "job_id": job_id, "youtube_url": "https://youtu.be/j1pKDa1sHqI", "status": "completed", "step": "Done",
        "progress": 100, "created_at": "2026-12-01T10:00:00+00:00",
        "options": {"num_clips": 2, "min_duration": 15, "max_duration": 60, "framing": "crop", "burn_captions": True, "topic_focus": ""},
        "video_meta": {"video_id": "j1pKDa1sHqI", "title": "Source", "duration": 600.0},
        "campaign_id": campaign["id"] if campaign else None,
        "source_check": {"status": "authorized" if source_approved else "unverified", "approved": source_approved,
                         "message": "ok" if source_approved else "Source is not authorized"},
        "clips": clips, "error": None,
    }
    return job_store.create_job(job)
