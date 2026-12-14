"""A poster framed across the 180th meridian (issue #749).

The bounds are continuous longitudes, ``west < east``, either edge possibly
past ±180° (``west 170, east 190`` is a box centred on the date line). The
server normalises a box once (``tile_stitcher.normalise_bounds``), wraps tile
x indices when fetching, and projects pins and route lines by whole turns
relative to the frame's centre.
"""
from __future__ import annotations

import io
import json
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import api.geo as geo_module
import api.poster as poster_module
import models.db as db_module
import src.poster.poster_renderer as renderer_module
import src.poster.tile_stitcher as tile_stitcher
from api.deps import get_current_user
from api.poster import router as poster_router
from models.project_db import DBPosterJob, DBProject
from models.user import UserInfo

# A box centred on the date line, around Fiji.
_CROSSING = {"north": -10.0, "south": -20.0, "west": 170.0, "east": 190.0}


def _box(west, east, north=-10.0, south=-20.0):
    return {"north": north, "south": south, "west": west, "east": east}


# ── normalise_bounds ─────────────────────────────────────────────────────────

class TestNormaliseBounds:
    def test_a_box_past_minus_180_is_shifted_by_one_turn(self):
        assert tile_stitcher.normalise_bounds(_box(-190.0, -170.0)) == _CROSSING

    def test_west_greater_than_east_is_read_as_crossing(self):
        assert tile_stitcher.normalise_bounds(_box(170.0, -170.0)) == _CROSSING

    def test_a_box_inside_the_world_is_unchanged(self):
        paris = {"north": 48.9, "south": 48.8, "east": 2.4, "west": 2.3}
        assert tile_stitcher.normalise_bounds(paris) == paris
        world = _box(-180.0, 180.0, 85.0, -85.0)
        assert tile_stitcher.normalise_bounds(world) == world

    @pytest.mark.parametrize("bounds, rule", [
        (_box(170.0, 190.0, north=-20.0, south=-20.0), "south"),
        (_box(170.0, 190.0, north=-25.0, south=-20.0), "south"),
        (_box(170.0, 170.0), "west"),
        (_box(170.0, 190.0, north=91.0), "latitude"),
        (_box(170.0, 190.0, south=-90.5), "latitude"),
        (_box(-200.0, 170.0), "360"),
    ])
    def test_an_invalid_box_raises_naming_the_rule(self, bounds, rule):
        with pytest.raises(ValueError, match=rule):
            tile_stitcher.normalise_bounds(bounds)

    def test_a_whole_world_box_with_a_non_integer_centre_is_exactly_360(self):
        """R1-1: the app caps a frame at 360°, centred anywhere; the shift
        alone can push its width one float step past 360."""
        c = -0.1
        for west, east in ((-180.1, 179.9), (c - 180.0, c + 180.0)):
            out = tile_stitcher.normalise_bounds(_box(west, east, 80.0, -80.0))
            assert -180.0 <= out["west"] < 180.0
            assert out["east"] - out["west"] == 360.0


# ── Tiles ────────────────────────────────────────────────────────────────────

def test_tile_range_runs_past_the_last_tile_for_a_crossing_box():
    z = 5
    x_min, x_max, _, _ = tile_stitcher.tile_range_for_bounds(
        _CROSSING, z, 256)
    assert x_min <= 2 ** z - 1 < x_max


def test_tile_range_still_clamps_a_box_ending_on_180_and_warns(caplog):
    """R1-5: a video sheet piece ending exactly at east = 180.0 gives, from
    zoom 15 up, an unclamped x_max of 2**zoom."""
    z = 16
    bounds = {"north": 10.0, "south": 9.99, "west": 179.99, "east": 180.0}
    with caplog.at_level(logging.WARNING, logger=tile_stitcher.__name__):
        _, x_max, _, _ = tile_stitcher.tile_range_for_bounds(
            bounds, z, tile_stitcher.DEFAULT_TILE_SIZE)
    assert x_max == 2 ** z - 1
    assert any(r.levelno == logging.WARNING and str(z) in r.getMessage()
               for r in caplog.records)


