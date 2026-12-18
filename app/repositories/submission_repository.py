from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Optional

from app.db import Database

COLUMNS = (
    "id", "campaign_id", "job_id", "clip_index", "publication_id", "platform", "social_account",
    "buffer_post_id", "published_url", "published_at", "published_at_source", "deadline_minutes",
    "submitted_at", "submission_url", "status", "rejection_reason", "notes", "views_total",
    "views_eligible", "views_approved", "confirmed_earnings", "metrics_updated_at", "created_at", "updated_at",
)


class SubmissionRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def insert(conn: sqlite3.Connection, values: Dict[str, Any]) -> None:
        data = {k: v for k, v in values.items() if k in COLUMNS}
        conn.execute(
            f"INSERT INTO submissions ({', '.join(data)}) VALUES ({', '.join(':' + k for k in data)})", data
        )

    @staticmethod
    def update(conn: sqlite3.Connection, submission_id: str, values: Dict[str, Any]) -> None:
        data = {k: v for k, v in values.items() if k in COLUMNS and k != "id"}
        if data:
            sets = ", ".join(f"{k} = :{k}" for k in data)
            conn.execute(f"UPDATE submissions SET {sets} WHERE id = :_id", {**data, "_id": submission_id})

    @staticmethod
    def add_event(conn: sqlite3.Connection, submission_id: str, at: str, event: str,
                  from_status: Optional[str] = None, to_status: Optional[str] = None, detail: str = "") -> None:
        conn.execute(
            "INSERT INTO submission_events (submission_id, at, event, from_status, to_status, detail) VALUES (?, ?, ?, ?, ?, ?)",
            (submission_id, at, event, from_status, to_status, detail),
        )

    @staticmethod
    def get_in(conn: sqlite3.Connection, submission_id: str) -> Optional[Dict[str, Any]]:
        row = conn.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
        return dict(row) if row else None

    def get(self, submission_id: str) -> Optional[Dict[str, Any]]:
        with self.db.read() as conn:
            return self.get_in(conn, submission_id)

    def find_by_publication(self, publication_id: str) -> Optional[Dict[str, Any]]:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM submissions WHERE publication_id = ?", (publication_id,)).fetchone()
        return dict(row) if row else None

    def list(self, campaign_id: Optional[str] = None, status: Optional[str] = None,
             job_id: Optional[str] = None) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM submissions WHERE 1=1", []
        if campaign_id:
            sql += " AND campaign_id = ?"
            args.append(campaign_id)
        if status:
            sql += " AND status = ?"
            args.append(status)
        if job_id:
            sql += " AND job_id = ?"
            args.append(job_id)
        sql += " ORDER BY created_at DESC"
        with self.db.read() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def count_for_campaign(self, conn: sqlite3.Connection, campaign_id: str) -> int:
        return int(conn.execute("SELECT COUNT(*) FROM submissions WHERE campaign_id = ?", (campaign_id,)).fetchone()[0])

    def events(self, submission_id: str) -> List[Dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT at, event, from_status, to_status, detail FROM submission_events WHERE submission_id = ? ORDER BY id",
                (submission_id,),
            ).fetchall()
        return [dict(r) for r in rows]
