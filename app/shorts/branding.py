"""A campaign's branding picture: a logo in a corner, or a transparent picture over the whole screen."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageFilter

from app.shorts import captions as cap
from app.shorts.framing import OUT_H, OUT_W

POSITIONS = ("top", "top_left", "top_right", "bottom", "bottom_left", "bottom_right", "full")
SIZES = {"small": (240, 120), "medium": (420, 200), "large": (900, 320)}  # the logo fits inside this
TOP, BOTTOM, SIDE = 130, 1590, 50  # TikTok, Instagram and YouTube cover what lies outside with their own texts
SIDE_WITH_BUTTONS = 150  # like, comment and share, low on the right
GAP = 20
EMPTY_EDGE = {"headline": 30, "caption": 50}  # transparent edge of these text pictures
ONE_LINE_CAPTION = 221  # height of a caption picture with one line
EMOJI_ABOVE_CAPTION = 205


@dataclass
class Branding:
    picture: np.ndarray
    cx: float
    cy: float
    position: str
    height: int  # of the logo itself, without its shadow

    def __post_init__(self) -> None:
        # Whole numbers instead of cap.blend's decimals: a full screen on every frame would double the editing time.
        self._colour = np.clip(np.rint(self.picture[..., :3]), 0, 255).astype(np.uint8)
        self._keep = np.repeat(np.rint(255 * (1 - self.picture[..., 3:])).astype(np.uint8), 3, axis=2)

    def draw(self, frame: np.ndarray) -> None:
        h, w = self._colour.shape[:2]
        x, y = int(round(self.cx - w / 2)), int(round(self.cy - h / 2))
        part = frame[y:y + h, x:x + w]
        cv2.add(cv2.multiply(part, self._keep, scale=1 / 255), self._colour, dst=part)

    def make_room(self, what: str, y: float, height: float) -> float:
        """Move the centre of a "headline", "caption" or "emoji" just enough to keep the logo free."""
        half = self.height / 2
        if self.position.startswith("top") and what == "headline":
            return max(y, self.cy + half + GAP + height / 2 - EMPTY_EDGE[what])
        if self.position.startswith("bottom") and what in ("caption", "emoji"):
            tall, above = (ONE_LINE_CAPTION, EMOJI_ABOVE_CAPTION) if what == "emoji" else (height, 0)
            return min(y, self.cy - half - GAP - tall / 2 + EMPTY_EDGE["caption"] - above)
        return y


def fills_screen(width: int, height: int) -> bool:
    return abs(width / height / (OUT_W / OUT_H) - 1) < 0.03


SHADOW_EDGE = 40  # room for the shadow around a logo; less than SIDE, so it stays on the screen


def _with_shadow(img: Image.Image, edge: int) -> Image.Image:
    """A tight shadow keeps thin letters readable, a wide one sets the logo apart from a bright picture."""
    shape = Image.new("L", (img.width + 2 * edge, img.height + 2 * edge))
    shape.paste(img.getchannel("A"), (edge, edge))
    dark = np.zeros((shape.height, shape.width), np.float32)
    for blur, strength in ((2, 0.9), (10, 0.7)):
        layer = np.asarray(shape.filter(ImageFilter.GaussianBlur(blur)), np.float32) / 255
        dark = 1 - (1 - dark) * (1 - np.minimum(1, layer * 1.5) * strength)
    out = Image.new("RGBA", shape.size, (0, 0, 0, 0))
    out.putalpha(Image.fromarray(np.rint(dark * 255).astype(np.uint8)))
    logo = Image.new("RGBA", shape.size, (0, 0, 0, 0))
    logo.paste(img, (edge, edge))
    return Image.alpha_composite(out, logo)


def load(path: Path, position: str, size: str, shadow: bool = False) -> Branding:
    img = Image.open(path).convert("RGBA")
    if position == "full":
        room = (OUT_W, OUT_H)
    else:
        img, room = img.crop(img.getchannel("A").getbbox()), SIZES[size]
    scale = min(room[0] / img.width, room[1] / img.height)
    w, h = max(1, round(img.width * scale)), max(1, round(img.height * scale))
    img = img.resize((w, h), Image.LANCZOS)
    if shadow:
        img = _with_shadow(img, 0 if position == "full" else SHADOW_EDGE)
    picture = cap.to_array(img)
    if position == "full":
        return Branding(picture, OUT_W / 2, OUT_H / 2, position, h)
    low = position.startswith("bottom")
    cx = SIDE + w / 2 if position.endswith("left") else OUT_W - (SIDE_WITH_BUTTONS if low else SIDE) - w / 2 if position.endswith("right") else OUT_W / 2
    return Branding(picture, min(max(cx, SIDE + w / 2), OUT_W - SIDE - w / 2), BOTTOM - h / 2 if low else TOP + h / 2, position, h)