def _id_png(x: int, y: int) -> bytes:
    """A 256 px tile whose blue channel names it."""
    buf = io.BytesIO()
    Image.new("RGB", (256, 256), (0, 0, 40 + (x * 53 + y * 97) % 200)).save(buf, "PNG")
    return buf.getvalue()


def test_render_basemap_wraps_tiles_across_the_date_line():
    z_tiles = []

    def fetcher(z, x, y):
        z_tiles.append((z, x, y))
        return _id_png(x, y)

    w, h = 400, 200
    bounds = _CROSSING  # already normalised
    img = tile_stitcher.render_basemap(
        bounds, w, h, tile_fetcher=fetcher, tile_size=256, pixel_ratio=1)

    zoom = z_tiles[0][0]
    n = 2 ** zoom
    assert all(0 <= x < n for _, x, _ in z_tiles)
    # The canvas's middle row: west of the date line is the world's last
    # tile column, east of it the first.
    _, py = tile_stitcher.lonlat_to_pixel(175.0, -15.0, zoom, 256)
    ty = int(py // 256)
    pixels = img.load()
    assert pixels[w // 4, h // 2][2] == 40 + ((n - 1) * 53 + ty * 97) % 200
    assert pixels[3 * w // 4, h // 2][2] == 40 + (0 * 53 + ty * 97) % 200


# ── Projection ───────────────────────────────────────────────────────────────

def test_a_pin_east_of_the_date_line_lands_on_the_canvas():
    w, h = 1000, 500
    projector = renderer_module._Projector(_CROSSING, w, h)
    x_west, _ = projector.project(175.0, -15.0)
    x_east, _ = projector.project(-175.0, -15.0)
    assert 0 < x_east < w
    assert x_east > x_west


def test_a_line_across_the_date_line_is_drawn_the_short_way():
    """178° to -172° is 10° east, half of this 20° frame: one stroke across
    the middle, not 350° back across 17 canvas widths."""
    w, h = 1000, 500
    projector = renderer_module._Projector(_CROSSING, w, h)
    copies = projector.project_line([(178.0, -17.0), (-172.0, -14.0)])
    assert len(copies) == 1
    (x0, _), (x1, _) = copies[0]
    assert 0 < x0 < x1 < w
    assert x1 - x0 == pytest.approx(w / 2, rel=0.01)  # crop edges are rounded


def test_a_whole_world_frame_draws_a_pacific_leg_at_both_edges():
    """R1-2: Sydney → Los Angeles leaves the right edge and comes back in at
    the left one, as it does on the map."""
    w, h = 1000, 500
    projector = renderer_module._Projector(_box(-180.0, 180.0, 60.0, -60.0), w, h)
    copies = projector.project_line([(151.0, -34.0), (-118.0, 34.0)])
    spans = [(min(x for x, _ in c), max(x for x, _ in c)) for c in copies]
    assert any(lo < 0 < hi for lo, hi in spans), spans
    assert any(lo < w < hi for lo, hi in spans), spans


# ── A whole poster ───────────────────────────────────────────────────────────

def _engine(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        user = UserInfo(display_name="A", email="a@e.com")
        sess.add(user); sess.commit(); sess.refresh(user)
        proj = DBProject(user_info_id=user.id, name="Pacific")
        sess.add(proj); sess.commit(); sess.refresh(proj)
        return engine, user.id, proj.id, proj.public_id


def _grey_tile(z, x, y):
    buf = io.BytesIO()
    Image.new("RGB", (512, 512), (120, 140, 160)).save(buf, "PNG")
    return buf.getvalue()


def test_a_poster_draws_the_route_the_short_way(monkeypatch):
    _, uid, project_id, _ = _engine(monkeypatch)
    track = [[175.0, -16.0], [178.0, -15.5], [-179.0, -15.0], [-175.0, -14.0]]
    monkeypatch.setattr(geo_module, "_build_full_geo_features", lambda project, encoded=False: [
        {"type": "Feature", "geometry": {"type": "LineString", "coordinates": track},
         "properties": {}}])
    request = {
        "bounds": _CROSSING,
        "orientation": "landscape",
        "config": {"trip_summary": False},
        "memories": [],
    }
    png, _ = renderer_module.render_poster_preview(
        project_id, uid, request, tile_fetcher=_grey_tile)

    img = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = img.size
    pixels = img.load()
    route = renderer_module._ROUTE_COLOR

    def is_route(p):
        return sum(abs(a - b) for a, b in zip(p, route)) < 60

    xs = [x for x in range(w) for y in range(h) if is_route(pixels[x, y])]
    assert xs, "no route pixel at all"
    assert min(xs) >= w / 5 and max(xs) <= 4 * w / 5, (min(xs), max(xs), w)


# ── API ──────────────────────────────────────────────────────────────────────

_BODY = {
    "orientation": "landscape",
    "config": {"distance": False},
    "memories": [],
}


@pytest.fixture
def api_env(monkeypatch):
    engine, uid, _, trip_id = _engine(monkeypatch)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(uid), "email": "a@e.com"}
    app.include_router(poster_router)
    monkeypatch.setattr(poster_module, "run_poster_job", lambda job_id: None)
    return TestClient(app), engine, trip_id


def _stored_bounds(engine, job_id):
    with Session(engine) as sess:
        return json.loads(sess.get(DBPosterJob, job_id).request_json)["bounds"]


def test_api_stores_a_crossing_box_normalised(api_env):
    client, engine, trip_id = api_env
    for given in (_box(170.0, -170.0), _box(-190.0, -170.0), _CROSSING):
        r = client.post(f"/api/projects/{trip_id}/poster", json={**_BODY, "bounds": given})
        assert r.status_code == 201, r.text
        assert _stored_bounds(engine, r.json()["job_id"]) == _CROSSING


def test_api_preview_renders_the_normalised_box(api_env, monkeypatch):
    client, _, trip_id = api_env
    seen = []

    def fake_preview(project_id, user_info_id, request):
        seen.append(request["bounds"])
        return b"\x89PNG\r\n\x1a\n", None

    monkeypatch.setattr(poster_module, "render_poster_preview", fake_preview)
    r = client.post(f"/api/projects/{trip_id}/poster/preview",
                    json={**_BODY, "bounds": _box(170.0, -170.0)})
    assert r.status_code == 200, r.text
    assert seen == [_CROSSING]


@pytest.mark.parametrize("bounds", [
    _box(170.0, 190.0, north=-20.0, south=-20.0),
    _box(170.0, 170.0),
    _box(170.0, 190.0, north=95.0),
    _box(-200.0, 170.0),
])
def test_api_refuses_an_invalid_box_with_422(api_env, bounds):
    client, _, trip_id = api_env
    for route in ("poster", "poster/preview"):
        r = client.post(f"/api/projects/{trip_id}/{route}", json={**_BODY, "bounds": bounds})
        assert r.status_code == 422, (route, r.text)


def test_api_accepts_a_whole_world_box_with_a_non_integer_centre(api_env):
    client, engine, trip_id = api_env
    c = -0.1
    for west, east in ((-180.1, 179.9), (c - 180.0, c + 180.0)):
        r = client.post(f"/api/projects/{trip_id}/poster",
                        json={**_BODY, "bounds": _box(west, east, 80.0, -80.0)})
        assert r.status_code == 201, r.text
        stored = _stored_bounds(engine, r.json()["job_id"])
        assert -180.0 <= stored["west"] < 180.0
        assert stored["east"] - stored["west"] == 360.0
