"""The share link's preview image — issue #712, U1.

``GET /api/share/{token}/preview.png`` draws a 1200×630 card from the share's
cached trip: its track, its name, its declared dates and the mark. What these
pin, beyond "it is a PNG":

* no memory reaches the card, for either token, and both tokens of a trip
  give the same bytes;
* long caching only under the address the page gives (``v``);
* a second request neither builds features nor draws again, and an edit —
  rename, dates, an added activity — shows on the very next request without
  any cache cleared by hand and without waiting for the tile refresh;
* nothing touches the share tiles: no file, no lock, no pre-render;
* a revoke evicts after its commit, so the revoked link cannot be re-cached;
* no visit, no index, no token in the log, no network.

Run in the Linux test container: font coverage differs between Pillow builds.
"""
from __future__ import annotations

import io
import json
import logging
import socket
import threading
import time
import urllib.request

import httpx
import polyline as polyline_lib
import pytest
import requests
import sqlmodel
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session, SQLModel, create_engine, select

import api.activities as activities_module
import api.share as share_mod
import models.db as db_module
import src.jobs.queue as queue_module
import src.share_preview as share_preview
import src.tile_renderer as tile_renderer
from api.activities import router as activities_router
from api.deps import get_current_user
from api.project_shares import router as project_shares_router
from api.projects import router as projects_router
from api.share import router as share_router
from models.project_db import DBActivity, DBMemory, DBProject, DBProjectItem, DBShareVisit
from models.user import UserInfo

TOKEN = "tokPreviewFull7q"
TOKEN_NO_MEM = "tokPreviewNoMem3x"
MEMORY_NAME = "Hidden lake by the cabin"

_TRACK = [(46.0, 7.0), (46.1, 7.2), (46.3, 7.5)]


def _raw_act(act_id: int) -> dict:
    """A raw Strava activity dict, as the add route takes it."""
    start = "2026-03-05T10:00:00Z"
    return {
        "id": act_id, "name": "Pass", "type": "Ride",
        "distance": 5000.0, "moving_time": 1800, "elapsed_time": 2000,
        "total_elevation_gain": 50.0,
        "start_date": start, "start_date_local": start,
        "map": {"summary_polyline": polyline_lib.encode([(45.0, 6.0), (45.2, 6.4)])},
    }


@pytest.fixture
def env(tmp_path, monkeypatch):
    # File-backed: TestClient runs sync handlers in worker threads.
    engine = create_engine(f"sqlite:///{(tmp_path / 'preview.db').as_posix()}",
                           connect_args={"check_same_thread": False})
    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)

    for attr in ("_project_cache", "_project_meta_cache", "_details_cache", "_meta_cache"):
        monkeypatch.setattr(share_mod, attr, share_mod._TTLCache(ttl=60.0))
    monkeypatch.setattr(share_mod, "_invalidated", {})
    monkeypatch.setattr(share_preview, "_cards", share_preview.OrderedDict())
    monkeypatch.setattr(share_preview, "_memo", share_preview.OrderedDict())
    monkeypatch.setattr(share_preview, "_card_locks", {})

    tiles_dir = tmp_path / "tiles"
    monkeypatch.setattr(tile_renderer, "_CACHE_ROOT", tiles_dir)
    tile_calls: list = []
    monkeypatch.setattr(tile_renderer, "_submit_prerender",
                        lambda *a, **k: tile_calls.append("prerender"))
    monkeypatch.setattr(tile_renderer, "refresh_tile_cache",
                        lambda *a, **k: tile_calls.append("refresh"))

    # Count draws and feature builds, still doing the real work.
    counts = {"render": 0, "build": 0}
    render_args: list = []
    real_render, real_build = share_preview.render_card, share_mod._build_features

    def counting_render(features, name, date_line):
        counts["render"] += 1
        render_args.append((list(features), name, date_line))
        return real_render(features, name, date_line)

    def counting_build(project):
        counts["build"] += 1
        return real_build(project)

    monkeypatch.setattr(share_preview, "render_card", counting_render)
    monkeypatch.setattr(share_mod, "_build_features", counting_build)

    with Session(engine) as sess:
        owner = UserInfo(display_name="Owner", email="owner@e.com")
        sess.add(owner); sess.commit(); sess.refresh(owner)
        uid = owner.id
        project = DBProject(user_info_id=uid, name="Alps 2026",
                            share_token=TOKEN, share_token_no_memories=TOKEN_NO_MEM,
                            trip_start="2026-03-03", trip_end="2026-03-18")
        sess.add(project); sess.commit(); sess.refresh(project)
        pid = project.id
        sess.add(DBActivity(
            id=111, user_info_id=uid, name="Ride", type="Ride",
            start_date="2026-03-04T00:00:00Z",
            summary_polyline=polyline_lib.encode(_TRACK),
            start_latlng_json=json.dumps(list(_TRACK[0])),
            end_latlng_json=json.dumps(list(_TRACK[-1])),
        ))
        sess.add(DBProjectItem(project_id=pid, position=0,
                               item_type="activity", activity_id=111))
        memory = DBMemory(project_id=pid, name=MEMORY_NAME, date="2026-03-04",
                          description="the hut key is under the stone",
                          photos_json=json.dumps(["photo-uuid-1"]),
                          geo_mode="custom", lat=46.2, lon=7.3)
        sess.add(memory); sess.commit(); sess.refresh(memory)
        sess.add(DBProjectItem(project_id=pid, position=1,
                               item_type="memory", memory_id=memory.id))
        sess.add(DBProjectItem(
            project_id=pid, position=2, item_type="segment", segment_id="seg-1",
            segment_json=json.dumps({
                "id": "seg-1", "segment_type": "train", "label": "Train",
                "start": {"lat": 46.3, "lon": 7.5}, "end": {"lat": 47.0, "lon": 8.0},
            }),
        ))
        sess.commit()

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(uid)}
    app.include_router(projects_router)
    app.include_router(activities_router)
    app.include_router(project_shares_router)
    app.include_router(share_router)

    class Env:
        pass

    e = Env()
    e.client, e.engine, e.pid, e.uid = TestClient(app), engine, pid, uid
    e.counts, e.render_args, e.tile_calls, e.tiles_dir = counts, render_args, tile_calls, tiles_dir
    return e


