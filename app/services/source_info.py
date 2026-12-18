"""Source video preview (duration / size warning) and human-readable download progress."""
from __future__ import annotations

from typing import Any, Dict, Optional

from app.video_processor import DownloadProgress, fetch_video_metadata

LONG_VIDEO_SECONDS = 60 * 60  # warn at 1 hour and above
PREVIEW_TIMEOUT_SECONDS = 45
DOWNLOAD_PROGRESS_START = 25  # job progress % when the download starts
DOWNLOAD_PROGRESS_END = 35  # ... and when it is done


def human_bytes(n: Optional[float]) -> str:
    if n is None:
        return "?"
    for unit, size in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= size:
            return f"{n / size:.1f} {unit}"
    return f"{int(n)} B"


def human_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "?"
    s = int(round(seconds))
    h, m = divmod(s // 60, 60)
    if h:
        return f"{h}h {m:02d}m"
    if s >= 60:
        return f"{s // 60} min"
    return f"{s}s"


def long_video_warning(duration: Optional[float], estimated_bytes: Optional[int]) -> Optional[str]:
    if not duration or duration < LONG_VIDEO_SECONDS:
        return None
    size = f" (about {human_bytes(estimated_bytes)} to download at up to 1080p)" if estimated_bytes else ""
    return (
        f"This video is {human_duration(duration)} long{size}. The download alone can take a long time, "
        "and the progress bar will show it as it happens. Already-downloaded videos are reused."
    )


def describe_source(url: str) -> Dict[str, Any]:
    """Fetch metadata for the clipping form (URL must already be validated)."""
    meta = fetch_video_metadata(url, timeout=PREVIEW_TIMEOUT_SECONDS)
    return {
        "video_id": meta.video_id,
        "title": meta.title,
        "uploader": meta.uploader,
        "duration": meta.duration,
        "duration_text": human_duration(meta.duration),
        "estimated_download_bytes": meta.estimated_download_bytes,
        "estimated_download_text": human_bytes(meta.estimated_download_bytes) if meta.estimated_download_bytes else None,
        "is_long": bool(meta.duration and meta.duration >= LONG_VIDEO_SECONDS),
        "warning": long_video_warning(meta.duration, meta.estimated_download_bytes),
    }


def format_download_step(p: DownloadProgress, stream_no: int, stream_count: int) -> str:
    """e.g. 'Downloading video (1/2): 42% of ~3.1 GB · 2.4 MB/s · ~9 min left'."""
    if stream_count == 2:
        label = "video" if stream_no == 1 else "audio"
        label = f"{label} ({stream_no}/2)"
    elif stream_count > 2:
        label = f"stream {stream_no}/{stream_count}"
    else:
        label = "source video"
    if p.status == "finished":
        if stream_no >= stream_count:
            return "Download finished — merging video and audio..." if stream_count > 1 else "Download finished."
        return f"Downloaded {label}, starting the next stream..."
    parts = []
    frac = p.fraction
    if frac is not None:
        size = f" of ~{human_bytes(p.total_bytes)}" if p.total_bytes else ""
        parts.append(f"{frac * 100:.0f}%{size}")
    elif p.downloaded_bytes is not None:
        parts.append(f"{human_bytes(p.downloaded_bytes)} so far")
    if p.speed:
        parts.append(f"{human_bytes(p.speed)}/s")
    if p.eta is not None and p.eta > 0:
        parts.append(f"~{human_duration(p.eta)} left")
    return f"Downloading {label}: " + (" · ".join(parts) if parts else "starting...")


def overall_download_progress(p: DownloadProgress, stream_no: int, stream_count: int) -> int:
    """Map stream progress onto the job's progress bar (DOWNLOAD_PROGRESS_START..END)."""
    frac = p.fraction or 0.0
    overall = ((stream_no - 1) + frac) / max(1, stream_count)
    span = DOWNLOAD_PROGRESS_END - DOWNLOAD_PROGRESS_START
    return DOWNLOAD_PROGRESS_START + int(round(max(0.0, min(1.0, overall)) * span))
