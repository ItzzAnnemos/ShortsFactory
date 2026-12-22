"""JSON-file job store (data/jobs/<job_id>.json).

Jobs remain JSON files so existing job history stays readable. All writes go
through a per-job lock and an atomic rename, and mutations use
``update_job(job_id, fn)`` (read-modify-write under the lock) so a background
render and a user edit can no longer overwrite each other's changes.

Older jobs lack the review/campaign fields; ``normalize_job`` fills defaults on
read without rewriting the file.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, TypeVar

from app import config
from app.errors import NotFoundError, ValidationError

T = TypeVar("T")

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
_locks: Dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


class ClipStatus:
    GENERATED = "generated"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    SCHEDULED = "scheduled"
    PUBLISHED = "published"
    SUBMISSION_REQUIRED = "submission_required"
    SUBMITTED = "submitted"
    VERIFIED = "verified"
    REJECTED = "rejected"
    FAILED = "failed"

    # Forward lifecycle order; REJECTED/FAILED are side states.
    ORDER = [GENERATED, IN_REVIEW, APPROVED, SCHEDULED, PUBLISHED, SUBMISSION_REQUIRED, SUBMITTED, VERIFIED]
    ALL = ORDER + [REJECTED, FAILED]
    PUBLISHABLE = {APPROVED, SCHEDULED, PUBLISHED, SUBMISSION_REQUIRED, SUBMITTED, VERIFIED}

    @classmethod
    def rank(cls, status: str) -> int:
        return cls.ORDER.index(status) if status in cls.ORDER else -1


def validate_job_id(job_id: str) -> str:
    if not isinstance(job_id, str) or not _JOB_ID_RE.match(job_id):
        raise ValidationError("Invalid job ID")
    return job_id


def job_path(job_id: str) -> Path:
    return config.JOBS_DIR / f"{validate_job_id(job_id)}.json"


def job_lock(job_id: str) -> threading.RLock:
    with _locks_guard:
        lock = _locks.get(job_id)
        if lock is None:
            lock = _locks[job_id] = threading.RLock()
        return lock


def normalize_clip(clip: Dict[str, Any]) -> Dict[str, Any]:
    clip.setdefault("status", ClipStatus.GENERATED)
    clip.setdefault("notes", "")
    clip.setdefault("platform_captions", {})
    clip.setdefault("compliance_warnings", [])
    clip.setdefault("quality_flags", [])
    clip.setdefault("campaign_scores", {})
    clip.setdefault("campaign_suitability_score", None)
    clip.setdefault("compliance_status", "not_evaluated")
    clip.setdefault("render_status", "ready")
    clip.setdefault("render_error", None)
    clip.setdefault("framing", None)
    clip.setdefault("burn_captions", None)
    clip.setdefault("edit", {})  # on-screen headline, emphasis words, emoji and music mood
    clip.setdefault("music", True)
    clip.setdefault("buffer_assets", {})  # Buffer organization id -> uploaded asset id
    clip.setdefault("published_posts", [])
    clip.setdefault("review_history", [])
    return clip


def mark_clip_rendered(clip: Dict[str, Any]) -> None:
    clip["render_status"] = "ready"
    clip["render_error"] = None
    version = time.time_ns() // 1_000_000  # a new address, so the browser does not keep playing an older video
    for key in ("video_url", "thumbnail_url"):
        clip[key] = f"{clip[key].split('?')[0]}?v={version}"


def normalize_job(job: Dict[str, Any]) -> Dict[str, Any]:
    job.setdefault("campaign_id", None)
    job.setdefault("campaign_snapshot", None)
    job.setdefault("source_check", None)
    job.setdefault("analysis_result", None)
    job.setdefault("completed_steps", [])
    opts = job.get("options") or {}
    for clip in job.get("clips") or []:
        normalize_clip(clip)
        if clip.get("framing") is None:
            clip["framing"] = opts.get("framing", "crop")
        if clip.get("burn_captions") is None:
            clip["burn_captions"] = bool(opts.get("burn_captions", True))
    return job


def _read(job_id: str) -> Dict[str, Any]:
    path = job_path(job_id)
    if not path.exists():
        raise NotFoundError("Job not found")
    return normalize_job(json.loads(path.read_text(encoding="utf-8")))


def _write(job: Dict[str, Any]) -> None:
    path = job_path(job["job_id"])
    tmp = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(job, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_job(job_id: str) -> Dict[str, Any]:
    with job_lock(job_id):
        return _read(job_id)


def job_exists(job_id: str) -> bool:
    try:
        return job_path(job_id).exists()
    except ValidationError:
        return False


def create_job(job: Dict[str, Any]) -> Dict[str, Any]:
    with job_lock(job["job_id"]):
        normalize_job(job)
        _write(job)
        return job


def update_job(job_id: str, fn: Callable[[Dict[str, Any]], T]) -> T:
    """Apply ``fn`` to the freshest copy of the job under its lock and persist the result.

    Returns whatever ``fn`` returns. If ``fn`` raises, nothing is written.
    """
    with job_lock(job_id):
        job = _read(job_id)
        result = fn(job)
        _write(job)
        return result


def get_clip(job: Dict[str, Any], clip_index: int) -> Dict[str, Any]:
    clips = job.get("clips") or []
    if not isinstance(clip_index, int) or clip_index < 0 or clip_index >= len(clips):
        raise NotFoundError("Clip not found")
    return clips[clip_index]


def iter_jobs(limit: Optional[int] = None) -> Iterator[Dict[str, Any]]:
    """Yield jobs newest-first (by file mtime), skipping unreadable files."""
    paths: List[Path] = sorted(config.JOBS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if limit is not None:
        paths = paths[:limit]
    for p in paths:
        try:
            job = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(job, dict) and job.get("job_id"):
                yield normalize_job(job)
        except Exception:
            continue


def recover_interrupted_jobs() -> List[str]:
    """Mark jobs left 'queued'/'running' by a previous process as failed so they can be retried."""
    recovered: List[str] = []
    for job in list(iter_jobs()):
        if job.get("status") in ("queued", "running"):
            def _mark(j: Dict[str, Any]) -> None:
                if j.get("status") in ("queued", "running"):
                    j["status"] = "failed"
                    j["step"] = "Interrupted (app restarted). Use Retry to resume."
                    j["error"] = "Processing was interrupted before it finished."
            update_job(job["job_id"], _mark)
            recovered.append(job["job_id"])
        for pos, clip in enumerate(job.get("clips") or []):
            if clip.get("render_status") == "rendering":
                def _fix(j: Dict[str, Any], idx: int = pos) -> None:
                    c = get_clip(j, idx)
                    if c.get("render_status") == "rendering":
                        c["render_status"] = "failed"
                        c["render_error"] = "Re-render was interrupted (app restarted)."
                update_job(job["job_id"], _fix)
    return recovered