def _get(client, token=TOKEN, **params):
    return client.get(f"/api/share/{token}/preview.png", params=params)


def _trip_id(env) -> str:
    with Session(env.engine) as sess:
        return sess.get(DBProject, env.pid).public_id


def _current_version(env) -> str:
    """The ``v`` the page would give now, from the stored trip."""
    with Session(env.engine) as sess:
        row = sess.get(DBProject, env.pid)
        line = share_preview.date_line(row.trip_start, row.trip_end)
        return share_preview.preview_version(row.name, line, row.lock_version)


def _png_size(content: bytes) -> tuple:
    img = Image.open(io.BytesIO(content))
    assert img.format == "PNG"
    img.verify()
    return Image.open(io.BytesIO(content)).size


# ── The image ────────────────────────────────────────────────────────────────

def test_both_tokens_of_a_trip_give_the_same_png(env):
    full, no_mem = _get(env.client, TOKEN), _get(env.client, TOKEN_NO_MEM)
    for resp in (full, no_mem):
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"] == "image/png"
        assert _png_size(resp.content) == (1200, 630)
    assert full.content == no_mem.content


def test_head_answers_like_get(env):
    resp = env.client.head(f"/api/share/{TOKEN}/preview.png")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"


def test_long_caching_only_under_the_current_version(env):
    v = _current_version(env)
    assert _get(env.client, v=v).headers["cache-control"] == "public, max-age=3600"
    assert _get(env.client).headers["cache-control"] == "no-cache"
    assert _get(env.client, v="0123456789ab").headers["cache-control"] == "no-cache"


def test_render_card_is_never_given_a_memory(env):
    assert _get(env.client, TOKEN).status_code == 200
    share_preview._cards.clear()
    share_preview._memo.clear()
    assert _get(env.client, TOKEN_NO_MEM).status_code == 200

    assert env.counts["render"] == 2
    for features, name, line in env.render_args:
        kinds = {(f.get("properties") or {}).get("type") for f in features}
        assert kinds <= {"activity", "segment"}, kinds
        assert "memory" not in json.dumps(features)
        assert MEMORY_NAME not in json.dumps(features)
        assert "photo-uuid-1" not in json.dumps(features)
        assert (name, line) == ("Alps 2026", "3 Mar 2026 – 18 Mar 2026")


def test_unknown_token_is_404_without_drawing(env):
    resp = _get(env.client, "no-such-token")
    assert resp.status_code == 404
    assert env.counts == {"render": 0, "build": 0}


# ── Caching and edits ────────────────────────────────────────────────────────

