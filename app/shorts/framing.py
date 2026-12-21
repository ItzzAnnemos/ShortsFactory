"""Decides what part of the 16:9 source each moment of a vertical short shows.

The clip is divided into camera shots. Each shot is framed as one of:
- "face":  a 9:16 crop that follows the speaker, or a person whose face is not visible (running, turned away)
- "split": two stacked crops when two people are too far apart for one crop
- "stream": the webcam above the game, for streams (see webcam.py)
- "wide":  the whole picture over a blurred background (nobody on screen)
"""
from __future__ import annotations

import statistics
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np

from app.shorts import webcam

MODEL_PATH = Path(__file__).resolve().parent.parent / "assets" / "models" / "face_detection_yunet_2023mar.onnx"
PERSON_MODEL_PATH = MODEL_PATH.with_name("person_detection_nanodet_2022nov.onnx")
ANALYSIS_SIZE = (640, 360)
DETECT_EVERY = 5  # frames
CUT_DIFFERENCE = 20.0  # mean grey-level change (0-255) between two frames that counts as a new shot
OUT_W, OUT_H = 1080, 1920

Face = Tuple[float, float, float, float]  # centre x, centre y, width, height as fractions of the picture
Rect = Tuple[float, float, float, float]  # x, y, width, height in source pixels


@dataclass
class Shot:
    start: float  # seconds from the start of the analysed range
    end: float
    kind: str = "wide"
    times: List[float] = field(default_factory=list)
    tracks: List[List[Face]] = field(default_factory=list)  # one smoothed track per person shown
    panel_height: float = 1.0  # split screen: part of the picture height each half shows
    layout: Optional[webcam.Layout] = None  # stream: where the webcam and the game are

    def faces_at(self, t: float) -> List[Face]:
        out = []
        for track in self.tracks:
            values = [float(np.interp(t, self.times, [f[k] for f in track])) for k in range(4)]
            out.append((values[0], values[1], values[2], values[3]))
        return out


