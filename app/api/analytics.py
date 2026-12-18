from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter

from app.services.earnings_service import EarningsService, MetricsRecord
from app.services.notification_service import NotificationService

router = APIRouter(prefix="/api", tags=["analytics", "notifications"])


@router.get("/analytics/overview")
def analytics_overview() -> Dict[str, Any]:
    return EarningsService().overview()


@router.get("/analytics/campaigns/{campaign_id}")
def campaign_analytics(campaign_id: str) -> Dict[str, Any]:
    return EarningsService().campaign_summary(campaign_id)


@router.post("/analytics/records")
def record_metrics(req: MetricsRecord) -> Dict[str, Any]:
    return EarningsService().record_metrics(req)


@router.get("/notifications")
def notifications(unread_only: bool = False, limit: int = 100) -> Dict[str, Any]:
    return NotificationService().feed(unread_only=unread_only, limit=max(1, min(limit, 500)))


@router.post("/notifications/read")
def mark_all_read() -> Dict[str, Any]:
    return {"updated": NotificationService().mark_read()}


@router.post("/notifications/{notification_id}/read")
def mark_read(notification_id: int) -> Dict[str, Any]:
    return {"updated": NotificationService().mark_read(notification_id)}


@router.get("/tasks")
def tasks() -> Dict[str, Any]:
    return {"tasks": NotificationService().tasks()}