def _warm(env) -> str:
    """Two requests: one draw, one feature build. Returns the version then."""
    first = _get(env.client)
    second = _get(env.client)
    assert first.status_code == second.status_code == 200
    assert first.content == second.content
    assert env.counts == {"render": 1, "build": 1}
    return _current_version(env)


def test_a_second_request_neither_builds_nor_draws(env):
    _warm(env)
    _get(env.client, TOKEN, v=_current_version(env))
    assert env.counts == {"render": 1, "build": 1}


def _assert_redrawn(env, before: str) -> None:
    after = _current_version(env)
    assert after != before
    resp = _get(env.client, v=after)
    assert resp.status_code == 200
    assert env.counts["render"] == 2
    assert resp.headers["cache-control"] == "public, max-age=3600"


def test_a_rename_shows_on_the_next_request(env):
    before = _warm(env)
    resp = env.client.put(f"/api/projects/{_trip_id(env)}", json={"new_name": "Alps in spring"})
    assert resp.status_code == 200, resp.text
    _assert_redrawn(env, before)
    assert env.render_args[-1][1] == "Alps in spring"


def test_a_date_change_alone_shows_on_the_next_request(env):
    before = _warm(env)
    resp = env.client.put(f"/api/projects/{_trip_id(env)}", json={"trip_end": "2026-03-20"})
    assert resp.status_code == 200, resp.text
    _assert_redrawn(env, before)
    assert env.render_args[-1][2] == "3 Mar 2026 – 20 Mar 2026"


def test_an_added_activity_shows_on_the_next_request_with_a_broker(env, monkeypatch):
    """The refresh is queued and never runs here, as with a worker: the
    eviction in this process, before the enqueue, is what shows the edit."""
    events: list = []
    real_invalidate = share_mod.invalidate_share_cache

    def recording_invalidate(token):
        events.append(("evict", token))
        real_invalidate(token)

    def recording_enqueue(queue_name, func, *args, **kwargs):
        events.append(("enqueue", func.__name__))
        return True

    monkeypatch.setattr(share_mod, "invalidate_share_cache", recording_invalidate)
    monkeypatch.setattr(queue_module, "enqueue", recording_enqueue)
    monkeypatch.setattr(activities_module, "_enrich_activities_background",
                        lambda *a, **k: None)

    before = _warm(env)
    resp = env.client.post(f"/api/projects/{_trip_id(env)}/activities",
                           json={"activities": [_raw_act(999)]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["added"] == 1

    tiles_at = events.index(("enqueue", "_refresh_share_tiles"))
    assert ("evict", TOKEN) in events[:tiles_at]
    assert ("evict", TOKEN_NO_MEM) in events[:tiles_at]
    assert env.tile_calls == []  # the refresh never ran
    _assert_redrawn(env, before)
    assert env.counts["build"] == 2


def test_the_65th_card_drops_the_oldest(env):
    class Trip:
        pass

    trips = [Trip() for _ in range(65)]
    feats = [{"geometry": {"coordinates": [[7.0, 46.0], [7.1, 46.1]]},
              "properties": {"type": "activity"}}]
    for i, trip in enumerate(trips):
        share_preview.card_for(f"tok{i}", trip, lambda: feats, f"Trip {i}", None)
    assert env.counts["render"] == 65

    share_preview.card_for("tok64", trips[64], lambda: feats, "Trip 64", None)
    share_preview.card_for("tok1", trips[1], lambda: feats, "Trip 1", None)
    assert env.counts["render"] == 65  # still cached
    share_preview.card_for("tok0", trips[0], lambda: feats, "Trip 0", None)
    assert env.counts["render"] == 66  # the oldest was dropped


def test_a_new_render_version_draws_again(env, monkeypatch):
    _warm(env)
    monkeypatch.setattr(share_preview, "RENDER_VERSION", share_preview.RENDER_VERSION + 1)
    assert _get(env.client).status_code == 200
    assert env.counts["render"] == 2


# ── Kept apart from the share tiles ──────────────────────────────────────────

def test_no_file_no_prerender(env, monkeypatch):
    built: list = []
    monkeypatch.setattr(tile_renderer, "get_or_build_features",
                        lambda *a, **k: built.append(1))
    for token in (TOKEN, TOKEN_NO_MEM, "no-such-token"):
        _get(env.client, token)
        env.client.head(f"/api/share/{token}/preview.png")
    share_preview._cards.clear()
    _get(env.client, TOKEN)  # a redraw from the remembered key

    assert not env.tiles_dir.exists() or not any(env.tiles_dir.rglob("*"))
    assert env.tile_calls == []
    assert built == []


def test_the_card_is_served_while_the_tiles_lock_is_held(env):
    held, release = threading.Event(), threading.Event()

    def hold():
        with tile_renderer._token_lock(TOKEN):
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(5)
        result: dict = {}
        worker = threading.Thread(target=lambda: result.update(resp=_get(env.client)))
        worker.start()
        worker.join(20)
        assert not worker.is_alive(), "the card waited for the tiles' lock"
        assert result["resp"].status_code == 200
    finally:
        release.set()
        holder.join(5)


# ── Revoke ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path,token,column", [
    ("share", TOKEN, "share_token"),
    ("share/no-memories", TOKEN_NO_MEM, "share_token_no_memories"),
])
def test_revoke_evicts_after_its_commit(env, monkeypatch, path, token, column):
    assert _get(env.client, token).status_code == 200  # cached under the token

    events: list = []
    real_commit = sqlmodel.Session.commit
    real_tiles, real_share = tile_renderer.invalidate_tile_cache, share_mod.invalidate_share_cache

    def committed():
        with Session(env.engine) as sess:
            return getattr(sess.get(DBProject, env.pid), column) is None

    def commit(self, *a, **k):
        events.append("commit")
        return real_commit(self, *a, **k)

    def evict_tiles(t):
        events.append(("tiles", t, committed()))
        real_tiles(t)

    def evict_share(t):
        events.append(("share", t, committed()))
        real_share(t)

    monkeypatch.setattr(sqlmodel.Session, "commit", commit)
    monkeypatch.setattr(tile_renderer, "invalidate_tile_cache", evict_tiles)
    monkeypatch.setattr(share_mod, "invalidate_share_cache", evict_share)

    assert env.client.delete(f"/api/projects/{_trip_id(env)}/{path}").status_code == 204

    # The share lookups first: they are what turns every share route to 404,
    # and the tile eviction can wait on a running pre-render (U1R1-1).
    evictions = [e for e in events if e != "commit"]
    assert evictions == [("share", token, True), ("tiles", token, True)]
    last_commit = max(i for i, e in enumerate(events) if e == "commit")
    assert events.index(evictions[0]) > last_commit
    assert _get(env.client, token).status_code == 404


