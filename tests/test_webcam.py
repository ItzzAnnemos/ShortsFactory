"""Streams: a small fixed webcam on top of a game that fills the picture."""
from __future__ import annotations

import shutil
import subprocess

import numpy as np
import pytest

from app.shorts import captions, framing, webcam
from app.shorts.composer import OUT_H, OUT_W, compose_background, text_y
from app.shorts.framing import Shot

W, H = webcam.SAMPLE_SIZE
FACES = [(0.79, 0.33, 0.04, 0.065), (0.87, 0.35, 0.05, 0.09)]


def scene(n, box=(680, 106, 266, 148), bar=0, seed=1):
    """n pictures: a game that keeps changing, a webcam whose room stays the same, and an optional browser bar."""
    rng = np.random.default_rng(seed)
    room = np.full((H, W, 3), 40, np.uint8)
    room[::40] = 90  # shelves behind the streamer
    frames = []
    for _ in range(n):
        game = np.kron(rng.integers(0, 255, (H // 60 + 1, W // 60 + 1, 3), np.uint8), np.ones((60, 60, 1), np.uint8))[:H, :W]
        game = np.roll(game, tuple(rng.integers(0, 60, 2)), (0, 1)).copy()  # the player moves around
        if box:
            x, y, w, h = box
            game[y:y + h, x:x + w] = room[y:y + h, x:x + w]
        game[:bar] = 20
        frames.append(game)
    return frames


@pytest.mark.parametrize("box", [(680, 106, 266, 148), (0, 392, 266, 148), (694, 0, 266, 200)])
def test_webcam_is_found_anywhere_including_against_the_border(box):
    x, y, w, h = box
    faces = [((x + w * 0.5) / W, (y + h * 0.4) / H, 0.05, 0.09)]
    layout = webcam.find_layout(scene(20, box), [faces] * 20)
    assert layout is not None
    assert np.allclose(np.array(layout.box) * (W, H, W, H), box, atol=4)


def test_browser_bar_is_trimmed_off_the_game():
    layout = webcam.find_layout(scene(20, bar=33), [FACES] * 20)
    assert layout.game_top * H == pytest.approx(33, abs=2) and layout.game_bottom == pytest.approx(1.0, abs=0.01)


def test_ordinary_videos_have_no_webcam():
    assert webcam.find_layout(scene(20, box=None), [FACES] * 20) is None  # faces, but no fixed rectangle around them
    assert webcam.find_layout(scene(20), [[]] * 20) is None  # a rectangle without a person
    assert webcam.find_layout(scene(20), [[(0.8, 0.35, 0.2, 0.4)]] * 20) is None  # a normal close-up
    still = [scene(1)[0]] * 20
    assert webcam.find_layout(still, [FACES] * 20) is None  # nothing changes around it: a picture on a wall, not a stream


def test_webcam_must_be_on_screen_in_the_shot():
    layout = webcam.find_layout(scene(20), [FACES] * 20)
    assert webcam.visible(scene(1, seed=9)[0], layout) and not webcam.visible(scene(1, box=None, seed=9)[0], layout)


def test_short_shows_the_whole_group_above_the_game_and_never_the_webcam_twice():
    layout = webcam.find_layout(scene(20, bar=33), [FACES] * 20)
    cam, game = webcam.panels(layout, 1920, 1080)
    x, y, w, h = cam
    bx, by, bw, bh = layout.box
    assert bx * 1920 - 4 <= x and x + w <= (bx + bw) * 1920 + 4 and by * 1080 - 4 <= y and y + h <= (by + bh) * 1080 + 4
    assert x <= (0.79 - 0.02) * 1920 and x + w >= (0.87 + 0.025) * 1920  # both people
    assert game[0] + game[2] <= bx * 1920 + 1 and game[1] >= 33 * 2 - 4
    top = webcam.cam_height(layout)
    assert game[2] / game[3] == pytest.approx(OUT_W / (OUT_H - top), rel=0.01)

    frame = np.zeros((1080, 1920, 3), np.uint8)
    frame[int(by * 1080):int((by + bh) * 1080), int(bx * 1920):int((bx + bw) * 1920)] = (0, 0, 255)
    out = compose_background(frame, Shot(0, 1, "stream", layout=layout), 0.0, 1.0, "stream")
    assert out.shape == (OUT_H, OUT_W, 3)
    red = (out[..., 2] > 200) & (out[..., 1] < 60)
    assert red[: top - 10].mean() > 0.97 and red[top + 10:].mean() < 0.01


def test_wide_group_keeps_everyone_in_the_picture():
    faces = [(0.735, 0.33, 0.04, 0.07), (0.96, 0.33, 0.04, 0.07)]
    layout = webcam.find_layout(scene(20), [faces] * 20)
    x, _, w, _ = webcam.panels(layout, 1920, 1080)[0]
    assert x <= 0.72 * 1920 and x + w >= 0.975 * 1920


def test_samples_come_from_around_the_clip():
    times = webcam.sample_times(1000, 40, 7200)
    assert len(times) == webcam.SAMPLES and 1000 - webcam.AROUND <= times[0] < times[-1] <= 1040 + webcam.AROUND
    assert min(webcam.sample_times(5, 30, 60)) >= 0 and max(webcam.sample_times(5, 30, 60)) < 60


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_layout_survives_game_cuts_and_ends_when_the_webcam_leaves(tmp_path, monkeypatch):
    layout = webcam.find_layout(scene(20), [FACES] * 20)
    monkeypatch.setattr(webcam, "look", lambda *a: layout)
    first, second = scene(2, seed=3)
    pictures = [first] * 20 + [second] * 20 + [np.full((H, W, 3), 200, np.uint8)] * 20
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", "10", "-i", "-", "-pix_fmt", "yuv420p", str(src)],
                   input=np.array(pictures).tobytes(), check=True)
    shots = framing.analyze(src, 0.0, 6.0, 10.0)
    assert [s.kind for s in shots] == ["stream", "wide"]
    assert shots[0].end == pytest.approx(4.0, abs=0.15)


def test_text_never_covers_the_faces_and_never_overlaps():
    shot = Shot(0, 1, "stream", layout=webcam.find_layout(scene(20), [FACES] * 20))
    seam = webcam.cam_height(shot.layout)

    def rows(what, picture):  # first and last row of the screen with something visible in it
        used = np.flatnonzero(picture[..., 3].max(axis=1) > 0.5)
        top = text_y(shot, what, picture.shape[0]) - picture.shape[0] / 2
        return top + used[0], top + used[-1]

    one = rows("caption", captions.draw_card(["Oh", "France"], 1, set()))
    two = rows("caption", captions.draw_card(["Where's", "where", "we"], 1, set()))
    head = rows("headline", captions.draw_headline("Two streamers find a stray dog in a completely empty factory town"))
    emoji = rows("emoji", captions.draw_emoji("\U0001f525"))
    assert two[1] - two[0] > 1.5 * (one[1] - one[0])  # really two lines
    assert seam < one[0] and seam < two[0]
    assert two[1] < head[0] and two[1] < emoji[0] and head[1] < OUT_H - 500


def test_webcam_is_not_searched_when_the_video_is_no_stream(monkeypatch, tmp_path):
    def fail(*a):
        raise AssertionError("searched")

    monkeypatch.setattr(webcam, "look", fail)
    broken = tmp_path / "x.mp4"
    broken.write_bytes(b"x")
    assert all(s.kind != "stream" for s in framing.analyze(broken, 0.0, 1.0, 10.0, webcam_layout=False))
