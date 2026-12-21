"""Recognises streams: a small webcam that stays in one place on top of a game or screen.

A webcam's border never moves while the picture around it keeps changing. So pictures from a few minutes
around the clip are compared: the lines that are in all of them, around faces that are always in the same
spot, give the webcam. A short then shows the webcam above the game instead of a slice through both.
"""
from __future__ import annotations

import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np

SAMPLE_SIZE = (960, 540)
SAMPLES = 24
AROUND = 300.0  # seconds before and after the clip; streamers move their webcam between games
SMALL_FACE = 0.25  # part of the picture height; larger faces are filmed normally
CAM_ASPECT = 1.5  # width / height the webcam panel aims for, so the faces are large
BORDER_DIFFERENCE = 5.0  # grey levels (0-255) between both sides of a fixed line
OUT_W, OUT_H = 1080, 1920

Box = Tuple[float, float, float, float]  # x, y, width, height
Face = Tuple[float, float, float, float]  # centre x, centre y, width, height as fractions of the picture


@dataclass(frozen=True)
class Layout:
    box: Box  # the whole webcam, as fractions of the picture
    cam: Box  # the part of it that the short shows
    cam_aspect: float
    game_top: float = 0.0  # browser bars and black edges above and below the game are left out
    game_bottom: float = 1.0


def sample_times(start: float, duration: float, length: float) -> List[float]:
    first, last = max(0.0, start - AROUND), min(length - 0.5, start + duration + AROUND)
    return [float(t) for t in np.linspace(first, max(first, last), SAMPLES)]