@pytest.mark.parametrize("path,token", [
    ("share", TOKEN), ("share/no-memories", TOKEN_NO_MEM),
])
def test_a_revoked_link_is_404_while_a_prerender_holds_the_tiles_lock(env, path, token):
    """A pre-render holds the token's tile lock for its whole loop; the
    revoke's tile eviction waits for it, the share routes must not."""
    routes = [f"/api/share/{token}", f"/api/share/{token}/meta",
              f"/api/share/{token}/preview.png"]
    for route in routes:
        assert env.client.get(route).status_code == 200, route  # all cached

    held, release = threading.Event(), threading.Event()

    def hold():
        with tile_renderer._token_lock(token):
            held.set()
            release.wait(60)

    holder = threading.Thread(target=hold)
    holder.start()
    revoke: dict = {}
    revoker = threading.Thread(target=lambda: revoke.update(
        resp=TestClient(env.client.app).delete(f"/api/projects/{_trip_id(env)}/{path}")))
    try:
        assert held.wait(5)
        revoker.start()
        deadline = time.monotonic() + 15
        while env.client.get(routes[0]).status_code != 404:
            assert time.monotonic() < deadline, "the revoked link still answers"
            time.sleep(0.05)
        for route in routes:
            assert env.client.get(route).status_code == 404, route
        assert revoker.is_alive()  # still waiting on the tiles' lock
        assert not release.is_set()
    finally:
        release.set()
        holder.join(5)
        revoker.join(20)
    assert revoke["resp"].status_code == 204


def test_a_failing_tile_eviction_leaves_the_revoke_and_its_share_eviction(
        env, monkeypatch, caplog):
    assert _get(env.client).status_code == 200

    def boom(token):
        raise OSError(f"cannot remove data/tiles/{token}")

    monkeypatch.setattr(tile_renderer, "invalidate_tile_cache", boom)
    with caplog.at_level(logging.WARNING):
        resp = TestClient(env.client.app, raise_server_exceptions=False).delete(
            f"/api/projects/{_trip_id(env)}/share")
    assert resp.status_code == 204
    assert _get(env.client).status_code == 404
    assert env.client.get(f"/api/share/{TOKEN}").status_code == 404
    assert not any(TOKEN in f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records)


