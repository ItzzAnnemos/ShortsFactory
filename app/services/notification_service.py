"""In-app notifications / activity feed.

Event notifications (clips ready, post scheduled, post published, submission rejected)
are emitted by the services that cause them. Time-based ones (deadline approaching,
overdue, budget running low) are derived by ``refresh()`` from local data whenever the
feed is read, so deadline tracking keeps working even if Buffer is unavailable.
Every notification has a dedupe key, so refreshing never creates duplicates.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from app.db import Database, get_db
from app.repositories.notification_repository import NotificationRepository
from app.timeutil import now_iso

BUDGET_LOW_FRACTION = 0.8


class NotificationService:
    def __init__(self, db: Optional[Database] = None) -> None:
        self.db = db or get_db()
        self.repo = NotificationRepository(self.db)

    def emit(self, kind: str, title: str, body: str = "", severity: str = "info",
             link_type: Optional[str] = None, link_id: Optional[str] = None,
             dedupe_key: Optional[str] = None) -> bool:
        return self.repo.insert_unique({
            "kind": kind, "severity": severity, "title": title[:300], "body": (body or "")[:2000],
            "link_type": link_type, "link_id": link_id, "dedupe_key": dedupe_key, "created_at": now_iso(),
        })

    def refresh(self, now: Optional[datetime] = None) -> None:
        from app.services.earnings_service import EarningsService
        from app.services.submission_service import SubmissionService

        for sub in SubmissionService(self.db).list(now=now):
            label = sub.get("clip_title") or sub["id"]
            if sub["status"] == "pending" and sub["deadline_state"] == "approaching":
                mins = max(0, (sub["seconds_remaining"] or 0) // 60)
                self.emit("deadline_approaching", f"Submission due in {mins} min", f"{label} on {sub['platform']}",
                          "warning", "submission", sub["id"], f"deadline_approaching:{sub['id']}:{sub['published_at']}")
            elif sub["status"] == "pending" and sub["deadline_state"] == "overdue":
                self.emit("deadline_overdue", "Submission overdue", f"{label} on {sub['platform']}",
                          "danger", "submission", sub["id"], f"deadline_overdue:{sub['id']}:{sub['published_at']}")
            elif sub["status"] == "pending" and sub["deadline_state"] == "awaiting_publication_time" and sub.get("published_url"):
                self.emit("confirm_publication_time", "Confirm publication time",
                          f"{label}: the deadline cannot start until the real publication time is confirmed.",
                          "warning", "submission", sub["id"], f"confirm_published_at:{sub['id']}")

        for summary in EarningsService(self.db).campaign_summaries():
            budget = summary.get("max_budget")
            used = summary.get("budget_used")
            if budget and used is not None and used >= budget * BUDGET_LOW_FRACTION:
                pct = int(used / budget * 100)
                self.emit("budget_low", f"Campaign budget {pct}% used", summary["name"], "warning",
                          "campaign", summary["campaign_id"], f"budget_low:{summary['campaign_id']}:{pct // 10}")

    def feed(self, unread_only: bool = False, limit: int = 100, now: Optional[datetime] = None) -> Dict[str, Any]:
        self.refresh(now)
        return {"notifications": self.repo.list(unread_only=unread_only, limit=limit), "unread": self.repo.unread_count()}

    def mark_read(self, notification_id: Optional[int] = None) -> int:
        return self.repo.mark_read(now_iso(), notification_id)

    def tasks(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Open to-dos: clips awaiting review and submissions needing action, most urgent first."""
        from app import job_store
        from app.services.submission_service import SubmissionService

        tasks: List[Dict[str, Any]] = []
        for sub in SubmissionService(self.db).list(now=now):
            if sub["status"] != "pending":
                continue
            state = sub["deadline_state"]
            if state == "awaiting_publication_time":
                action = "Confirm the public URL and actual publication time"
            else:
                action = "Submit the post URL to the campaign and mark it submitted"
            priority = {"overdue": 0, "approaching": 1, "awaiting_publication_time": 2, "open": 3}.get(state, 4)
            tasks.append({"type": "submission", "id": sub["id"], "priority": priority, "action": action,
                          "title": sub.get("clip_title") or sub["id"], "platform": sub["platform"],
                          "deadline_at": sub["deadline_at"], "seconds_remaining": sub["seconds_remaining"],
                          "deadline_state": state, "campaign_name": sub.get("campaign_name")})
        for job in job_store.iter_jobs(limit=50):
            pending = [c for c in job.get("clips") or [] if c.get("status") in ("generated", "in_review") and c.get("render_status") == "ready"]
            if pending and job.get("status") == "completed":
                tasks.append({"type": "review", "id": job["job_id"], "priority": 5,
                              "action": f"Review {len(pending)} clip(s)",
                              "title": (job.get("video_meta") or {}).get("title") or job["youtube_url"]})
        tasks.sort(key=lambda t: (t["priority"], t.get("seconds_remaining") if t.get("seconds_remaining") is not None else 10**9))
        return tasks
