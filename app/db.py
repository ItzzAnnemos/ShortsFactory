"""SQLite persistence for structured records (campaigns, publications, submissions, ...).

Rendered videos/thumbnails stay on disk and clipping jobs stay in data/jobs/*.json.
Schema changes are applied through numbered migrations tracked with PRAGMA user_version,
so upgrading never drops existing data.
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

MIGRATIONS: List[Tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE campaigns (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            provider TEXT NOT NULL DEFAULT 'contentrewards',
            campaign_url TEXT,
            status TEXT NOT NULL DEFAULT 'draft',
            sources TEXT NOT NULL DEFAULT '[]',
            allowed_platforms TEXT NOT NULL DEFAULT '[]',
            min_duration INTEGER,
            max_duration INTEGER,
            required_hashtags TEXT NOT NULL DEFAULT '[]',
            required_caption_text TEXT,
            required_branding TEXT,
            content_restrictions TEXT,
            max_submissions INTEGER,
            submission_deadline_minutes INTEGER,
            cpm REAL,
            max_budget REAL,
            fee_percentage REAL,
            description TEXT,
            niche TEXT,
            target_audience TEXT,
            preferred_style TEXT,
            required_hook TEXT,
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            archived_at TEXT
        );

        CREATE TABLE publications (
            id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            clip_index INTEGER NOT NULL,
            campaign_id TEXT REFERENCES campaigns(id),
            platform TEXT NOT NULL,
            channel_id TEXT NOT NULL,
            channel_name TEXT,
            caption TEXT,
            title TEXT,
            tags TEXT NOT NULL DEFAULT '[]',
            mode TEXT,
            scheduled_at TEXT,
            status TEXT NOT NULL,
            buffer_post_id TEXT,
            buffer_status TEXT,
            published_at TEXT,
            published_url TEXT,
            published_source TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        -- At most one live (non-failed) post per clip per channel: blocks double clicks/retries.
        CREATE UNIQUE INDEX ux_publications_active
            ON publications(job_id, clip_index, channel_id) WHERE status <> 'failed';
        CREATE INDEX ix_publications_job ON publications(job_id, clip_index);

        CREATE TABLE submissions (
            id TEXT PRIMARY KEY,
            campaign_id TEXT NOT NULL REFERENCES campaigns(id),
            job_id TEXT NOT NULL,
            clip_index INTEGER NOT NULL,
            publication_id TEXT REFERENCES publications(id),
            platform TEXT NOT NULL,
            social_account TEXT NOT NULL DEFAULT '',
            buffer_post_id TEXT,
            published_url TEXT,
            published_at TEXT,
            published_at_source TEXT,
            deadline_minutes INTEGER,
            submitted_at TEXT,
            submission_url TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            rejection_reason TEXT,
            notes TEXT,
            views_total INTEGER,
            views_eligible INTEGER,
            views_approved INTEGER,
            confirmed_earnings REAL,
            metrics_updated_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (campaign_id, job_id, clip_index, platform, social_account)
        );
        CREATE INDEX ix_submissions_campaign ON submissions(campaign_id);

        CREATE TABLE submission_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            submission_id TEXT NOT NULL REFERENCES submissions(id),
            at TEXT NOT NULL,
            event TEXT NOT NULL,
            from_status TEXT,
            to_status TEXT,
            detail TEXT
        );

        CREATE TABLE analytics_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            submission_id TEXT NOT NULL REFERENCES submissions(id),
            recorded_at TEXT NOT NULL,
            views_total INTEGER,
            views_eligible INTEGER,
            views_approved INTEGER,
            confirmed_earnings REAL,
            note TEXT
        );

        CREATE TABLE notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'info',
            title TEXT NOT NULL,
            body TEXT,
            link_type TEXT,
            link_id TEXT,
            dedupe_key TEXT UNIQUE,
            created_at TEXT NOT NULL,
            read_at TEXT
        );
        """,
    ),
    (
        2,
        """
        -- Campaign budgets are shared by all clippers, so the remaining amount is reported manually.
        ALTER TABLE campaigns ADD COLUMN budget_remaining REAL;
        ALTER TABLE campaigns ADD COLUMN budget_remaining_updated_at TEXT;
        """,
    ),
    (
        3,
        """
        -- Branding picture on every clip: {"image", "position", "size"} as JSON.
        ALTER TABLE campaigns ADD COLUMN overlay TEXT;
        -- Content pools: the campaign rules allow any video.
        ALTER TABLE campaigns ADD COLUMN any_source INTEGER NOT NULL DEFAULT 0;
        """,
    ),
]


class Database:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    def _connect(self) -> sqlite3.Connection:
        # isolation_level=None: we issue BEGIN IMMEDIATE ourselves so write transactions serialize.
        conn = sqlite3.connect(str(self.path), timeout=15, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """A write transaction. Commits on success, rolls back on any exception."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def schema_version(self) -> int:
        with self.read() as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> None:
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            current = int(conn.execute("PRAGMA user_version").fetchone()[0])
            for version, sql in MIGRATIONS:
                if version <= current:
                    continue
                # executescript commits implicitly; wrap each migration in its own transaction.
                conn.executescript(f"BEGIN IMMEDIATE;\n{sql}\nPRAGMA user_version = {int(version)};\nCOMMIT;")
        finally:
            conn.close()


_db: Optional[Database] = None
_db_lock = threading.Lock()


def get_db() -> Database:
    global _db
    with _db_lock:
        if _db is None:
            from app.config import DB_FILE

            _db = Database(DB_FILE)
        return _db


def set_db(db: Optional[Database]) -> None:
    """Swap the process-wide database (used by tests)."""
    global _db
    with _db_lock:
        _db = db
