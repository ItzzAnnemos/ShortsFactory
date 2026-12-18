from __future__ import annotations

import sqlite3
from typing import Any, Dict, List

from app.db import Database


class AnalyticsRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def insert_snapshot(conn: sqlite3.Connection, values: Dict[str, Any]) -> None:
        conn.execute(
            f"INSERT INTO analytics_snapshots ({', '.join(values)}) VALUES ({', '.join(':' + k for k in values)})", values
        )

    def snapshots(self, submission_id: str) -> List[Dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT * FROM analytics_snapshots WHERE submission_id = ? ORDER BY id", (submission_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    def publication_counts(self) -> Dict[str, Dict[str, int]]:
        """{campaign_id: {status: count}} for publications."""
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT campaign_id, status, COUNT(*) AS n FROM publications GROUP BY campaign_id, status"
            ).fetchall()
        out: Dict[str, Dict[str, int]] = {}
        for r in rows:
            out.setdefault(r["campaign_id"] or "", {})[r["status"]] = r["n"]
        return out
