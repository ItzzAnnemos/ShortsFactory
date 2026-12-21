"""The kinds of video the app can edit.

To add one: write a file like stream.py with a ``VideoType`` and list it in ``TYPES``.
The page, the AI instructions and the editing pick it up from there.
"""
from __future__ import annotations

from typing import Optional

from app.video_types.base import VideoType
from app.video_types.ordinary import ORDINARY
from app.video_types.podcast import PODCAST
from app.video_types.stream import STREAM

TYPES = (PODCAST, ORDINARY, STREAM)

__all__ = ["ORDINARY", "PODCAST", "STREAM", "TYPES", "VideoType", "get"]


def get(key: Optional[str]) -> VideoType:
    """The type with this key; jobs from before types existed count as ordinary."""
    return next((t for t in TYPES if t.key == key), ORDINARY)
