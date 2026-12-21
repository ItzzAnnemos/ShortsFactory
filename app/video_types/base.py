from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class VideoType:
    """What is different about one kind of video. Everything else is shared by all of them."""

    key: str  # stored in the job; never change it
    label: str  # shown on the page
    hint: str  # examples, shown under the label
    find_rules: Tuple[str, ...] = ()  # extra instructions for finding moments
    story_rules: Tuple[str, ...] = ()  # extra instructions for the story check
    describe_picture: bool = False  # tell the story check, which only reads the words, what was seen on screen
    webcam_layout: bool = False  # look for a small fixed webcam and show it above the rest of the picture
