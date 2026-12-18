from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.db import Database


class NotificationRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def insert_unique(self, values: Dict[str, Any]) -> bool:
        """Insert unless a notification with the same dedupe_key exists. Returns True if inserted."""
        cols = ", ".join(values)
        marks = ", ".join(f":{k}" for k in values)
        with self.db.transaction() as conn:
            cur = conn.execute(f"INSERT OR IGNORE INTO notifications ({cols}) VALUES ({marks})", values)
            return cur.rowcount > 0

    def list(self, unread_only: bool = False, limit: int = 100) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM notifications"
        if unread_only:
            sql += " WHERE read_at IS NULL"
        sql += " ORDER BY id DESC LIMIT ?"
        with self.db.read() as conn:
            return [dict(r) for r in conn.execute(sql, (limit,)).fetchall()]

    def unread_count(self) -> int:
        with self.db.read() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM notifications WHERE read_at IS NULL").fetchone()[0])

    def mark_read(self, at: str, notification_id: Optional[int] = None) -> int:
        with self.db.transaction() as conn:
            if notification_id is None:
                cur = conn.execute("UPDATE notifications SET read_at = ? WHERE read_at IS NULL", (at,))
            else:
                cur = conn.execute("UPDATE notifications SET read_at = ? WHERE id = ? AND read_at IS NULL", (at, notification_id))
            return cur.rowcount
