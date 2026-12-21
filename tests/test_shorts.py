from __future__ import annotations

import json
import shutil
import subprocess

import cv2
import numpy as np
import pytest

from app.shorts import captions, framing, sound
from app.shorts.composer import render_short, zoom_beats
from app.shorts.music import MOODS, music_loop
from app.shorts.timeline import TimeMap
from app.video_processor import SubtitleCue

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def words(text, start=0.0, step=0.3):
    return [SubtitleCue(start + i * step, start + (i + 1) * step, w) for i, w in enumerate(text.split())]


# ---- timeline ----
def test_timeline_maps_both_ways_around_a_removed_pause():
    tm = TimeMap([(0.0, 2.0), (5.0, 8.0)])
    assert tm.duration == 5.0 and tm.cuts == [2.0]
    assert tm.to_out(1.0) == 1.0 and tm.to_out(3.5) == 2.0 and tm.to_out(6.0) == 3.0 and tm.to_out(99) == 5.0
    assert tm.to_src(1.0) == 1.0 and tm.to_src(3.0) == 6.0


# ---- captions ----
def test_cards_are_short_and_follow_sentences_and_pauses():
    ws = words("You cannot change people. Let them go") + words("right now", start=9.0)
    assert [[w.text for w in c.words] for c in captions.make_cards(ws)] == [
        ["You", "cannot", "change"], ["people."], ["Let", "them", "go"], ["right", "now"]]


def test_fillers_and_stutters_are_not_shown_but_real_repeats_are():
    cards = captions.make_cards(words("I I I um think no no no"))
    assert " ".join(w.text for c in cards for w in c.words) == "I think no no no"


def test_restarted_phrases_are_shown_once():
    def shown(text):
        return " ".join(w.text for c in captions.make_cards(words(text)) for w in c.words)

    assert shown("Is that a Is that a Is that a rest stop?") == "Is that a rest stop?"
    assert shown("I mean, if I'm if I'm driving on that road") == "I mean, if I'm driving on that road"
    assert shown("I I would I would fear for my life") == "I would fear for my life"
    assert shown("no way no way no way!") == "no way no way no way!"  # excitement, not a stumble
    assert shown("Let's go! Let's go!") == "Let's go! Let's go!"


def test_spoken_word_is_tracked():
    card = captions.make_cards(words("let them go"))[0]
    assert [card.active(t) for t in (0.0, 0.35, 0.7)] == [0, 1, 2]


def test_highlight_moves_with_the_active_word():
    a, b = (captions.draw_card(["LEFT", "RIGHT"], i, set()) for i in (0, 1))

    def yellow_center(img):  # BGRA, premultiplied
        ys, xs = np.where((img[..., 2] > 240) & (img[..., 1] > 200) & (img[..., 0] < 40))
        return xs.mean()

    assert yellow_center(a) < a.shape[1] / 2 < yellow_center(b)


def test_headline_does_not_leave_one_word_on_its_own_line():
    def boxes(img):  # white boxes, one per line: count the runs of rows that contain them
        return round((img[..., 3].max(axis=1) > 0.9).sum() / 90)

    assert boxes(captions.draw_headline("Convinced the game is rigged against them")) == 2


def test_long_words_fit_the_screen():
    img = captions.draw_card(["INTERNATIONALIZATION"], 0, set())
    columns = np.where(img[..., 3].max(axis=0) > 0.9)[0]
    assert columns.min() > 0 and columns.max() < img.shape[1] - 1 and img.shape[1] <= 1080


def test_emojis_appear_on_their_word_and_never_crowd():
    cards = captions.make_cards(words("the rocket is fast and the money is huge", step=1.0))
    moments = [{"word": "rocket", "emoji": "🚀"}, {"word": "fast", "emoji": "💨"}, {"word": "huge", "emoji": "💰"}, {"word": "absent", "emoji": "❌"}]
    assert captions.emoji_times(cards, moments, not_before=0.5) == [(1.0, "🚀"), (8.0, "💰")]


# ---- framing ----
def face(x, h=0.2):
    return (x, 0.4, 0.1, h)


def test_one_person_is_followed_and_held_still():
    shot = framing.plan_shot(0, 3, [(i / 6, [face(0.5 + 0.01 * (i % 2))]) for i in range(18)])
    assert shot.kind == "face" and shot.faces_at(0.1) == shot.faces_at(2.5)


def test_people_far_apart_are_split_and_close_together_share_a_crop():
    apart = framing.plan_shot(0, 2, [(i / 6, [face(0.8), face(0.15)]) for i in range(12)])
    assert apart.kind == "split" and [round(f[0], 2) for f in apart.faces_at(1)] == [0.15, 0.8]
    close = framing.plan_shot(0, 2, [(i / 6, [face(0.45), face(0.58)]) for i in range(12)])
    assert close.kind == "face" and close.faces_at(1)[0][0] == pytest.approx(0.515)


