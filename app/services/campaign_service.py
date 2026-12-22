"""Campaign management and campaign → job requirement application."""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from app.db import Database, get_db
from app.errors import NotFoundError, ValidationError
from app.models.campaign import CampaignCreate, CampaignUpdate
from app.repositories.campaign_repository import CampaignRepository
from app.services import branding
from app.timeutil import now_iso
from app.validation import source_key

SOURCE_MESSAGES = {
    "authorized": "Source is listed as authorized for this campaign.",
    "restricted": "Source is listed for this campaign but marked RESTRICTED. Check the campaign rules before clipping it.",
    "unverified": "Source is listed for this campaign but its permission is UNVERIFIED. It is not treated as approved.",
    "not_listed": "Source is NOT listed among this campaign's approved source videos. It is not treated as approved.",
    "any_allowed": "This campaign allows any video.",
    "no_campaign": "No campaign selected; source authorization was not checked.",
}


class CampaignService:
    def __init__(self, db: Optional[Database] = None) -> None:
        self.repo = CampaignRepository(db or get_db())

    # ---- CRUD -----------------------------------------------------------------
    def create(self, req: CampaignCreate) -> Dict[str, Any]:
        values = req.model_dump()
        values["sources"] = [s.model_dump() for s in (req.sources or [])]
        values["provider"] = values.get("provider") or "contentrewards"
        values["status"] = values.get("status") or "draft"
        values["allowed_platforms"] = values.get("allowed_platforms") or []
        values["required_hashtags"] = values.get("required_hashtags") or []
        values["any_source"] = bool(values.get("any_source"))
        _check_cross_field(values)
        now = now_iso()
        values.update(id=uuid.uuid4().hex[:12], created_at=now, updated_at=now,
                      archived_at=now if values["status"] == "archived" else None,
                      budget_remaining_updated_at=now if values.get("budget_remaining") is not None else None)
        self.repo.insert(values)
        return self.get(values["id"])

    def update(self, campaign_id: str, req: CampaignUpdate) -> Dict[str, Any]:
        current = self.get(campaign_id)
        changes = req.model_dump(exclude_unset=True)
        if "sources" in changes:
            changes["sources"] = [s.model_dump() for s in (req.sources or [])]
        if changes.get("overlay"):
            changes["overlay"] = req.overlay.model_dump()  # with the defaults
        if "any_source" in changes:
            changes["any_source"] = bool(changes["any_source"])
        for key in ("allowed_platforms", "required_hashtags"):
            if key in changes and changes[key] is None:
                changes[key] = []
        if "name" in changes and changes["name"] is None:
            raise ValidationError("name must not be empty")
        for key in ("provider", "status"):
            if key in changes and changes[key] is None:
                changes.pop(key)
        merged = {**current, **changes}
        _check_cross_field(merged)
        if "budget_remaining" in changes:
            changes["budget_remaining_updated_at"] = now_iso() if changes["budget_remaining"] is not None else None
        if "status" in changes:
            if changes["status"] == "archived" and current["status"] != "archived":
                changes["archived_at"] = now_iso()
            elif changes["status"] != "archived":
                changes["archived_at"] = None
        changes["updated_at"] = now_iso()
        self.repo.update(campaign_id, changes)
        return self.get(campaign_id)

    def archive(self, campaign_id: str) -> Dict[str, Any]:
        """Campaigns are never hard-deleted: jobs, publications and submissions keep referencing them."""
        return self.update(campaign_id, CampaignUpdate(status="archived"))

    def get(self, campaign_id: str) -> Dict[str, Any]:
        campaign = self.repo.get(campaign_id)
        if not campaign:
            raise NotFoundError("Campaign not found")
        return campaign

    def find(self, campaign_id: Optional[str]) -> Optional[Dict[str, Any]]:
        return self.repo.get(campaign_id) if campaign_id else None

    def list(self, include_archived: bool = False) -> List[Dict[str, Any]]:
        return self.repo.list(include_archived=include_archived)