def look(source: Path, start: float, duration: float, model_path: Path) -> Optional[Layout]:
    """Find the stream layout around a clip, or None for an ordinary video."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                          "-of", "csv=p=0", str(source)], capture_output=True, text=True).stdout.replace("\n", ",").split(",")
    try:
        picture_aspect, length = int(out[0]) / int(out[1]), float(out[2])
    except (IndexError, ValueError, ZeroDivisionError):
        return None
    w, h = SAMPLE_SIZE

    def grab(t: float) -> Optional[np.ndarray]:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-threads", "2", "-ss", f"{t:.2f}", "-i", str(source), "-frames:v", "1",
                              "-vf", f"scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(h, w, 3) if len(raw) == w * h * 3 else None

    with ThreadPoolExecutor(3) as pool:
        frames = [f for f in pool.map(grab, sample_times(start, duration, length)) if f is not None]
    detector = cv2.FaceDetectorYN.create(str(model_path), "", SAMPLE_SIZE, 0.65, 0.3, 20)
    faces: List[List[Face]] = []
    for frame in frames:
        _, found = detector.detect(frame)
        faces.append([] if found is None else [
            ((f[0] + f[2] / 2) / w, (f[1] + f[3] / 2) / h, f[2] / w, f[3] / h) for f in found[:, :4].tolist()])
    return find_layout(frames, faces, picture_aspect)


def find_layout(frames: Sequence[np.ndarray], faces: Sequence[Sequence[Face]], picture_aspect: float = 16 / 9) -> Optional[Layout]:
    small = [[f for f in found if f[3] < SMALL_FACE] for found in faces]

    def seen_at(spot: Face) -> List[int]:
        return [i for i, found in enumerate(small) if any(abs(f[0] - spot[0]) < 0.06 and abs(f[1] - spot[1]) < 0.08 for f in found)]

    spots = [f for found in small for f in found]
    spot = max(spots, key=lambda s: len(seen_at(s)), default=None)
    used = seen_at(spot) if spot else []
    if not spot or len(used) < max(6, 0.4 * len(frames)):
        return None

    grey = np.stack([cv2.cvtColor(frames[i], cv2.COLOR_BGR2GRAY) for i in used]).astype(np.float32)
    found_box = _fixed_rectangle(grey, spot)
    if found_box is None:
        return None
    x0, y0, x1, y1 = found_box
    w, h = SAMPLE_SIZE
    change = grey.std(axis=0)
    inside = np.zeros((h, w), bool)
    inside[y0:y1, x0:x1] = True
    around = np.zeros((h, w), bool)
    around[max(0, y0 - 40):y1 + 40, max(0, x0 - 40):x1 + 40] = True
    around &= ~inside
    if change[around].mean() < max(12.0, 1.3 * change[inside].mean()):
        return None  # nothing happens around it: a picture frame or window in a normal room

    box = ((x0 + 2) / w, (y0 + 2) / h, (x1 - x0 - 4) / w, (y1 - y0 - 4) / h)  # inside its border line
    people = [f for i in used for f in small[i] if box[0] < f[0] < box[0] + box[2] and box[1] < f[1] < box[1] + box[3]]
    cam, aspect = _cam_crop(box, people, picture_aspect)
    top, bottom = _still_edges(np.array([np.median(row[~cam_part]) if not cam_part.all() else 0.0 for row, cam_part in zip(change, inside)]))
    return Layout(box, cam, aspect, top / h, 1 - bottom / h)


def _fixed_rectangle(grey: np.ndarray, face: Sequence[float]) -> Optional[Tuple[int, int, int, int]]:
    """The largest rectangle around a face whose four sides are lines present in all pictures."""
    h, w = grey.shape[1:]
    down, across = np.zeros((h, w + 1)), np.zeros((h + 1, w))  # fixed line left of column x / above row y
    down[:, 1:w] = np.abs(np.median(grey[:, :, 1:] - grey[:, :, :-1], axis=0)) > BORDER_DIFFERENCE
    across[1:h] = np.abs(np.median(grey[:, 1:] - grey[:, :-1], axis=0)) > BORDER_DIFFERENCE
    down = cv2.dilate(down, np.ones((1, 3)))
    across = cv2.dilate(across, np.ones((3, 1)))
    down[:, [0, w]] = across[[0, h]] = 0.9  # a webcam in the corner has no line along the picture's edge
    down_sum = np.vstack([np.zeros((1, w + 1)), np.cumsum(down, axis=0)])
    across_sum = np.hstack([np.zeros((h + 1, 1)), np.cumsum(across, axis=1)])

    fx0, fx1 = int((face[0] - face[2] / 2) * w), int((face[0] + face[2] / 2) * w)
    fy0, fy1 = int((face[1] - face[3] / 2) * h), int((face[1] + face[3] / 2) * h)
    beside, above = down[max(0, fy0):fy1].mean(axis=0), across[:, max(0, fx0):fx1].mean(axis=1)

    def candidates(strength: np.ndarray, low: int, high: int) -> List[int]:
        near = [i for i in range(max(0, low), min(len(strength), high)) if strength[i] >= 0.6]
        return sorted(near, key=lambda i: -strength[i])[:40]

    lefts, rights = candidates(beside, 0, fx0), candidates(beside, fx1, w + 1)
    tops, bottoms = candidates(above, 0, fy0), candidates(above, fy1, h + 1)
    found = []
    for x0 in lefts:
        for x1 in rights:
            if not 0.10 * w <= x1 - x0 <= 0.55 * w:
                continue
            for y0 in tops:
                for y1 in bottoms:
                    if not 0.12 * h <= y1 - y0 <= 0.65 * h or (x1 - x0) * (y1 - y0) > 0.3 * w * h:
                        continue
                    sides = min((down_sum[y1, x0] - down_sum[y0, x0]) / (y1 - y0), (down_sum[y1, x1] - down_sum[y0, x1]) / (y1 - y0),
                                (across_sum[y0, x1] - across_sum[y0, x0]) / (x1 - x0), (across_sum[y1, x1] - across_sum[y1, x0]) / (x1 - x0))
                    if sides >= 0.7:
                        found.append((sides, x0, y0, x1, y1))
    if not found:
        return None
    best = max(f[0] for f in found)
    # Shelves and posters inside the webcam also make rectangles; the webcam itself is the largest one.
    return max((f[1:] for f in found if f[0] >= best - 0.05), key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))  # type: ignore[return-value]


def _still_edges(row_change: np.ndarray) -> Tuple[int, int]:
    """Rows at the top and bottom that never change (browser bars, black edges), at most an eighth each."""
    most = len(row_change) // 8
    out = []
    for rows in (row_change, row_change[::-1]):
        still = next((i for i, v in enumerate(rows[:most]) if v >= 8.0), most)
        out.append(still)
    return out[0], out[1]


def _cam_crop(box: Box, people: Sequence[Face], picture_aspect: float) -> Tuple[Box, float]:
    """Trim the webcam towards CAM_ASPECT without cutting anyone off."""
    x, y, w, h = box
    left, right = (float(np.percentile([f[0] + side * f[2] for f in people], q)) for side, q in ((-0.9, 5), (0.9, 95)))
    eyes = float(np.median([f[1] for f in people]))
    aspect = w * picture_aspect / h
    if aspect > CAM_ASPECT:
        wide = min(w, max(CAM_ASPECT * h / picture_aspect, right - left))
        x = min(max((left + right - wide) / 2, x), x + w - wide)
        w = wide
    elif aspect < 1.3:
        tall = w * picture_aspect / 1.3
        y = min(max(eyes - tall * 0.42, y), y + h - tall)
        h = tall
    return (x, y, w, h), w * picture_aspect / h


def cam_height(layout: Layout) -> int:
    """Height in pixels of the webcam panel in the short; the game gets the rest."""
    return int(round(OUT_W / layout.cam_aspect / 2)) * 2


def panels(layout: Layout, src_w: int, src_h: int) -> Tuple[Box, Box]:
    """Source rectangles (pixels) for the webcam panel and the game panel."""
    cx, cy, cw, ch = layout.cam
    cam = (cx * src_w, cy * src_h, cw * src_w, ch * src_h)
    top, height = layout.game_top * src_h, (layout.game_bottom - layout.game_top) * src_h
    width = min(float(src_w), height * OUT_W / (OUT_H - cam_height(layout)))
    x = (src_w - width) / 2
    box_left, box_right = layout.box[0] * src_w, (layout.box[0] + layout.box[2]) * src_w
    if x < box_right and x + width > box_left:  # slide away from the webcam when there is room beside it
        if box_left - width >= 0:
            x = box_left - width
        elif box_right + width <= src_w:
            x = box_right
    return cam, (x, top, width, height)


def visible(frame: np.ndarray, layout: Layout) -> bool:
    """Whether the webcam is on screen in this picture (streams also cut to a full camera or another scene)."""
    w, h = SAMPLE_SIZE
    grey = cv2.cvtColor(cv2.resize(frame, SAMPLE_SIZE), cv2.COLOR_BGR2GRAY).astype(np.float32)
    x0, y0 = int(layout.box[0] * w) - 2, int(layout.box[1] * h) - 2
    x1, y1 = x0 + int(round(layout.box[2] * w)) + 4, y0 + int(round(layout.box[3] * h)) + 4
    down = np.abs(np.diff(grey, axis=1))
    across = np.abs(np.diff(grey, axis=0))
    sides = []
    for x in (x0, x1):
        if 4 < x < w - 4:
            sides.append((down[max(0, y0):y1, x - 3:x + 3].max(axis=1) > BORDER_DIFFERENCE).mean())
    for y in (y0, y1):
        if 4 < y < h - 4:
            sides.append((across[y - 3:y + 3, max(0, x0):x1].max(axis=0) > BORDER_DIFFERENCE).mean())
    return bool(sides) and float(np.mean(sides)) >= 0.6