def test_small_background_faces_are_ignored_and_no_face_shows_everything():
    assert framing.plan_shot(0, 2, [(i / 6, [face(0.6, 0.3), face(0.1, 0.05)]) for i in range(12)]).kind == "face"
    assert framing.plan_shot(0, 2, [(i / 6, []) for i in range(12)]).kind == "wide"


def test_person_without_a_visible_face_is_followed():
    faces = [(i / 6, []) for i in range(18)]
    bodies = [(i / 6, [(0.2 + i * 0.03, 0.4, 0.1, 0.15)]) for i in range(18)]
    shot = framing.plan_shot(0, 3, faces, bodies=bodies)
    assert shot.kind == "face" and shot.faces_at(0.3)[0][0] < 0.35 < 0.55 < shot.faces_at(2.7)[0][0]


def test_split_screen_never_shows_the_same_person_twice():
    for gap, size in ((0.22, 0.16), (0.3, 0.3), (0.45, 0.2), (0.6, 0.12)):
        pair = [face(0.5 - gap / 2, size), face(0.5 + gap / 2, size)]
        shot = framing.plan_shot(0, 2, [(i / 6, pair) for i in range(12)])
        if shot.kind != "split":
            continue
        for me, other in ((pair[0], pair[1]), (pair[1], pair[0])):
            x, _, w, _ = framing.crop_rect(me, 9 / 8, 1920, 1080, 1.0, shot.panel_height)
            assert not x <= other[0] * 1920 <= x + w, (gap, size)
    assert shot.kind == "split"  # people far apart are still split


@pytest.mark.skipif(not framing.PERSON_MODEL_PATH.exists(), reason="model missing")
def test_person_detector_ignores_an_empty_picture():
    assert framing.PersonDetector().find(np.full((360, 640, 3), 90, np.uint8)) == []


def test_crop_always_stays_inside_the_picture():
    for x in (0.0, 0.5, 1.0):
        for zoom in (1.0, 1.3):
            rx, ry, w, h = framing.crop_rect((x, 0.05, 0.1, 0.2), 9 / 16, 1920, 1080, zoom)
            assert rx >= 0 and ry >= 0 and rx + w <= 1920.01 and ry + h <= 1080.01 and w / h == pytest.approx(9 / 16)


def test_zooms_start_on_sentences_but_not_too_often():
    ws = words("One. Two. Three. Four. Five. Six. Seven.", step=1.0)
    times = [t for t, _ in zoom_beats(ws, [], [], 7.0)]
    assert times == [0.0, 3.0, 6.0]


# ---- sound ----
def tone(seconds, level=0.3):
    t = np.arange(int(seconds * sound.RATE)) / sound.RATE
    return np.repeat((np.sin(2 * np.pi * 220 * t) * level).astype(np.float32)[:, None], 2, axis=1)


def test_long_pauses_are_shortened_and_short_ones_kept():
    audio = np.vstack([tone(2), tone(1.5, 0), tone(2), tone(0.3, 0), tone(1)])
    ranges = sound.keep_ranges(audio, len(audio) / sound.RATE)
    assert len(ranges) == 2
    assert TimeMap(ranges).duration == pytest.approx(6.8 - 1.5 + 2 * sound.KEEP_AROUND_PAUSE, abs=0.06)


def test_cut_audio_matches_the_timeline_length():
    tm = TimeMap([(0.0, 1.0), (2.0, 2.5)])
    assert len(sound.apply_cuts(tone(3), tm)) == int(1.5 * sound.RATE)


def test_music_stays_far_below_the_voice():
    speech = np.vstack([tone(4), tone(1, 0), tone(4)])
    bed = sound.add_music(speech, music_loop("calm")) - speech
    level = lambda a: 20 * np.log10(np.sqrt((a ** 2).mean()) + 1e-9)  # noqa: E731
    under = level(bed[sound.RATE:3 * sound.RATE])
    assert -30 < under - level(speech[: 4 * sound.RATE]) < -18


def test_music_is_left_out_when_the_video_has_its_own_soundtrack():
    speech = np.vstack([tone(2), tone(1, 0.0005), tone(2), tone(1, 0.0005)])
    assert not sound.has_soundtrack(speech)
    assert sound.has_soundtrack(np.clip(speech + tone(6, 0.08), -1, 1))
    assert not sound.has_soundtrack(tone(6, 0)) and not sound.has_soundtrack(tone(0))


