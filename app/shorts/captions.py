"""Word-by-word captions, the opening headline and emoji, drawn as transparent images."""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Sequence, Set, Tuple

import cv2
import numpy as np
from PIL import features, Image, ImageDraw, ImageFilter, ImageFont

from app.video_processor import SubtitleCue, ends_sentence

FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
MAX_WORDS, MAX_CHARS = 3, 17
PAUSE_SECONDS = 0.5
WHITE, YELLOW, GREEN = (255, 255, 255, 255), (255, 222, 0, 255), (57, 255, 110, 255)
_FILLERS = {"um", "uh", "uhm", "erm", "hmm", "mhm"}
# Words people stutter on ("I I I think"); repeats of other words ("no no no") are usually meant.
_STUTTERS = {"i", "a", "the", "to", "and", "it", "it's", "is", "that", "but", "so", "we", "you", "of", "in", "if", "or", "there", "i'm"}

# A phrase that stops on one of these was broken off, so saying it again is a restart and not excitement.
_UNFINISHED = _STUTTERS | {"i've", "i'll", "he's", "she's", "they're", "we're", "you're", "that's", "are", "was", "were", "he", "she",
                           "they", "an", "my", "your", "this", "for", "at", "on", "with", "like", "what", "can", "do", "don't", "have", "be",
                           "would", "could", "should", "will", "gonna"}


@dataclass
class Card:
    words: List[SubtitleCue]
    start: float
    end: float

    def active(self, t: float) -> int:
        """Index of the word being spoken at time t."""
        return max([i for i, w in enumerate(self.words) if w.start <= t + 0.02] or [0])


def norm(word: str) -> str:
    return re.sub(r"[^\w']", "", word.lower())


def apply_fixes(words: Sequence[SubtitleCue], fixes: Sequence[Dict[str, str]]) -> List[SubtitleCue]:
    """Replace misheard words, keeping their timing and the punctuation that ends sentences."""
    table = {norm(str(f.get("heard", ""))): str(f.get("correct", "")).strip() for f in fixes}
    out = []
    for w in words:
        new = table.get(norm(w.text))
        ending = re.search(r"[.!?…]+[\"”')]*$", w.text)
        if new and ending and not ends_sentence(new):
            new += ending.group(0)
        out.append(SubtitleCue(w.start, w.end, new or w.text))
    return out


def make_cards(words: Sequence[SubtitleCue]) -> List[Card]:
    """Group spoken words into short cards that never span a sentence end or a pause."""
    clean: List[SubtitleCue] = []
    for w in words:
        key = norm(w.text)
        if key in _FILLERS or (clean and key in _STUTTERS and key == norm(clean[-1].text)):
            continue
        clean.append(w)
        for n in (4, 3, 2):  # "is that a is that a rest stop": keep the last attempt
            first, second = clean[-2 * n:-n], clean[-n:]
            if (
                len(first) == n and [norm(x.text) for x in first] == [norm(x.text) for x in second]
                and norm(second[-1].text) in _UNFINISHED and not any(ends_sentence(x.text) for x in first)
            ):
                del clean[-2 * n:-n]
                break
    groups: List[List[SubtitleCue]] = []
    for w in clean:
        last = groups[-1][-1] if groups else None
        if (
            last is None or len(groups[-1]) >= MAX_WORDS or ends_sentence(last.text) or w.start - last.end > PAUSE_SECONDS
            or sum(len(x.text) + 1 for x in groups[-1]) + len(w.text) > MAX_CHARS
        ):
            groups.append([])
        groups[-1].append(w)
    cards = []
    for i, g in enumerate(groups):
        end = max(g[-1].end, g[-1].start + 0.25)
        if i + 1 < len(groups) and groups[i + 1][0].start - end <= PAUSE_SECONDS:
            end = groups[i + 1][0].start  # no flicker between cards
        cards.append(Card(g, g[0].start, end))
    return cards


@lru_cache(maxsize=32)
def _font(size: int) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(str(FONT_DIR / "Montserrat.ttf"), size)
    font.set_variation_by_name("Black")
    return font


def _display(word: str) -> str:
    return re.sub(r"[.,;:]+(?=[\"”')]*$)", "", word).upper()


def to_array(img: Image.Image) -> np.ndarray:
    """RGBA picture -> premultiplied BGRA float32 (fast to blend)."""
    a = np.asarray(img, dtype=np.float32)
    alpha = a[..., 3:4] / 255.0
    return np.dstack([a[..., 2::-1] * alpha, alpha])


