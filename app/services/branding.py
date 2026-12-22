"""Stores the branding pictures of campaigns in data/branding, named after their content."""
from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path
from typing import Any, Dict, Optional

import cv2
import numpy as np
from PIL import Image

from app import config
from app.errors import NotFoundError, ValidationError
from app.shorts import branding
from app.shorts import captions as cap
from app.shorts.composer import CAPTION_Y, HEADLINE_Y

MAX_BYTES = 100 * 1024 * 1024  # Photoshop files are large; only a small PNG is kept
MAX_SIDE = 8000


def folder() -> Path:
    where = config.DATA_DIR / "branding"
    where.mkdir(parents=True, exist_ok=True)
    return where


def path(image: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{12}", image):
        raise NotFoundError("Branding picture not found")
    return folder() / f"{image}.png"


def save(data: bytes) -> Dict[str, str]:
    """Keep a PNG and suggest where to show it. Brand kits also contain Photoshop files that are named .png."""
    try:
        img = Image.open(io.BytesIO(data), formats=["PNG", "PSD"])
        if max(img.size) > MAX_SIDE:
            raise ValidationError(f"This picture is too large. Use at most {MAX_SIDE} pixels per side.")
        picture = img.convert("RGBA")
        visible = picture.getchannel("A").getbbox()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ValidationError("This file is not a PNG picture.")
    if not visible:
        raise ValidationError("This picture is completely transparent.")
    image = hashlib.sha256(data).hexdigest()[:12]
    if img.format == "PNG":
        path(image).write_bytes(data)
    else:
        picture.save(path(image), "PNG")
    return {"image": image, "position": "full" if branding.fills_screen(*img.size) else "top", "size": "medium"}


def for_campaign(campaign: Optional[Dict[str, Any]]) -> Optional[branding.Branding]:
    overlay = (campaign or {}).get("overlay")
    if not overlay:
        return None
    if not path(overlay["image"]).exists():  # a clip without the required branding may not be paid
        raise RuntimeError("The branding picture of this campaign is missing. Add it again in the campaign.")
    return branding.load(path(overlay["image"]), overlay["position"], overlay["size"], bool(overlay.get("shadow")))


def preview(image: str, position: str, size: str, shadow: bool = False) -> bytes:
    """An example screen with a headline and a caption, drawn by the same code as the shorts."""
    if not path(image).exists():
        raise NotFoundError("Branding picture not found")
    logo = branding.load(path(image), position, size, shadow)
    canvas = np.full((branding.OUT_H, branding.OUT_W, 3), 120, np.uint8)
    for what, y, text in (("headline", HEADLINE_Y["face"], cap.draw_headline("Your headline")),
                          ("caption", CAPTION_Y["face"], cap.draw_card(["your", "captions"], 1, set()))):
        cap.blend(canvas, text, branding.OUT_W / 2, logo.make_room(what, y, text.shape[0]))
    logo.draw(canvas)
    small = cv2.resize(canvas, (branding.OUT_W // 3, branding.OUT_H // 3), interpolation=cv2.INTER_AREA)
    return cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes()