@pytest.mark.parametrize("mood", sorted(MOODS))
def test_every_mood_loops_without_a_click(mood):
    loop = music_loop(mood)
    assert np.isfinite(loop).all() and 0.5 < np.abs(loop).max() <= 0.81
    seam = np.abs(loop[0] - loop[-1]).max()
    assert seam <= np.abs(np.diff(loop, axis=0)).max() * 1.5


def test_own_tracks_are_preferred_by_mood(tmp_path):
    assert sound.pick_own_track(tmp_path / "missing", "calm", 1) is None
    for n in ("calm-piano.mp3", "drums.mp3", "notes.txt"):
        (tmp_path / n).write_bytes(b"x")
    assert sound.pick_own_track(tmp_path, "calm", 5).name == "calm-piano.mp3"
    assert sound.pick_own_track(tmp_path, "tense", 0).suffix == ".mp3"


# ---- the finished file ----
@needs_ffmpeg
def test_finished_short_has_captions_headline_and_sound(tmp_path):
    src, out = tmp_path / "src.mp4", tmp_path / "out.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=0x404040:s=640x360:d=9:r=10", "-f", "lavfi", "-i",
                    "aevalsrc='0.3*sin(2*PI*220*t)*(lt(t,4)+gt(t,6))':d=9:s=48000", "-shortest", str(src)], check=True)
    cues = [SubtitleCue(0.5, 1.5, "First."), SubtitleCue(7.0, 8.0, "Last.")]
    facts = render_short(src, 0.0, 9.0, out, tmp_path / "out.jpg", cues, edit={"hook_text": "Watch this", "mood": "upbeat"})
    assert facts["pauses_cut_seconds"] == pytest.approx(1.74, abs=0.15)
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,duration", "-of", "json", str(out)],
                                     capture_output=True, text=True).stdout)["streams"]
    video, audio = (next(s for s in info if s["codec_type"] == k) for k in ("video", "audio"))
    assert (video["width"], video["height"]) == (1080, 1920)
    assert float(video["duration"]) == pytest.approx(facts["duration"], abs=0.25) == pytest.approx(float(audio["duration"]), abs=0.5)

    def frame(t):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(out), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                             capture_output=True, check=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(1920, 1080, 3)

    def yellow(img):
        return int(((img[..., 2] > 200) & (img[..., 1] > 170) & (img[..., 0] < 90)).sum())

    cut = facts["pauses_cut_seconds"]
    assert yellow(frame(1.0)) > 2000 and yellow(frame(7.5 - cut)) > 2000  # captions, also right after the cut pause
    assert yellow(frame(3.5)) == 0
    assert (frame(1.0)[250:420] > 240).all(axis=2).sum() > 20000  # headline box
    assert (frame(4.0)[250:420] > 240).all(axis=2).sum() == 0
    assert cv2.imread(str(tmp_path / "out.jpg")).shape == (1920, 1080, 3)
    assert not list(tmp_path.glob("*.tmp.*"))


@needs_ffmpeg
def test_video_with_its_own_soundtrack_keeps_its_pauses_and_gets_no_music(tmp_path):
    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:d=40:r=10", "-f", "lavfi", "-i",
                    "aevalsrc='0.2*sin(2*PI*220*t)*(lt(t,17)+gt(t,19))':d=40:s=48000", "-shortest", str(src)], check=True)
    facts = render_short(src, 14.0, 22.0, tmp_path / "o.mp4", tmp_path / "o.jpg", [])  # two silent seconds for effect
    assert (facts["pauses_cut_seconds"], facts["mood"]) == (0, None)


@needs_ffmpeg
def test_silent_video_still_renders(tmp_path):
    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:d=3:r=10", str(src)], check=True)
    facts = render_short(src, 0.0, 3.0, tmp_path / "o.mp4", tmp_path / "o.jpg", [])
    assert facts["duration"] == 3.0 and facts["framing_seconds"] == {"wide": pytest.approx(3.0, abs=0.1)}


def test_caption_fixes_replace_misheard_words():
    fixed = captions.apply_fixes(words("a 7 foot 400B powerliffter."), [{"heard": "400b", "correct": "400-lb"}, {"heard": "powerliffter", "correct": "powerlifter"}])
    assert " ".join(w.text for w in fixed) == "a 7 foot 400-lb powerlifter."


def test_combined_emoji_are_drawn_whole_or_not_at_all(monkeypatch):
    """Flags and skin tones are several characters; without text shaping they fall apart into letters and blocks."""
    monkeypatch.setattr(captions, "SHAPING", False)
    for combined in ("🇨🇦", "👍🏽", "👨‍👩‍👧"):
        with pytest.raises(ValueError):
            captions.draw_emoji(combined)
    assert captions.draw_emoji("❤️").shape == captions.draw_emoji("🐕").shape
