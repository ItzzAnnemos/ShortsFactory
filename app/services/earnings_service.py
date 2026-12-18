"""Earnings & campaign performance.

Definitions (kept separate on purpose):
- total views     — all views a post received (never used for earnings)
- eligible views  — views the campaign counts (e.g. after its rules), for non-rejected submissions
- approved views  — views the campaign has approved, for approved submissions
- estimated gross — eligible views / 1000 × advertised CPM
- approved gross  — approved views / 1000 × advertised CPM (still an estimate until paid)
- net             — gross × (1 − fee %)
- confirmed       — amounts the user entered as actually confirmed/paid; never computed
- actual CPM      — confirmed earnings / approved views × 1000
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, model_validator
from pydantic import ValidationError as PydanticValidationError

from app import job_store
from app.db import Database, get_db
from app.errors import ConflictError, NotFoundError, ValidationError
from app.job_store import ClipStatus
from app.repositories.analytics_repository import AnalyticsRepository
from app.repositories.submission_repository import SubmissionRepository
from app.services.campaign_service import CampaignService
from app.timeutil import now_iso


def gross_earnings(views: Optional[int], cpm: Optional[float]) -> Optional[float]:
    if views is None or cpm is None:
        return None
    if views < 0 or cpm < 0:
        raise ValidationError("Views and CPM must not be negative.")
    return round(views / 1000.0 * cpm, 2)


def net_earnings(gross: Optional[float], fee_percentage: Optional[float]) -> Optional[float]:
    if gross is None:
        return None
    fee = fee_percentage or 0.0
    if not 0 <= fee <= 100:
        raise ValidationError("Fee percentage must be between 0 and 100.")
    return round(gross * (1 - fee / 100.0), 2)


def actual_cpm(confirmed: Optional[float], approved_views: Optional[int]) -> Optional[float]:
    if not confirmed or not approved_views:
        return None
    return round(confirmed / approved_views * 1000.0, 4)


class MetricsRecord(BaseModel):
    submission_id: str
    views_total: Optional[int] = Field(default=None, ge=0)
    views_eligible: Optional[int] = Field(default=None, ge=0)
    views_approved: Optional[int] = Field(default=None, ge=0)
    confirmed_earnings: Optional[float] = Field(default=None, ge=0)
    note: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def _consistent(self) -> "MetricsRecord":
        t, e, a = self.views_total, self.views_eligible, self.views_approved
        if t is not None and e is not None and e > t:
            raise ValueError("Eligible views cannot exceed total views.")
        if e is not None and a is not None and a > e:
            raise ValueError("Approved views cannot exceed eligible views.")
        if t is not None and a is not None and a > t:
            raise ValueError("Approved views cannot exceed total views.")
        return self


class EarningsService:
    def __init__(self, db: Optional[Database] = None) -> None:
        self.db = db or get_db()
        self.subs = SubmissionRepository(self.db)
        self.analytics = AnalyticsRepository(self.db)
        self.campaigns = CampaignService(self.db)

    def record_metrics(self, req: MetricsRecord) -> Dict[str, Any]:
        now = now_iso()
        with self.db.transaction() as conn:
            sub = self.subs.get_in(conn, req.submission_id)
            if not sub:
                raise NotFoundError("Submission not found")
            merged = {k: getattr(req, k) if getattr(req, k) is not None else sub.get(k)
                      for k in ("views_total", "views_eligible", "views_approved", "confirmed_earnings")}
            try:  # re-validate the merged values against what is already stored
                MetricsRecord(submission_id=req.submission_id, **merged)
            except PydanticValidationError as exc:
                raise ValidationError("; ".join(e["msg"].replace("Value error, ", "") for e in exc.errors()))
            if sub["status"] == "rejected" and ((merged["views_eligible"] or 0) > 0 or (merged["views_approved"] or 0) > 0):
                raise ConflictError("A rejected submission has no eligible or approved views.")
            if (merged["views_approved"] or 0) > 0 and sub["status"] != "approved":
                raise ConflictError("Approved views can only be recorded once the submission is approved.")
            if req.confirmed_earnings is not None and sub["status"] not in ("submitted", "approved"):
                raise ConflictError("Confirmed earnings can only be recorded for submitted/approved submissions.")
            self.analytics.insert_snapshot(conn, {
                "submission_id": req.submission_id, "recorded_at": now, "views_total": req.views_total,
                "views_eligible": req.views_eligible, "views_approved": req.views_approved,
                "confirmed_earnings": req.confirmed_earnings, "note": req.note or None,
            })
            self.subs.update(conn, req.submission_id, {**merged, "metrics_updated_at": now, "updated_at": now})
        from app.services.submission_service import SubmissionService

        out = SubmissionService(self.db).get(req.submission_id)
        out["snapshots"] = self.analytics.snapshots(req.submission_id)
        return out

    # ---- dashboards ---------------------------------------------------------------
    def campaign_summary(self, campaign_id: str) -> Dict[str, Any]:
        campaign = self.campaigns.get(campaign_id)
        return self._summarize(campaign, self._clip_counts().get(campaign_id, {}),
                               self.analytics.publication_counts().get(campaign_id, {}))

    def campaign_summaries(self, include_archived: bool = True) -> List[Dict[str, Any]]:
        clip_counts = self._clip_counts()
        pub_counts = self.analytics.publication_counts()
        return [self._summarize(c, clip_counts.get(c["id"], {}), pub_counts.get(c["id"], {}))
                for c in self.campaigns.list(include_archived=include_archived)]

    def overview(self) -> Dict[str, Any]:
        summaries = self.campaign_summaries()
        keys = ("clips_generated", "clips_approved", "posts_published", "submissions_total", "submissions_submitted",
                "submissions_approved", "submissions_rejected", "views_total", "views_eligible", "views_approved")
        money = ("estimated_gross", "estimated_net", "approved_gross", "approved_net", "confirmed_earnings")
        totals: Dict[str, Any] = {k: sum(s[k] for s in summaries) for k in keys}
        for k in money:
            vals = [s[k] for s in summaries if s[k] is not None]
            totals[k] = round(sum(vals), 2) if vals else None
        totals["actual_cpm"] = actual_cpm(totals["confirmed_earnings"], totals["views_approved"])
        return {"totals": totals, "campaigns": summaries}

    def _clip_counts(self) -> Dict[str, Dict[str, int]]:
        counts: Dict[str, Dict[str, int]] = {}
        for job in job_store.iter_jobs():
            cid = job.get("campaign_id")
            if not cid:
                continue
            c = counts.setdefault(cid, {"generated": 0, "approved": 0})
            for clip in job.get("clips") or []:
                c["generated"] += 1
                if clip.get("status") in ClipStatus.PUBLISHABLE:
                    c["approved"] += 1
        return counts

    def _summarize(self, campaign: Dict[str, Any], clips: Dict[str, int], pubs: Dict[str, int]) -> Dict[str, Any]:
        subs = self.subs.list(campaign_id=campaign["id"])
        non_rejected = [s for s in subs if s["status"] != "rejected"]
        approved = [s for s in subs if s["status"] == "approved"]
        views_total = sum(s["views_total"] or 0 for s in subs)
        views_eligible = sum(s["views_eligible"] or 0 for s in non_rejected)
        views_approved = sum(s["views_approved"] or 0 for s in approved)
        confirmed_vals = [s["confirmed_earnings"] for s in subs if s["confirmed_earnings"] is not None]
        confirmed = round(sum(confirmed_vals), 2) if confirmed_vals else None
        cpm, fee = campaign.get("cpm"), campaign.get("fee_percentage")
        est_gross = gross_earnings(views_eligible, cpm)
        appr_gross = gross_earnings(views_approved, cpm)
        published_manual = sum(1 for s in subs if s["published_at"] and not s["publication_id"])
        budget, remaining = campaign.get("max_budget"), campaign.get("budget_remaining")
        return {
            "campaign_id": campaign["id"],
            "name": campaign["name"],
            "status": campaign["status"],
            "clips_generated": clips.get("generated", 0),
            "clips_approved": clips.get("approved", 0),
            "posts_published": pubs.get("published", 0) + published_manual,
            "posts_scheduled": pubs.get("queued", 0) + pubs.get("scheduled", 0),
            "submissions_total": len(subs),
            "submissions_submitted": sum(1 for s in subs if s["status"] in ("submitted", "approved", "rejected")),
            "submissions_approved": len(approved),
            "submissions_rejected": sum(1 for s in subs if s["status"] == "rejected"),
            "submissions_pending": sum(1 for s in subs if s["status"] == "pending"),
            "views_total": views_total,
            "views_eligible": views_eligible,
            "views_approved": views_approved,
            "advertised_cpm": cpm,
            "fee_percentage": fee,
            "estimated_gross": est_gross,
            "estimated_net": net_earnings(est_gross, fee),
            "approved_gross": appr_gross,
            "approved_net": net_earnings(appr_gross, fee),
            "confirmed_earnings": confirmed,
            "actual_cpm": actual_cpm(confirmed, views_approved),
            "max_budget": budget,
            "budget_remaining": remaining,
            "budget_remaining_updated_at": campaign.get("budget_remaining_updated_at"),
            "budget_used": round(budget - remaining, 2) if budget is not None and remaining is not None else None,
            "max_submissions": campaign.get("max_submissions"),
        }
