from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional

from app.db import Database

COLUMNS = (
    "id", "job_id", "clip_index", "campaign_id", "platform", "channel_id", "channel_name", "caption", "title",
    "tags", "mode", "scheduled_at", "status", "buffer_post_id", "buffer_status", "published_at",
    "published_url", "published_source", "error", "created_at", "updated_at",
)


def _out(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["tags"] = json.loads(d.get("tags") or "[]")
    return d


def _in(values: Dict[str, Any]) -> Dict[str, Any]:
    data = {k: v for k, v in values.items() if k in COLUMNS}
    if "tags" in data:
        data["tags"] = json.dumps(data["tags"] or [])
    return data


class PublicationRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def insert(self, values: Dict[str, Any]) -> None:
        """Raises sqlite3.IntegrityError if a live publication for this clip+channel exists."""
        data = _in(values)
        with self.db.transaction() as conn:
            conn.execute(f"INSERT INTO publications ({', '.join(data)}) VALUES ({', '.join(':' + k for k in data)})", data)

    def update(self, pub_id: str, values: Dict[str, Any]) -> None:
        data = _in({k: v for k, v in values.items() if k != "id"})
        if not data:
            return
        with self.db.transaction() as conn:
            conn.execute(f"UPDATE publications SET {', '.join(f'{k} = :{k}' for k in data)} WHERE id = :_id", {**data, "_id": pub_id})

    def get(self, pub_id: str) -> Optional[Dict[str, Any]]:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM publications WHERE id = ?", (pub_id,)).fetchone()
        return _out(row) if row else None

    def find_active(self, job_id: str, clip_index: int, channel_id: str) -> Optional[Dict[str, Any]]:
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT * FROM publications WHERE job_id = ? AND clip_index = ? AND channel_id = ? AND status <> 'failed'",
                (job_id, clip_index, channel_id),
            ).fetchone()
        return _out(row) if row else None

    def list(self, job_id: Optional[str] = None, clip_index: Optional[int] = None,
             campaign_id: Optional[str] = None, status: Optional[str] = None) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM publications WHERE 1=1", []
        for col, val in (("job_id", job_id), ("clip_index", clip_index), ("campaign_id", campaign_id), ("status", status)):
            if val is not None and val != "":
                sql += f" AND {col} = ?"
                args.append(val)
        sql += " ORDER BY created_at DESC"
        with self.db.read() as conn:
            return [_out(r) for r in conn.execute(sql, args).fetchall()]
