"""Builds the finished short frame by frame and encodes it with ffmpeg."""
from __future__ import annotations

import subprocess
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from app.shorts import captions as cap
from app.shorts import framing, sound, webcam
from app.shorts.branding import Branding
from app.shorts.framing import OUT_H, OUT_W, Rect, Shot
from app.shorts.music import MOODS, music_loop
from app.shorts.timeline import TimeMap
from app.video_processor import SubtitleCue, ends_sentence, timed_words

HEADLINE_SECONDS = 3.0
EMOJI_SECONDS = 1.3
MIN_BEAT_SECONDS = 2.4  # at least this long between camera punch-ins
ZOOM_LEVELS = (1.0, 1.13, 1.04, 1.18)
CAPTION_Y = {"face": 1330, "split": 960, "wide": 1440}
HEADLINE_Y = {"face": 330, "split": 165, "wide": 330}  # in a split screen the first face sits higher
STREAM_TEXT_TOP = {"caption": -20, "headline": 260, "emoji": 310}  # below the webcam; the pictures have empty edges


def text_y(shot: Shot, what: str, height: int) -> float:
    """Centre of a "caption", "headline" or "emoji" picture of the given height."""
    if shot.kind == "stream" and shot.layout:
        # Hung just under the webcam by their top edge, so a second line grows away from the faces.
        return webcam.cam_height(shot.layout) + STREAM_TEXT_TOP[what] + height / 2
    return HEADLINE_Y[shot.kind] if what == "headline" else CAPTION_Y[shot.kind] - (205 if what == "emoji" else 0)


def probe(source: Path) -> Tuple[int, int, float]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,avg_frame_rate",
                          "-of", "csv=p=0", str(source)], capture_output=True, text=True).stdout.strip().split(",")
    try:
        num, den = out[2].split("/")
        return int(out[0]), int(out[1]), min(30.0, float(num) / float(den))
    except (IndexError, ValueError, ZeroDivisionError):
        raise RuntimeError(f"Could not read the video stream of {source.name}.")


def zoom_beats(words: Sequence[SubtitleCue], cuts: Sequence[float], shot_changes: Sequence[float], duration: float) -> List[Tuple[float, float]]:
    """(time, zoom) pairs: the picture punches in or out at new sentences and jump cuts.

    A real camera change already refreshes the picture, so it restarts the rhythm instead.
    """
    sentence_starts = [b.start for a, b in zip(words, words[1:]) if ends_sentence(a.text)]
    moments = sorted([(t, False) for t in [*sentence_starts, *cuts]] + [(t, True) for t in shot_changes])
    beats, level = [(0.0, ZOOM_LEVELS[0])], 0
    for t, is_shot in moments:
        if not 0 < t < duration:
            continue
        if is_shot:
            level = 0
            beats.append((t, ZOOM_LEVELS[0]))
        elif t - beats[-1][0] >= MIN_BEAT_SECONDS:
            level = (level + 1) % len(ZOOM_LEVELS)
            beats.append((t, ZOOM_LEVELS[level]))
    return beats


def zoom_at(beats: Sequence[Tuple[float, float]], t: float) -> float:
    start, base = next(b for b in reversed(beats) if t >= b[0] - 1e-6)
    push = 0.035 * min(1.0, (t - start) / 5.0)  # slow drift in, so the shot never feels frozen
    opening = 0.10 * max(0.0, 1 - t / 0.35) ** 2  # quick settle on the very first frames
    return base + push + opening


SOUNDTRACK_CONTEXT = 60.0  # seconds before and after the clip