def _check_cross_field(values: Dict[str, Any]) -> None:
    lo, hi = values.get("min_duration"), values.get("max_duration")
    if lo is not None and hi is not None and lo > hi:
        raise ValidationError("Minimum duration cannot be greater than maximum duration.")
    rem, budget = values.get("budget_remaining"), values.get("max_budget")
    if rem is not None and budget is not None and rem > budget:
        raise ValidationError("Remaining budget cannot exceed the maximum budget.")
    if values.get("overlay") and not branding.path(values["overlay"]["image"]).exists():
        raise ValidationError("The branding picture is no longer here. Add it again.")


# ---- Source authorization ---------------------------------------------------------

def check_source(campaign: Optional[Dict[str, Any]], url: str) -> Dict[str, Any]:
    """Classify a job's source URL against the campaign's source list.

    Only an explicit 'authorized' entry counts as approved, or a video that is not listed when the
    campaign allows any video. Anything else must be acknowledged by the user.
    """
    if not campaign:
        return {"status": "no_campaign", "approved": False, "message": SOURCE_MESSAGES["no_campaign"]}
    key = source_key(url)
    match = next((s for s in campaign.get("sources") or [] if source_key(s["url"]) == key), None)
    status = match["permission"] if match else "any_allowed" if campaign.get("any_source") else "not_listed"
    return {
        "status": status,
        "approved": status in ("authorized", "any_allowed"),
        "message": SOURCE_MESSAGES[status],
        "matched_source": match,
    }


# ---- Requirements ---------------------------------------------------------------

def effective_job_options(campaign: Optional[Dict[str, Any]], opts: Dict[str, Any]) -> Dict[str, Any]:
    """Apply mandatory campaign requirements to job options; non-mandatory ones stay user-overridable.

    Mandatory: duration range (clamped into the campaign range).
    Overridable: number of clips, framing, captions, topic focus (defaults to campaign niche).
    """
    out = dict(opts)
    if not campaign:
        return out
    c_min, c_max = campaign.get("min_duration"), campaign.get("max_duration")
    lo, hi = int(out.get("min_duration", 20)), int(out.get("max_duration", 60))
    if c_min is not None:
        lo = max(lo, c_min)
    if c_max is not None:
        hi = min(hi, c_max)
    if lo > hi:  # user range does not intersect the campaign range: use the campaign's
        lo = c_min if c_min is not None else lo
        hi = c_max if c_max is not None else max(lo, hi)
    out["min_duration"], out["max_duration"] = lo, hi
    if not (out.get("topic_focus") or "").strip() and campaign.get("niche"):
        out["topic_focus"] = campaign["niche"]
    return out


def campaign_snapshot(campaign: Dict[str, Any]) -> Dict[str, Any]:
    """Requirements as they were when the job ran (history survives later campaign edits)."""
    keys = (
        "id", "name", "provider", "allowed_platforms", "min_duration", "max_duration",
        "required_hashtags", "required_caption_text", "required_branding", "content_restrictions",
        "submission_deadline_minutes", "cpm", "description", "niche", "target_audience",
        "preferred_style", "required_hook",
    )
    return {k: campaign.get(k) for k in keys}


def analysis_context(campaign: Optional[Dict[str, Any]]) -> str:
    """Render campaign context for the AI analyzer prompt ('' when no campaign)."""
    if not campaign:
        return ""
    lines = []
    labels = [
        ("description", "Campaign description"),
        ("niche", "Campaign niche"),
        ("target_audience", "Target audience"),
        ("content_restrictions", "Content restrictions (clips must NOT violate these)"),
        ("preferred_style", "Preferred clip style"),
        ("required_hook", "Required opening hook"),
        ("required_branding", "Required branding"),
    ]
    for key, label in labels:
        if campaign.get(key):
            lines.append(f"- {label}: {campaign[key]}")
    if campaign.get("min_duration") or campaign.get("max_duration"):
        lines.append(f"- Required duration: {campaign.get('min_duration') or 'any'}–{campaign.get('max_duration') or 'any'} seconds")
    if campaign.get("allowed_platforms"):
        lines.append(f"- Target platforms: {', '.join(campaign['allowed_platforms'])}")
    if campaign.get("required_hashtags"):
        lines.append(f"- Required hashtags in captions: {' '.join(campaign['required_hashtags'])}")
    if campaign.get("required_caption_text"):
        lines.append(f"- Required caption wording: {campaign['required_caption_text']}")
    return "\n".join(lines)
