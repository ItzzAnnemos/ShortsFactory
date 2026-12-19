"""Sound for a short: cuts dead air, adds quiet background music that dips under speech."""
from __future__ import annotations

import subprocess
import wave
from pathlib import Path
from typing import List, Optional, Sequence

import numpy as np

from app.shorts.timeline import Range, TimeMap

RATE = 48000
_WINDOW = 0.02  # seconds per loudness measurement
MIN_PAUSE = 0.45  # shorter pauses are natural rhythm
KEEP_AROUND_PAUSE = 0.13  # silence kept on each side of a cut
MUSIC_BELOW_SPEECH_DB = 21.0


def decode(source: Path, start: float = 0.0, duration: Optional[float] = None) -> np.ndarray:
    """Decode audio to float32 stereo, shape (samples, 2). Empty when the file has no audio."""
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}"]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    proc = subprocess.run(cmd + ["-i", str(source), "-vn", "-ac", "2", "-ar", str(RATE), "-f", "f32le", "-"], capture_output=True)
    return np.frombuffer(proc.stdout, np.float32).reshape(-1, 2).copy()


def _levels(audio: np.ndarray) -> np.ndarray:
    """Loudness in dB for each 20 ms window."""
    size = int(RATE * _WINDOW)
    mono = audio.mean(axis=1)
    mono = mono[: len(mono) // size * size].reshape(-1, size)
    return 20 * np.log10(np.sqrt((mono ** 2).mean(axis=1)) + 1e-7)


def keep_ranges(audio: np.ndarray, duration: float) -> List[Range]:
    """Source ranges left after shortening long pauses. Seconds are relative to the audio's start."""
    if len(audio) < RATE:
        return [(0.0, duration)]
    levels = _levels(audio)
    quiet = levels < np.percentile(levels, 90) - 27
    ranges: List[Range] = []
    at, i = 0.0, 0
    while i < len(quiet):
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < len(quiet) and quiet[j]:
            j += 1
        a, b = i * _WINDOW, j * _WINDOW
        if b - a >= MIN_PAUSE:
            cut_from = 0.0 if i == 0 else a + KEEP_AROUND_PAUSE
            cut_to = min(duration, b) if j == len(quiet) else b - KEEP_AROUND_PAUSE
            if cut_from > at:
                ranges.append((at, cut_from))
            at = cut_to
        i = j
    if duration - at > 0.05:
        ranges.append((at, duration))
    return ranges or [(0.0, duration)]


def apply_cuts(audio: np.ndarray, timeline: TimeMap) -> np.ndarray:
    """Join the kept ranges, with tiny fades so cuts don't click."""
    fade = int(RATE * 0.006)
    ramp = np.linspace(0, 1, fade, dtype=np.float32)[:, None]
    parts = []
    for a, b in timeline.ranges:
        n = int(round(b * RATE)) - int(round(a * RATE))
        part = audio[int(round(a * RATE)):int(round(b * RATE))].copy()
        if len(part) < n:
            part = np.vstack([part, np.zeros((n - len(part), 2), np.float32)])
        if n > 2 * fade:
            part[:fade] *= ramp
            part[-fade:] *= ramp[::-1]
        parts.append(part)
    return np.vstack(parts)


def has_soundtrack(audio: np.ndarray) -> bool:
    """True when the video already has music or constant background sound, so more music would clash.

    A bare voice drops far down between words (34 dB or more in podcasts); a soundtrack fills those gaps (13-17 dB).
    """
    levels = _levels(audio) if len(audio) >= RATE else np.array([])
    if not len(levels) or np.percentile(levels, 90) < -50:
        return False
    return float(np.percentile(levels, 90) - np.percentile(levels, 10)) < 25.0


def add_music(speech: np.ndarray, music: np.ndarray) -> np.ndarray:
    """Mix music well below the voice; it rises a little when nobody is talking."""
    if not len(speech) or not len(music):
        return speech
    bed = np.tile(music, (len(speech) // len(music) + 1, 1))[: len(speech)].copy()
    levels = _levels(speech)
    if not len(levels):
        return speech
    loud = float(np.percentile(levels, 80))
    target = max(loud, -45.0) - MUSIC_BELOW_SPEECH_DB
    bed *= 10 ** ((target - 20 * np.log10(np.sqrt((bed ** 2).mean()) + 1e-7)) / 20)

    talking = (levels > loud - 18).astype(np.float32)
    kernel = np.hanning(27)
    talking = np.convolve(np.pad(talking, 13, mode="edge"), kernel / kernel.sum(), mode="valid")
    gain_db = 3.0 - 6.0 * talking  # +3 dB in gaps, -3 dB under speech
    positions = np.arange(len(levels)) * _WINDOW * RATE
    bed *= (10 ** (np.interp(np.arange(len(speech)), positions, gain_db) / 20)).astype(np.float32)[:, None]

    fade_in, fade_out = min(len(bed), RATE // 3), min(len(bed), int(RATE * 1.2))
    bed[:fade_in] *= np.linspace(0, 1, fade_in, dtype=np.float32)[:, None]
    bed[-fade_out:] *= np.linspace(1, 0, fade_out, dtype=np.float32)[:, None]
    return np.clip(speech + bed, -1.0, 1.0).astype(np.float32)


def write_wav(path: Path, audio: np.ndarray) -> None:
    with wave.open(str(path), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


def pick_own_track(folder: Path, mood: str, seed: int) -> Optional[Path]:
    """Choose one of the user's own tracks; files with the mood in their name are preferred."""
    files: Sequence[Path] = sorted(p for p in folder.glob("*") if p.suffix.lower() in (".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac")) \
        if folder.is_dir() else []
    matching = [p for p in files if mood.lower() in p.stem.lower()] or files
    return matching[seed % len(matching)] if matching else None