def draw_card(texts: Sequence[str], active: int, emphasis: Set[str], size: int = 108, max_width: int = 960) -> np.ndarray:
    """Draw one caption card with the spoken word highlighted."""
    shown = [_display(t) for t in texts]
    while size > 60 and max(_font(size).getlength(w) for w in shown) > max_width - 40:
        size -= 6
    for smaller in range(size, int(size * 0.8), -4):  # one line reads faster than two
        if _font(smaller).getlength(" ".join(shown)) <= max_width:
            size = smaller
            break
    font, space = _font(size), size * 0.26
    lines: List[List[int]] = [[]]
    width = 0.0
    for i, w in enumerate(shown):
        lw = font.getlength(w)
        if lines[-1] and width + space + lw > max_width:
            lines.append([])
            width = 0.0
        width += lw + (space if lines[-1] else 0)
        lines[-1].append(i)
    line_h, pad = int(size * 1.12), 50
    canvas = (max_width + 2 * pad, line_h * len(lines) + 2 * pad)
    shadow, img = Image.new("RGBA", canvas, (0, 0, 0, 0)), Image.new("RGBA", canvas, (0, 0, 0, 0))
    ds, di = ImageDraw.Draw(shadow), ImageDraw.Draw(img)
    stroke = max(8, size // 9)
    for row, idxs in enumerate(lines):
        total = sum(font.getlength(shown[i]) for i in idxs) + space * (len(idxs) - 1)
        x, y = (canvas[0] - total) / 2, pad + row * line_h
        for i in idxs:
            color = YELLOW if i == active else GREEN if norm(texts[i]) in emphasis else WHITE
            ds.text((x, y + 8), shown[i], font=font, fill=(0, 0, 0, 190), stroke_width=stroke, stroke_fill=(0, 0, 0, 190))
            di.text((x, y), shown[i], font=font, fill=color, stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
            x += font.getlength(shown[i]) + space
    return to_array(Image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(9)), img))


def draw_headline(text: str, size: int = 70, max_width: int = 900) -> np.ndarray:
    """Draw the opening headline: black text on white rounded boxes, one box per line."""
    font = _font(size)
    lines: List[str] = [""]
    for w in text.split():
        trial = f"{lines[-1]} {w}".strip()
        if font.getlength(trial) > max_width - 80 and lines[-1]:
            lines.append(w)
        else:
            lines[-1] = trial
    leftover = len(lines) > 1 and len(lines[-1].split()) == 1  # one word alone on the last line looks like a mistake
    if (len(lines) > 3 and size > 48) or (leftover and size > 56):
        return draw_headline(text, size - 8, max_width)
    line_h = int(size * 1.42)
    img = Image.new("RGBA", (max_width + 80, line_h * len(lines) + 60), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for row, line in enumerate(lines):
        w, y = font.getlength(line), 30 + row * line_h
        x = (img.width - w) / 2
        d.rounded_rectangle([x - 34, y, x + w + 34, y + line_h + 4], radius=24, fill=WHITE)
    for row, line in enumerate(lines):
        d.text((img.width / 2, 30 + row * line_h + line_h / 2 + 2), line, font=font, fill=(12, 12, 16, 255), anchor="mm")
    return to_array(img)


SHAPING = features.check("raqm")  # joins the parts of flags, skin tones and families into one picture


def draw_emoji(emoji: str, size: int = 190) -> np.ndarray:
    if not SHAPING and len(emoji.replace("\ufe0f", "")) > 1:
        raise ValueError("This emoji consists of parts that cannot be joined here.")
    font = ImageFont.truetype(str(FONT_DIR / "NotoColorEmoji.ttf"), 109)  # the only size this bitmap font has
    img = Image.new("RGBA", (180, 180), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((90, 90), emoji, font=font, embedded_color=True, anchor="mm")
    box = img.getbbox()
    if not box:
        raise ValueError("Emoji not available in the font.")
    return to_array(img.crop(box).resize((size, size), Image.LANCZOS))


def pop(age: float, length: float = 0.16, start: float = 0.72) -> float:
    """Scale for a springy entrance: grows past full size, then settles."""
    if age >= length:
        return 1.0
    p = max(0.0, age / length)
    return start + (1 - start) * (1 + 1.7 * (p - 1) ** 3 + 0.7 * (p - 1) ** 2 * 1.0) if p < 1 else 1.0


def blend(frame: np.ndarray, picture: np.ndarray, cx: float, cy: float, scale: float = 1.0, opacity: float = 1.0) -> None:
    """Draw a premultiplied picture centred at (cx, cy) onto a BGR frame, in place."""
    if scale != 1.0:
        picture = cv2.resize(picture, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
    h, w = picture.shape[:2]
    x, y = int(round(cx - w / 2)), int(round(cy - h / 2))
    x0, y0, x1, y1 = max(0, x), max(0, y), min(frame.shape[1], x + w), min(frame.shape[0], y + h)
    if x0 >= x1 or y0 >= y1:
        return
    part = picture[y0 - y:y1 - y, x0 - x:x1 - x]
    region = frame[y0:y1, x0:x1].astype(np.float32)
    frame[y0:y1, x0:x1] = np.clip(region * (1 - part[..., 3:] * opacity) + part[..., :3] * opacity, 0, 255).astype(np.uint8)


def emoji_times(cards: Sequence[Card], moments: Sequence[Dict[str, str]], not_before: float, gap: float = 4.0) -> List[Tuple[float, str]]:
    """When each emoji appears: at its spoken word, never crowded together."""
    out: List[Tuple[float, str]] = []
    for m in moments:
        wanted = [norm(x) for x in str(m.get("word", "")).split() if norm(x)]
        for c in cards:
            hit = next((w.start for w in c.words if wanted and norm(w.text) == wanted[-1]), None)
            if hit is not None and hit >= not_before and all(abs(hit - t) >= gap for t, _ in out):
                out.append((hit, str(m.get("emoji", ""))))
                break
    return sorted(out)
