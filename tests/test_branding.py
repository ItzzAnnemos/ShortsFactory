"""The campaign's branding picture on every short."""
from __future__ import annotations

import io
import struct
import subprocess

import cv2
import numpy as np
import pytest
from PIL import Image

from app import config, job_store
from app.models.campaign import CampaignUpdate
from app.services import branding as store
from app.services import pipeline
from app.services.campaign_service import CampaignService
from app.shorts import branding
from app.shorts import captions as cap
from app.shorts.composer import render_short
from tests import test_api
from tests.helpers import make_campaign, make_job

client = test_api.client
BINARY = {"Content-Type": "application/octet-stream"}


def png(size=(400, 200), color=(255, 0, 0, 255), empty_edge=0, fmt="PNG"):
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    img.paste(color, (empty_edge, empty_edge, size[0] - empty_edge, size[1] - empty_edge))
    out = io.BytesIO()
    (img if fmt == "PNG" else img.convert("RGB")).save(out, fmt)
    return out.getvalue()


def send(client, data):
    return client.post("/api/branding", content=data, headers=BINARY)


def loaded(tmp_path, position, size="medium", data=None):
    path = tmp_path / "b.png"
    path.write_bytes(data or png())
    return branding.load(path, position, size)


def box(b):
    h, w = b.picture.shape[:2]
    return b.cx - w / 2, b.cy - h / 2, b.cx + w / 2, b.cy + h / 2


def test_logo_is_uploaded_and_shown(client):
    r = send(client, png())
    assert r.status_code == 200 and r.json()["position"] == "top"
    image = client.get(f"/api/branding/{r.json()['image']}")
    assert image.headers["content-type"] == "image/png" and Image.open(io.BytesIO(image.content)).size == (400, 200)
    preview = client.get(f"/api/branding/{r.json()['image']}/preview?position=bottom&size=large")
    assert preview.status_code == 200 and preview.headers["content-type"] == "image/jpeg"


def test_photoshop_file_named_png_becomes_a_real_png(client):
    w, h = 40, 20
    alpha = np.zeros((h, w), np.uint8)
    alpha[5:15, 10:30] = 255
    header = b"8BPS" + struct.pack(">H6xHIIHH", 1, 4, h, w, 8, 3) + struct.pack(">IIIH", 0, 0, 0, 0)
    r = send(client, header + b"\xff" * (3 * w * h) + alpha.tobytes())
    assert r.status_code == 200
    kept = Image.open(io.BytesIO(client.get(f"/api/branding/{r.json()['image']}").content))
    assert kept.format == "PNG" and kept.convert("RGBA").getchannel("A").getbbox() == (10, 5, 30, 15)


def test_a_picture_in_the_shape_of_the_screen_covers_it(client):
    assert send(client, png((1080, 1920))).json()["position"] == "full"


@pytest.mark.parametrize("data", [b"not a picture", png(fmt="JPEG"), png(color=(0, 0, 0, 0)), b""])
def test_only_a_png_with_something_on_it_is_accepted(client, data):
    assert send(client, data).status_code == 400
    assert not list(store.folder().iterdir())


def test_other_websites_cannot_send_one_and_size_is_limited(client, monkeypatch):
    assert client.post("/api/branding", content=png(), headers={"Content-Type": "text/plain"}).status_code == 400
    monkeypatch.setattr(store, "MAX_BYTES", 10)
    assert send(client, png()).status_code == 400


def test_campaign_keeps_changes_and_drops_the_overlay(client):
    image = send(client, png()).json()["image"]
    cid = client.post("/api/campaigns", json={"name": "C", "overlay": {"image": image, "position": "bottom_left", "size": "small", "shadow": True}}).json()["id"]
    assert client.get(f"/api/campaigns/{cid}").json()["overlay"] == {"image": image, "position": "bottom_left", "size": "small", "shadow": True}
    assert client.put(f"/api/campaigns/{cid}", json={"name": "D"}).json()["overlay"]["image"] == image
    assert client.put(f"/api/campaigns/{cid}", json={"overlay": {"image": image}}).json()["overlay"] == {
        "image": image, "position": "top", "size": "medium", "shadow": False}
    assert client.put(f"/api/campaigns/{cid}", json={"overlay": None}).json()["overlay"] is None


@pytest.mark.parametrize("overlay", [{"image": "../../config"}, {"image": "0" * 12}, {"position": "top"}])
def test_unknown_pictures_are_refused(client, overlay):
    assert client.post("/api/campaigns", json={"name": "C", "overlay": overlay}).status_code in (400, 422)


@pytest.mark.parametrize("position", ["top_left", "top", "top_right", "bottom_left", "bottom", "bottom_right"])
@pytest.mark.parametrize("size", ["small", "medium", "large"])
def test_logo_keeps_its_shape_and_stays_clear_of_the_edges(tmp_path, position, size):
    x0, y0, x1, y1 = box(loaded(tmp_path, position, size))
    assert (x1 - x0) / (y1 - y0) == pytest.approx(2, abs=0.05)
    assert x0 >= 40 and x1 <= 1040 and y0 >= 100 and y1 <= 1620  # the apps cover the rest with their own buttons


