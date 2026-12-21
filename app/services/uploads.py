"""Video files from this computer, used instead of a link.

A job stores ``file:<id>`` where it would store a link. The files live in data/uploads, apart from the
downloads, because a download can be fetched again and the user's own file cannot.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Dict

from app import config
from app.errors import ValidationError

PREFIX = "file:"
MAX_SHORT_SIDE = 1080  # larger pictures only make the editing slower
SPARE_BYTES = 2 * 1024 ** 3  # left free for the converted copy and the finished shorts


def folder() -> Path:
    path = config.DATA_DIR / "uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_upload(url: str) -> bool:
    return url.startswith(PREFIX)


def _file(url: str, ending: str) -> Path:
    file_id = url[len(PREFIX):]
    if not re.fullmatch(r"[0-9a-f]{12}", file_id):
        raise ValidationError("This video file is not known.")
    return folder() / f"{file_id}.{ending}"


def info(url: str) -> Dict[str, Any]:
    path = _file(url, "json")
    if not path.exists():
        raise ValidationError("This video file is no longer here. Choose it again.")
    return json.loads(path.read_text(encoding="utf-8"))


async def save(name: str, size: int, chunks: AsyncIterator[bytes]) -> Dict[str, Any]:
    """Store a file as it arrives and check that it is a video."""
    if size + SPARE_BYTES > shutil.disk_usage(folder()).free:
        raise ValidationError("There is not enough free space on this computer for this video.")
    url = PREFIX + uuid.uuid4().hex[:12]
    raw = _file(url, "upload")
    try:
        with raw.open("wb") as out:
            async for chunk in chunks:
                out.write(chunk)
        details = _inspect(raw)
        details.update(url=url, title=Path(name).stem.strip()[:200] or "Video")
        if not details.pop("convert"):
            raw.replace(_file(url, "video"))
        _file(url, "json").write_text(json.dumps(details), encoding="utf-8")
    except BaseException:  # also when the page is closed halfway
        for ending in ("upload", "video", "json"):
            _file(url, ending).unlink(missing_ok=True)
        raise
    return details


def _inspect(path: Path) -> Dict[str, Any]:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)], capture_output=True, text=True).stdout
    try:
        data = json.loads(out)
        picture = next(s for s in data["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic"))
        duration = float(data["format"]["duration"])
        sides = int(picture["width"]), int(picture["height"])
    except (ValueError, KeyError, StopIteration):
        raise ValidationError("This file cannot be read as a video.")
    turned = any(s.get("rotation") for s in picture.get("side_data_list") or [])  # phones store upright video on its side
    return {"duration": duration, "convert": turned or min(sides) > MAX_SHORT_SIDE}


def prepare(url: str) -> Path:
    """The video, ready for editing: upright and at most 1080p."""
    ready = _file(url, "video")
    if ready.exists():
        return ready
    raw, partial = _file(url, "upload"), _file(url, "tmp.mp4")
    if not raw.exists():
        raise ValidationError("This video file is no longer here. Choose it again.")
    side = MAX_SHORT_SIDE
    done = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-map", "0:v:0", "-map", "0:a:0?",
         "-vf", f"scale='if(gt(iw,ih),-2,min(iw,{side}))':'if(gt(iw,ih),min(ih,{side}),-2)'",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(partial)],
        capture_output=True, text=True)
    if done.returncode != 0:
        partial.unlink(missing_ok=True)
        raise RuntimeError(f"The video file could not be converted: {done.stderr.strip()[-300:]}")
    partial.replace(ready)
    raw.unlink()
    return ready
