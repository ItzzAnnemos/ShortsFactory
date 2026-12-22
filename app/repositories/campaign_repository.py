from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional

from app.db import Database

JSON_COLUMNS = ("sources", "allowed_platforms", "required_hashtags")
COLUMNS = (
    "id", "name", "provider", "campaign_url", "status", "sources", "allowed_platforms",
    "min_duration", "max_duration", "required_hashtags", "required_caption_text",
    "required_branding", "content_restrictions", "max_submissions", "submission_deadline_minutes",
    "cpm", "max_budget", "fee_percentage", "description", "niche", "target_audience",
    "preferred_style", "required_hook", "notes", "created_at", "updated_at", "archived_at",
    "budget_remaining", "budget_remaining_updated_at", "overlay", "any_source",
)


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    for col in JSON_COLUMNS:
        d[col] = json.loads(d.get(col) or "[]")
    d["overlay"] = json.loads(d["overlay"]) if d["overlay"] else None
    d["any_source"] = bool(d["any_source"])
    return d


def _to_db(values: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in values.items():
        if k not in COLUMNS:
            continue
        out[k] = json.dumps(v if v is not None else []) if k in JSON_COLUMNS else json.dumps(v) if k == "overlay" and v else v
    return out


class CampaignRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def insert(self, values: Dict[str, Any]) -> None:
        data = _to_db(values)
        cols = ", ".join(data)
        marks = ", ".join(f":{c}" for c in data)
        with self.db.transaction() as conn:
            conn.execute(f"INSERT INTO campaigns ({cols}) VALUES ({marks})", data)

    def update(self, campaign_id: str, values: Dict[str, Any]) -> None:
        data = _to_db(values)
        if not data:
            return
        assignments = ", ".join(f"{c} = :{c}" for c in data)
        with self.db.transaction() as conn:
            conn.execute(f"UPDATE campaigns SET {assignments} WHERE id = :_id", {**data, "_id": campaign_id})

    def get(self, campaign_id: str) -> Optional[Dict[str, Any]]:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
        return _row_to_dict(row) if row else None

    def list(self, include_archived: bool = False) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM campaigns"
        if not include_archived:
            sql += " WHERE status <> 'archived'"
        sql += " ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'draft' THEN 1 WHEN 'paused' THEN 2 ELSE 3 END, updated_at DESC"
        with self.db.read() as conn:
            return [_row_to_dict(r) for r in conn.execute(sql).fetchall()]