def test_empty_edges_of_a_logo_do_not_make_it_small(tmp_path):
    x0, _, x1, _ = box(loaded(tmp_path, "top", data=png((1000, 1000), empty_edge=400)))
    assert x1 - x0 == 200


@pytest.mark.parametrize("position", ["top_left", "top", "bottom_right", "full"])
def test_shadow_darkens_only_around_the_logo_and_moves_nothing(tmp_path, position):
    path = tmp_path / "w.png"
    path.write_bytes(png((1080, 1920) if position == "full" else (400, 200), (255, 255, 255, 255), empty_edge=300 if position == "full" else 0))
    plain, shaded = np.full((1920, 1080, 3), 220, np.uint8), np.full((1920, 1080, 3), 220, np.uint8)
    without, with_shadow = branding.load(path, position, "large"), branding.load(path, position, "large", shadow=True)
    without.draw(plain)
    with_shadow.draw(shaded)
    logo = plain == 255
    assert logo.any() and (shaded[logo] >= 253).all()  # the logo itself stays as it is
    assert shaded[~logo].min() < 140 and shaded[~logo].max() == 220
    for what in ("headline", "caption"):
        assert with_shadow.make_room(what, 800, 200) == without.make_room(what, 800, 200)


def test_text_moves_out_of_the_way_of_the_logo(tmp_path):
    top, bottom = loaded(tmp_path, "top", "large"), loaded(tmp_path, "bottom", "large")
    assert top.make_room("headline", 165, 160) - 160 / 2 + branding.EMPTY_EDGE["headline"] > box(top)[3]
    assert bottom.make_room("caption", 1440, 340) + 340 / 2 - branding.EMPTY_EDGE["caption"] < box(bottom)[1]
    assert top.make_room("caption", 1330, 220) == 1330 and bottom.make_room("headline", 330, 160) == 330
    full = loaded(tmp_path, "full", data=png((1080, 1920)))
    assert full.make_room("headline", 165, 160) == 165 and box(full) == (0, 0, 1080, 1920)


@pytest.mark.parametrize("position", ["top_left", "bottom_right", "full"])
def test_fast_drawing_looks_the_same_as_the_exact_one(tmp_path, position):
    img = Image.fromarray(np.random.default_rng(1).integers(0, 256, (640, 360, 4), np.uint8), "RGBA")  # every transparency
    out = io.BytesIO()
    img.save(out, "PNG")
    b = loaded(tmp_path, position, data=out.getvalue())
    frame = np.random.default_rng(2).integers(0, 256, (1920, 1080, 3), np.uint8)
    exact = frame.copy()
    cap.blend(exact, b.picture, b.cx, b.cy)
    b.draw(frame)
    assert np.abs(frame.astype(int) - exact).max() <= 2


def test_finished_short_shows_the_picture_from_first_to_last_frame(tmp_path):
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=10:d=3", "-f", "lavfi", "-i", "sine=duration=3",
                    "-shortest", "-pix_fmt", "yuv420p", str(src)], check=True)
    b = loaded(tmp_path, "top", "medium")
    render_short(src, 0.0, 3.0, tmp_path / "o.mp4", tmp_path / "o.jpg", [], overlay=b, music=False)
    video, frames = cv2.VideoCapture(str(tmp_path / "o.mp4")), []
    while True:
        ok, frame = video.read()
        if not ok:
            break
        frames.append(frame)
    for frame in (frames[0], frames[-1], cv2.imread(str(tmp_path / "o.jpg"))):
        blue, green, red = frame[int(b.cy), int(b.cx)].astype(int)
        assert red > 200 and blue < 60 and green < 60


def rendered_overlay(monkeypatch, campaign):
    seen = {}
    monkeypatch.setattr(pipeline, "render_short", lambda *a, **k: seen.update(k))
    make_job(campaign=campaign)
    job = job_store.load_job("job000000001")
    pipeline.render_job_clip("job000000001", job["clips"][0], config.DATA_DIR / "s.mp4", [])
    return seen["overlay"]


def test_clips_of_the_campaign_get_its_picture(client, monkeypatch):
    image = send(client, png()).json()["image"]
    campaign = make_campaign()
    CampaignService().update(campaign["id"], CampaignUpdate(overlay={"image": image, "position": "bottom"}))  # also when added later
    assert np.asarray(rendered_overlay(monkeypatch, campaign).picture).shape[2] == 4


def test_clips_without_a_picture_or_campaign_stay_as_they_are(monkeypatch):
    assert rendered_overlay(monkeypatch, make_campaign()) is None


def test_a_lost_picture_stops_the_clip_instead_of_leaving_it_unbranded(client, monkeypatch):
    image = send(client, png()).json()["image"]
    campaign = make_campaign(overlay={"image": image})
    store.path(image).unlink()
    with pytest.raises(RuntimeError, match="branding"):
        rendered_overlay(monkeypatch, campaign)