class PersonDetector:
    """Finds people of any size and pose (NanoDet, trained on COCO, where class 0 is a person)."""

    SIZE, STRIDES, BINS = 416, (8, 16, 32, 64), 8

    def __init__(self) -> None:
        self.net = cv2.dnn.readNet(str(PERSON_MODEL_PATH))
        self.names = self.net.getUnconnectedOutLayersNames()

    def find(self, frame: np.ndarray, min_score: float = 0.45, min_height: float = 0.12) -> List[Face]:
        """Head positions, estimated from the body, as fractions of the picture."""
        h, w = frame.shape[:2]
        scale = self.SIZE / max(h, w)
        canvas = np.zeros((self.SIZE, self.SIZE, 3), np.float32)
        small = cv2.resize(frame, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
        canvas[: small.shape[0], : small.shape[1]] = small
        canvas = (canvas - (103.53, 116.28, 123.675)) / (57.375, 57.12, 58.395)
        self.net.setInput(cv2.dnn.blobFromImage(canvas.astype(np.float32)))
        out = self.net.forward(self.names)
        boxes: List[List[float]] = []
        scores: List[float] = []
        for stride, classes, edges in zip(self.STRIDES, out[::2], out[1::2]):
            person = classes.reshape(-1, classes.shape[-1])[:, 0]
            keep = np.where(person >= min_score)[0]
            if not len(keep):
                continue
            bins = np.exp(edges.reshape(-1, 4, self.BINS)[keep])
            distance = (bins / bins.sum(axis=2, keepdims=True)) @ np.arange(self.BINS) * stride
            across = self.SIZE // stride
            cx, cy = keep % across * stride + (stride - 1) / 2, keep // across * stride + (stride - 1) / 2
            for x, y, d, score in zip(cx, cy, distance, person[keep]):
                boxes.append([float(x - d[0]), float(y - d[1]), float(d[0] + d[2]), float(d[1] + d[3])])
                scores.append(float(score))
        people: List[Face] = []
        for i in np.array(cv2.dnn.NMSBoxes(boxes, scores, min_score, 0.5)).flatten() if boxes else []:
            x, y, bw, bh = (v / scale for v in boxes[int(i)])
            if bh / h >= min_height:
                people.append(((x + bw / 2) / w, (y + bh * 0.15) / h, bw * 0.4 / w, bh * 0.2 / h))
        return people


def analyze(source: Path, start: float, duration: float, fps: float, webcam_layout: bool = True) -> List[Shot]:
    """Find camera shots and faces in a source range."""
    layout = webcam.look(source, start, duration, MODEL_PATH) if webcam_layout else None
    webcam_seen: List[Tuple[float, bool]] = []
    w, h = ANALYSIS_SIZE
    proc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(source),
         "-vf", f"fps={fps},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
        stdout=subprocess.PIPE,
    )
    detector = cv2.FaceDetectorYN.create(str(MODEL_PATH), "", ANALYSIS_SIZE, 0.65, 0.3, 20)
    people = PersonDetector()
    cuts: List[float] = [0.0]
    samples: List[Tuple[float, List[Face]]] = []
    bodies: List[Tuple[float, List[Face]]] = []
    previous: Optional[np.ndarray] = None
    n = 0
    assert proc.stdout is not None
    while True:
        raw = proc.stdout.read(w * h * 3)
        if len(raw) < w * h * 3:
            break
        frame = np.frombuffer(raw, np.uint8).reshape(h, w, 3)
        grey = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (96, 54), interpolation=cv2.INTER_AREA).astype(np.int16)
        is_cut = previous is not None and float(np.abs(grey - previous).mean()) > CUT_DIFFERENCE
        previous = grey
        if is_cut:
            cuts.append(n / fps)
        if is_cut or n % DETECT_EVERY == 0:
            _, found = detector.detect(frame)
            faces = [] if found is None else [
                ((f[0] + f[2] / 2) / w, (f[1] + f[3] / 2) / h, f[2] / w, f[3] / h) for f in found[:, :4].tolist()
            ]
            samples.append((n / fps, faces))
            if layout:
                webcam_seen.append((n / fps, webcam.visible(frame, layout)))
            if not faces:
                bodies.append((n / fps, people.find(frame)))
        n += 1
    proc.wait()
    ends = cuts[1:] + [max(duration, n / fps)]
    shots: List[Shot] = []
    for a, b in zip(cuts, ends):
        seen = [v for t, v in webcam_seen if a <= t < b]
        if seen and sum(seen) >= 0.5 * len(seen):
            if shots and shots[-1].kind == "stream":  # the game changed scene, the layout did not
                shots[-1].end = b
            else:
                shots.append(Shot(a, b, "stream", layout=layout))
        else:
            shots.append(plan_shot(a, b, [s for s in samples if a <= s[0] < b], bodies=[s for s in bodies if a <= s[0] < b]))
    return shots