# ── The words ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("start,end,expected", [
    ("2026-03-03", "2026-03-18", "3 Mar 2026 – 18 Mar 2026"),
    ("2026-03-03", None, "From 3 Mar 2026"),
    (None, "2026-03-18", None),
    (None, None, None),
    ("early March", "2026-03-18", None),
    ("2026-03-03", "soon", "From 3 Mar 2026"),
])
def test_date_line(start, end, expected):
    assert share_preview.date_line(start, end) == expected


@pytest.mark.parametrize("name", ["Iceland ❄️", "Japan ✈️ 2026", "St. Petersburg…"])
def test_drawable_name_keeps(name):
    assert share_preview.drawable_name(name) == name


@pytest.mark.parametrize("name", ["日本の旅", "v1.YWJj.ZGVm", "", "   ", None])
def test_drawable_name_drops(name):
    assert share_preview.drawable_name(name) is None


def test_preview_version_is_12_hex_and_treats_an_envelope_as_empty():
    v = share_preview.preview_version("Alps", "From 3 Mar 2026", 4)
    assert len(v) == 12 and int(v, 16) >= 0
    assert share_preview.preview_version("v1.YWJj.ZGVm", None, 4) == \
        share_preview.preview_version("", None, 4)
    assert share_preview.preview_version("Alps", None, 5) != \
        share_preview.preview_version("Alps", None, 4)


# ── Odd trips ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("features", [
    [],
    [{"geometry": {"coordinates": [[7.0, 46.0]]}, "properties": {"type": "activity"}}],
    [{"geometry": {"coordinates": [[7.0, 46.0], [7.0, 46.0]]}, "properties": {}}],
    [{"geometry": {"coordinates": [[7.0, 46.0], [7.5, 46.0]]}, "properties": {"type": "segment"}}],
], ids=["no-geometry", "one-point", "one-place", "flat-line"])
def test_odd_geometry_still_draws(features):
    png = share_preview.render_card(features, "Trip", "From 3 Mar 2026")
    assert _png_size(png) == (1200, 630)


def _line(*coords, kind="activity") -> dict:
    return {"geometry": {"type": "LineString", "coordinates": [list(c) for c in coords]},
            "properties": {"type": kind}}


def _lon_span(features) -> float:
    """Width of the drawn frame, in degrees of longitude."""
    import math
    xs = [p[0] for _, pts in share_preview._projected(features) for p in pts]
    return math.degrees(max(xs) - min(xs))


def _max_step(features) -> float:
    """Longest east-west jump between two joined points, in degrees."""
    import math
    return max(math.degrees(abs(b[0] - a[0]))
               for _, pts in share_preview._projected(features)
               for a, b in zip(pts, pts[1:]))


def test_a_leg_across_the_180th_meridian_is_drawn_the_short_way():
    """#737: Fiji to Samoa is 12 degrees, not a streak across 348."""
    features = [_line((178.0, -17.0), (179.5, -16.0), (-179.0, -15.0), (-172.0, -13.8))]
    assert _max_step(features) < 10
    assert _lon_span(features) == pytest.approx(10.0)


def test_lines_on_both_sides_of_the_180th_meridian_are_framed_together():
    """Two separate lines, one each side, in either order: the frame is the
    short way round, whichever was recorded first."""
    west_side = _line((177.0, -17.0), (179.0, -17.5))
    east_side = _line((-178.0, -14.0), (-172.0, -13.8))
    assert _lon_span([west_side, east_side]) == pytest.approx(11.0)
    assert _lon_span([east_side, west_side]) == pytest.approx(11.0)


def test_a_trip_far_from_the_180th_meridian_is_framed_as_before():
    features = [_line((2.3, 48.8), (13.4, 52.5)), _line((-9.1, 38.7), (2.3, 48.8), kind="segment")]
    assert _lon_span(features) == pytest.approx(22.5)
    assert _max_step(features) == pytest.approx(11.4)


def test_a_trip_round_the_world_keeps_every_leg_whole():
    """No stretch of longitude is free, so there is nowhere to cut: each leg is
    still drawn the short way."""
    features = [_line((0.0, 50.0), (100.0, 30.0), (170.0, -20.0)),
                _line((170.0, -20.0), (-120.0, 35.0), (-60.0, 10.0), (0.0, 50.0))]
    assert _max_step(features) <= 100
    share_preview.render_card(features, "Round the world", None)


def _set_trip(env, **fields) -> None:
    with Session(env.engine) as sess:
        row = sess.get(DBProject, env.pid)
        for k, v in fields.items():
            setattr(row, k, v)
        sess.add(row); sess.commit()