def _cut_out(frame: np.ndarray, rect: Rect, size: Tuple[int, int]) -> np.ndarray:
    """Crop with sub-pixel precision (no jitter while the camera glides) and scale to size."""
    x, y, w, h = rect
    m = np.array([[size[0] / w, 0, -x * size[0] / w], [0, size[1] / h, -y * size[1] / h]], np.float32)
    return cv2.warpAffine(frame, m, size, flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def _zoomed(rect: Rect, zoom: float) -> Rect:
    x, y, w, h = rect
    return x + w * (1 - 1 / zoom) / 2, y + h * (1 - 1 / zoom) / 2, w / zoom, h / zoom


def compose_background(frame: np.ndarray, shot: Shot, t: float, zoom: float, kind: str) -> np.ndarray:
    src_h, src_w = frame.shape[:2]
    if kind == "face":
        return _cut_out(frame, framing.crop_rect(shot.faces_at(t)[0], OUT_W / OUT_H, src_w, src_h, zoom), (OUT_W, OUT_H))
    if kind == "split":
        half = OUT_H // 2
        faces = shot.faces_at(t)
        cells = [_cut_out(frame, framing.crop_rect(f, OUT_W / half, src_w, src_h, 1 + (zoom - 1) / 3, shot.panel_height), (OUT_W, half)) for f in faces]
        out = np.vstack(cells)
        out[half - 4:half + 4] = 255
        return out
    if kind == "stream" and shot.layout:
        top = webcam.cam_height(shot.layout)
        cam, game = (_zoomed(rect, 1 + (zoom - 1) / 3) for rect in webcam.panels(shot.layout, src_w, src_h))
        out = np.vstack([_cut_out(frame, cam, (OUT_W, top)), _cut_out(frame, game, (OUT_W, OUT_H - top))])
        out[top - 4:top + 4] = 255
        return out
    small = cv2.GaussianBlur(_cut_out(frame, ((src_w - src_h * 9 / 16) / 2, 0, src_h * 9 / 16, src_h), (OUT_W // 8, OUT_H // 8)), (0, 0), 7)
    out = (cv2.resize(small, (OUT_W, OUT_H), interpolation=cv2.INTER_LINEAR) * 0.55).astype(np.uint8)
    scale = min(OUT_W / src_w * 1.18, OUT_H * 0.7 / src_h)  # slightly wider than the screen: a bigger picture
    h, vis = int(src_h * scale), OUT_W / scale
    if vis > src_w:  # an upright video already has the right shape
        return _cut_out(frame, framing.crop_rect((0.5, 0.4, 0.0, 0.0), OUT_W / OUT_H, src_w, src_h, zoom), (OUT_W, OUT_H))
    top = (OUT_H - h) // 2 - 60
    out[top:top + h] = _cut_out(frame, ((src_w - vis) / 2, 0, vis, src_h), (OUT_W, h))
    return out


def render_short(
    source: Path,
    start: float,
    end: float,
    output: Path,
    thumbnail: Path,
    cues: Sequence[SubtitleCue],
    *,
    framing_mode: str = "crop",
    burn_captions: bool = True,
    music: bool = True,
    edit: Optional[Dict[str, Any]] = None,
    music_folder: Optional[Path] = None,
    webcam_layout: bool = True,
    overlay: Optional[Branding] = None,
) -> Dict[str, Any]:
    """Render source[start:end] as an edited vertical short. Returns facts about the result."""
    edit = edit or {}
    duration = max(1.0, end - start)
    src_w, src_h, fps = probe(source)

    audio = sound.decode(source, start, duration)
    # Judged on a wider stretch, because an edited video can go quiet for effect within the clip.
    before = min(start, SOUNDTRACK_CONTEXT)
    has_soundtrack = sound.has_soundtrack(sound.decode(source, start - before, before + duration + SOUNDTRACK_CONTEXT))
    music = music and not has_soundtrack
    timeline = TimeMap([(0.0, duration)] if has_soundtrack else sound.keep_ranges(audio, duration))
    total = timeline.duration
    words = [
        SubtitleCue(timeline.to_out(w.start - start), timeline.to_out(w.end - start), w.text)
        for w in timed_words(cues) if start - 0.05 <= w.start < end - 0.05
    ]
    words = cap.apply_fixes(words, edit.get("fixes") or [])

    upright = src_w < src_h * 0.75
    shots = [Shot(0.0, duration)] if upright else framing.analyze(source, start, duration, fps, webcam_layout)
    if framing_mode == "blur":
        shots = [Shot(s.start, s.end) for s in shots]
    beats = zoom_beats(words, timeline.cuts, [timeline.to_out(s.start) for s in shots[1:]], total)

    cards = cap.make_cards(words) if burn_captions else []
    emphasis = {cap.norm(w) for phrase in edit.get("emphasis") or [] for w in str(phrase).split() if len(cap.norm(w)) > 2}
    headline = cap.draw_headline(edit["hook_text"]) if edit.get("hook_text") else None
    emojis = []
    for at, char in cap.emoji_times(cap.make_cards(words), edit.get("emojis") or [], HEADLINE_SECONDS + 0.5):
        try:
            emojis.append((at, cap.draw_emoji(char)))
        except (ValueError, OSError):
            continue

    mood = edit.get("mood") if edit.get("mood") in MOODS else "calm"
    mixed = sound.apply_cuts(audio, timeline) if len(audio) else np.zeros((int(total * sound.RATE), 2), np.float32)
    if music:
        own = sound.pick_own_track(music_folder, mood, zlib.crc32(f"{source.name}{start:.0f}".encode())) if music_folder else None
        bed = sound.decode(own, 0, total + 1) if own else music_loop(mood)
        mixed = sound.add_music(mixed, bed if len(bed) else music_loop(mood))
    wav = output.with_suffix(".tmp.wav")
    sound.write_wav(wav, mixed)

    decoder = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{duration + 0.5:.3f}", "-i", str(source),
         "-vf", f"fps={fps}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], stdout=subprocess.PIPE)
    partial = output.with_suffix(".tmp.mp4")
    errors = output.with_suffix(".tmp.log")
    kinds: Dict[str, float] = {}

    def place(shot: Shot, what: str, height: int) -> float:
        y = text_y(shot, what, height)
        return overlay.make_room(what, y, height) if overlay else y

    try:
        with errors.open("wb") as log:
            encoder = subprocess.Popen(
                ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{OUT_W}x{OUT_H}", "-r", f"{fps}", "-i", "-",
                 "-i", str(wav), "-map", "0:v", "-map", "1:a",
                 "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                 "-c:v", "libx264", "-preset", "fast", "-crf", "20",
                 "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", str(sound.RATE), "-c:a", "aac", "-b:a", "160k",
                 "-shortest", "-movflags", "+faststart", str(partial)],
                stdin=subprocess.PIPE, stderr=log)
        assert decoder.stdout is not None and encoder.stdin is not None
        frame_bytes = src_w * src_h * 3
        frame: Optional[np.ndarray] = None
        position, card_no, drawn = -1, 0, {}
        for n in range(int(total * fps)):
            t = n / fps
            src_t = timeline.to_src(t)
            wanted = int(round(src_t * fps))
            while position < wanted:
                raw = decoder.stdout.read(frame_bytes)
                if len(raw) < frame_bytes:
                    break  # end of the source: hold the last picture
                position += 1
                frame = np.frombuffer(raw, np.uint8).reshape(src_h, src_w, 3)
            if frame is None:
                raise RuntimeError("The source video has no picture in this range.")
            shot = framing.shot_at(shots, position / fps)
            kinds[shot.kind] = kinds.get(shot.kind, 0.0) + 1 / fps
            canvas = compose_background(frame, shot, position / fps, zoom_at(beats, t), shot.kind)

            for at, picture in emojis:
                if at <= t < at + EMOJI_SECONDS:
                    age, left = t - at, at + EMOJI_SECONDS - t
                    cap.blend(canvas, picture, OUT_W / 2, place(shot, "emoji", picture.shape[0]) - 14 * np.sin(age * 5),
                              cap.pop(age, 0.22, 0.3), min(1.0, left / 0.15))
            while card_no < len(cards) and t >= cards[card_no].end:
                card_no += 1
            if card_no < len(cards) and cards[card_no].start <= t:
                card = cards[card_no]
                key = (card_no, card.active(t))
                if key not in drawn:
                    drawn = {key: cap.draw_card([w.text for w in card.words], key[1], emphasis)}
                cap.blend(canvas, drawn[key], OUT_W / 2, place(shot, "caption", drawn[key].shape[0]), cap.pop(t - card.start))
            if headline is not None and t < HEADLINE_SECONDS:
                left = HEADLINE_SECONDS - t
                cap.blend(canvas, headline, OUT_W / 2, place(shot, "headline", headline.shape[0]), cap.pop(t, 0.25, 0.85), min(1.0, left / 0.2))
            if overlay:  # last, so nothing covers it
                overlay.draw(canvas)
            if n == min(int(total * fps) - 1, int(fps)):
                cv2.imwrite(str(thumbnail), canvas, [cv2.IMWRITE_JPEG_QUALITY, 88])
            encoder.stdin.write(canvas.data)
        encoder.stdin.close()
        if encoder.wait() != 0:
            raise RuntimeError(f"Encoding failed: {errors.read_text(errors='ignore')[-500:]}")
        partial.replace(output)
    except BrokenPipeError:
        raise RuntimeError(f"Encoding failed: {errors.read_text(errors='ignore')[-500:]}")
    finally:
        decoder.kill()
        decoder.wait()
        for leftover in (wav, partial, errors):
            leftover.unlink(missing_ok=True)
    return {"duration": round(total, 1), "pauses_cut_seconds": round(duration - total, 1),
            "framing_seconds": {k: round(v, 1) for k, v in kinds.items()}, "shots": len(shots), "mood": mood if music else None}
