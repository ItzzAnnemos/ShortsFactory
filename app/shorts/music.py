"""Original background music, synthesised here so there is nothing to license or claim.

Each mood is a four-chord loop with a soft pad, plucked notes, bass and light drums.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Dict, List, NamedTuple, Tuple

import numpy as np

from app.shorts.sound import RATE


class Mood(NamedTuple):
    bpm: int
    chords: Tuple[Tuple[int, ...], ...]  # MIDI notes
    pluck_steps: Tuple[int, ...]  # which eighth notes of a bar are plucked
    kick_beats: Tuple[int, ...]
    hats: bool
    pad: float
    pluck: float


MOODS: Dict[str, Mood] = {
    "calm": Mood(72, ((57, 60, 64, 67), (53, 57, 60, 64), (60, 64, 67, 71), (55, 59, 62, 67)), (0, 3, 6), (), False, 1.0, 0.7),
    "inspiring": Mood(84, ((60, 64, 67, 72), (55, 59, 62, 67), (57, 60, 64, 69), (53, 57, 60, 65)), (0, 2, 4, 6), (0, 2), False, 0.9, 0.8),
    "tense": Mood(92, ((45, 52, 57, 60), (45, 52, 57, 60), (41, 48, 53, 56), (43, 50, 55, 59)), (0, 1, 2, 3, 4, 5, 6, 7), (0, 2), True, 0.8, 0.6),
    "upbeat": Mood(106, ((60, 64, 67, 71), (57, 60, 64, 67), (53, 57, 60, 64), (55, 59, 62, 65)), (0, 3, 4, 7), (0, 1, 2, 3), True, 0.6, 0.9),
}


def _hz(note: float) -> float:
    return 440.0 * 2 ** ((note - 69) / 12)


def _add(track: np.ndarray, at: float, sound: np.ndarray, gain: float) -> None:
    """Add a sound, wrapping its tail to the start so the loop is seamless."""
    i = int(at * RATE) % len(track)
    for k in range(0, len(sound), len(track)):
        part = sound[k:k + len(track)]
        idx = (np.arange(len(part)) + i) % len(track)
        track[idx] += part * gain


def _pad_note(note: int, seconds: float) -> np.ndarray:
    t = np.arange(int((seconds + 0.9) * RATE)) / RATE
    wave = np.zeros_like(t)
    for detune in (-0.06, 0.05):
        f = _hz(note + detune)
        for h in range(1, 6):
            wave += np.sin(2 * np.pi * f * h * t + h) / h ** 2.1
    attack, release = np.clip(t / 0.5, 0, 1), np.clip((seconds + 0.9 - t) / 0.9, 0, 1)
    return wave * attack * release * (1 + 0.08 * np.sin(2 * np.pi * 0.3 * t))


def _pluck_note(note: int) -> np.ndarray:
    t = np.arange(int(1.4 * RATE)) / RATE
    f = _hz(note)
    wave = sum(np.sin(2 * np.pi * f * h * t) * np.exp(-t * (3.2 + 2.2 * h)) / h ** 1.3 for h in range(1, 7))
    return wave * np.clip(t / 0.004, 0, 1)


def _kick() -> np.ndarray:
    t = np.arange(int(0.28 * RATE)) / RATE
    return np.sin(2 * np.pi * (48 * t + 9 * (1 - np.exp(-t * 32)))) * np.exp(-t * 15)


def _hat(rng: np.random.Generator) -> np.ndarray:
    t = np.arange(int(0.05 * RATE)) / RATE
    noise = rng.standard_normal(len(t))
    return np.diff(noise, prepend=0.0) * np.exp(-t * 95)


@lru_cache(maxsize=8)
def music_loop(mood: str) -> np.ndarray:
    """A seamless stereo loop (four bars, played twice with variation) for a mood."""
    m = MOODS.get(mood) or MOODS["calm"]
    rng = np.random.default_rng(7)
    beat = 60.0 / m.bpm
    bar = 4 * beat
    total = int(round(bar * len(m.chords) * 2 * RATE))
    pad, pluck, low, drums = (np.zeros(total) for _ in range(4))
    for b in range(len(m.chords) * 2):
        chord, t0 = m.chords[b % len(m.chords)], b * bar
        for note in chord:
            _add(pad, t0, _pad_note(note + 12, bar), 0.10 * m.pad)
        bass = _pad_note(chord[0] - 12, bar)
        _add(low, t0, bass, 0.10)  # phone speakers barely play bass: keep it light
        order: List[int] = list(chord) + [chord[1] + 12, chord[2] + 12]
        for k, step in enumerate(m.pluck_steps):
            note = order[(k * 2 + b) % len(order)] + 12
            _add(pluck, t0 + step * beat / 2, _pluck_note(note), 0.55 * m.pluck * (1.0 if step % 4 == 0 else 0.72))
        for k in m.kick_beats:
            _add(drums, t0 + k * beat, _kick(), 0.30)
        if m.hats:
            for k in range(8):
                _add(drums, t0 + k * beat / 2, _hat(rng), 0.07 if k % 2 else 0.035)
    stereo = np.stack([pad + pluck * 0.85, pad * 0.94 + pluck * 1.1], axis=1)
    # Room: circular convolution keeps the loop seamless.
    n = int(1.6 * RATE)
    decay = np.exp(-np.arange(n) / RATE * 3.6)
    for ch in range(2):
        room = np.zeros(total)
        room[:n] = rng.standard_normal(n) * decay
        wet = np.fft.irfft(np.fft.rfft(stereo[:, ch]) * np.fft.rfft(room), total)
        stereo[:, ch] += 0.30 * wet * np.std(stereo[:, ch]) / (np.std(wet) + 1e-9)
    stereo += (low + drums)[:, None]
    return (stereo / np.abs(stereo).max() * 0.8).astype(np.float32)