def _drop_items(env) -> None:
    with Session(env.engine) as sess:
        for item in sess.exec(select(DBProjectItem).where(DBProjectItem.project_id == env.pid)):
            sess.delete(item)
        sess.commit()


@pytest.mark.parametrize("change", ["no-geometry", "long-name", "backslash"])
def test_odd_trips_through_the_route(env, change):
    if change == "no-geometry":
        _drop_items(env)
    elif change == "long-name":
        _set_trip(env, name="Supercalifragilisticexpialidocious" * 4 + " and a very long tail " * 5)
    else:
        _set_trip(env, name="C:\\Trips\\1 \\g<0> \\")
    resp = _get(env.client)
    assert resp.status_code == 200
    assert _png_size(resp.content) == (1200, 630)
    if change == "backslash":
        assert env.render_args[-1][1] == "C:\\Trips\\1 \\g<0> \\"


_FEATURES = [{"geometry": {"coordinates": [[7.0, 46.0], [7.5, 46.3]]},
              "properties": {"type": "activity"}}]


@pytest.mark.parametrize("name", [
    "x" * 200_000,                 # one unbroken word: the cut used to be quadratic
    ("Lake " * 40_000).strip(),    # 200,000 characters of words: one measure per word
], ids=["unbroken", "words"])
def test_a_huge_name_draws_quickly(env, name):
    """Trip names have no length limit and the card is public (U1R1-2)."""
    share_preview.render_card(_FEATURES, "Warm the fonts", None)
    started = time.monotonic()
    png = share_preview.render_card(_FEATURES, share_preview.drawable_name(name), None)
    raw = share_preview.render_card(_FEATURES, name, None)  # no caller-side cut
    elapsed = time.monotonic() - started
    assert _png_size(png) == _png_size(raw) == (1200, 630)
    assert elapsed < 2.0, elapsed


def test_a_huge_name_through_the_route(env):
    _set_trip(env, name="y" * 200_000)
    started = time.monotonic()
    resp = _get(env.client)
    assert resp.status_code == 200
    assert _png_size(resp.content) == (1200, 630)
    assert time.monotonic() - started < 5.0


def test_a_drawing_failure_is_a_404_with_one_warning(env, monkeypatch, caplog):
    def boom(*_a, **_k):
        raise RuntimeError("drawing broke")

    monkeypatch.setattr(share_preview, "render_card", boom)
    with caplog.at_level(logging.WARNING, logger="api.share"):
        resp = _get(env.client)
    assert resp.status_code == 404
    warnings = [r for r in caplog.records
                if r.name == "api.share" and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert TOKEN not in warnings[0].getMessage() and TOKEN not in (warnings[0].exc_text or "")


# ── What a robot's fetch leaves behind ───────────────────────────────────────

def test_no_visit_no_index_no_token_in_the_log(env, caplog):
    import api.router as router

    client = TestClient(router.app)
    with caplog.at_level(logging.DEBUG):
        resp = client.get(f"/api/share/{TOKEN}/preview.png", params={"aid": "anon-1"})
        client.head(f"/api/share/{TOKEN}/preview.png")
    assert resp.status_code == 200
    assert resp.headers["x-robots-tag"] == "noindex, nofollow"

    server_lines = [f"{r.name} {r.getMessage()} {r.exc_text or ''}" for r in caplog.records
                    if not r.name.startswith(("httpx", "httpcore"))]
    assert any("/api/share/{token}/preview.png" in line for line in server_lines), server_lines
    assert not any(TOKEN in line for line in server_lines)

    with Session(env.engine) as sess:
        assert sess.exec(select(DBShareVisit)).all() == []


def test_drawing_makes_no_network_request(env, monkeypatch):
    attempts: list = []

    def refuse(name):
        def _refuse(*_a, **_k):
            attempts.append(name)
            raise AssertionError(f"network used during the render: {name}")
        return _refuse

    monkeypatch.setattr(socket.socket, "connect", refuse("socket.connect"))
    monkeypatch.setattr(socket, "create_connection", refuse("socket.create_connection"))
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse("httpx"))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse("httpx-async"))
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", refuse("requests"))
    monkeypatch.setattr(urllib.request, "urlopen", refuse("urllib"))

    for token in (TOKEN, TOKEN_NO_MEM):
        assert _get(env.client, token).status_code == 200
    assert env.counts["render"] >= 1
    assert attempts == []