def plan_shot(start: float, end: float, samples: Sequence[Tuple[float, List[Face]]], crop_w: float = 0.316,
              bodies: Sequence[Tuple[float, List[Face]]] = ()) -> Shot:
    """Choose the framing for one camera shot from the faces (or else the people) sampled in it."""
    shot = Shot(start, end)
    main: List[Tuple[float, List[Face]]] = []
    for t, faces in samples:
        faces = sorted(faces, key=lambda f: f[3], reverse=True)
        # Ignore people in the background: much smaller than the main face.
        main.append((t, [f for f in faces if f[3] >= faces[0][3] * 0.55][:2] if faces else []))
    if not main:
        return shot
    with_two = [(t, sorted(f, key=lambda x: x[0])) for t, f in main if len(f) == 2]
    with_one = [(t, f) for t, f in main if f]
    if len(with_two) >= 0.5 * len(main):
        left, right = [[f[k] for _, f in with_two] for k in (0, 1)]
        span = statistics.median(b[0] + b[2] / 2 - (a[0] - a[2] / 2) for a, b in zip(left, right))
        shot.times = [t for t, _ in with_two]
        if span <= crop_w * 0.9:  # both fit in one crop
            both = [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, b[0] - a[0] + a[2], max(a[3], b[3])) for a, b in zip(left, right)]
            shot.kind, shot.tracks = "face", [smooth_track(both, crop_w)]
        else:
            height = _split_height(left, right)
            if height:
                shot.kind, shot.tracks, shot.panel_height = "split", [smooth_track(left, crop_w), smooth_track(right, crop_w)], height
            else:
                shot.times = []  # too close to separate and too wide for one crop: show the whole picture
    elif len(with_one) >= 0.4 * len(main):
        shot.times = [t for t, _ in with_one]
        shot.kind, shot.tracks = "face", [smooth_track(_follow_one(with_one), crop_w)]
    else:
        seen = sorted(with_one + [(t, sorted(b, key=lambda f: f[3], reverse=True)) for t, b in bodies if b], key=lambda s: s[0])
        if len(seen) >= 0.4 * len(main):
            shot.times = [t for t, _ in seen]
            shot.kind, shot.tracks = "face", [smooth_track(_follow_one(seen), crop_w)]
    return shot


def _follow_one(samples: Sequence[Tuple[float, List[Face]]]) -> List[Face]:
    """Stay with the same person when a second face appears for a moment."""
    out: List[Face] = [samples[0][1][0]]
    for _, faces in samples[1:]:
        out.append(min(faces, key=lambda f: abs(f[0] - out[-1][0])))
    return out


def smooth_track(track: Sequence[Face], crop_w: float) -> List[Face]:
    """Hold the camera still for small head movements; glide for large ones."""
    a = np.array(track, dtype=float)
    for k in range(a.shape[1]):
        col = a[:, k]
        a[:, k] = [np.median(col[max(0, i - 2): i + 3]) for i in range(len(col))]
    if np.ptp(a[:, 0]) <= 0.35 * crop_w:
        a[:] = np.median(a, axis=0)
    else:
        kernel = np.hanning(13)[1:-1]
        kernel /= kernel.sum()
        pad = len(kernel) // 2
        for k in range(a.shape[1]):
            a[:, k] = np.convolve(np.pad(a[:, k], pad, mode="edge"), kernel, mode="valid")
    return [tuple(row) for row in a.tolist()]  # type: ignore[misc]


def crop_rect(face: Face, aspect: float, src_w: int, src_h: int, zoom: float = 1.0, height: float = 1.0) -> Rect:
    """A crop of the given aspect (w/h) around a face, with head room, kept inside the picture."""
    ch = min(src_h * height / zoom, src_h)
    cw = ch * aspect
    if cw > src_w:
        cw, ch = float(src_w), src_w / aspect
    x = min(max(face[0] * src_w - cw / 2, 0.0), src_w - cw)
    y = min(max(face[1] * src_h - ch * 0.40, 0.0), src_h - ch)
    return x, y, cw, ch


def _split_height(left: Sequence[Face], right: Sequence[Face]) -> Optional[float]:
    """How much of the picture each half of a split screen shows, so that neither half contains the other person."""
    a, b = (tuple(statistics.median(f[k] for f in track) for k in range(4)) for track in (left, right))
    largest = max(a[3], b[3])
    height = min(1.0, max(0.45, largest * 4.5))  # head and shoulders without over-enlarging
    while height >= max(0.35, largest * 2.4):
        if not any(
            rect[0] <= (other[0] + side * other[2] / 2) * 16 <= rect[0] + rect[2]
            for me, other, side in ((a, b, -1), (b, a, 1))
            for rect in (crop_rect(me, OUT_W / (OUT_H / 2), 16, 9, 1.0, height),)  # type: ignore[arg-type]
        ):
            return height
        height -= 0.05
    return None


def shot_at(shots: Sequence[Shot], t: float) -> Shot:
    for shot in reversed(shots):
        if t >= shot.start - 1e-6:
            return shot
    return shots[0]
