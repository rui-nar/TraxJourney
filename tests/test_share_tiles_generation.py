"""A share link's geometry and tiles follow the trip — issue #735, U1.

``/api/share/{token}/geo`` and the raster tiles used to be refreshed only when
a writer queued ``queue_share_tiles_refresh``; with a broker that refresh ran
in a worker and never reached the API's copy. Now both are kept under the
trip's generation stamp (``api.geo.project_cache_stamp``), read before the
trip is loaded, so a ``bust_geo_cache`` alone is enough, in any process.

What these pin:

* after a bust alone, ``/geo`` and the tiles show the new routes, although
  the old tile is still on disk; the same when the refresh ran elsewhere;
* one features build per token and stamp, however many requests;
* a build that started before a bust is not kept for the new stamp;
* a stamp from the shared counter never matches one from the local counter,
  nor a local one issued before a shared read;
* the tile route resolves the token first (404 whatever is on disk), runs
  nothing blocking on the event loop, sends ``no-cache`` and an ETag of the
  bytes, and answers 304 only for those very bytes;
* ``empty_tile_cache`` empties both layouts and never stops the start.
"""
from __future__ import annotations

import asyncio
import inspect
import io
import json
import logging
import threading
import time

import fakeredis
import mercantile
import polyline as polyline_lib
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session, SQLModel, create_engine, select

import api.geo as geo
import api.project_shared as shared_module
import api.share as share_mod
import models.db as db_module
import src.tile_renderer as tile_renderer
from api.share import router as share_router
from models.project_db import DBActivity, DBProject, DBProjectItem
from models.user import UserInfo

TOKEN = "tokGenerationFull9"

# (lat, lon), more than two points each, far apart from each other.
_OLD = [(46.0, 7.0), (46.1, 7.2), (46.3, 7.5), (46.4, 7.6)]
_NEW = [(10.0, 4.0), (10.2, 4.3), (10.5, 4.4), (10.6, 4.7)]
_Z = 8


def _tile_of(track) -> tuple[int, int, int]:
    lat, lon = track[1]
    t = mercantile.tile(lon, lat, _Z)
    return t.z, t.x, t.y


_OLD_TILE = _tile_of(_OLD)
_NEW_TILE = _tile_of(_NEW)
assert _OLD_TILE != _NEW_TILE


def _lonlat(track) -> list:
    return [[lon, lat] for lat, lon in track]


@pytest.fixture
def env(tmp_path, monkeypatch):
    # File-backed: requests run in worker threads, some concurrently.
    engine = create_engine(f"sqlite:///{(tmp_path / 'gen.db').as_posix()}",
                           connect_args={"check_same_thread": False})
    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)

    for attr in ("_project_cache", "_project_meta_cache", "_details_cache", "_meta_cache"):
        monkeypatch.setattr(share_mod, attr, share_mod._TTLCache(ttl=60.0))
    monkeypatch.setattr(share_mod, "_invalidated", {})

    # A fresh process's counters; no Redis unless a test plugs one in.
    monkeypatch.setattr(geo, "get_redis", lambda: None)
    monkeypatch.setattr(geo, "_geo_gen", {})
    monkeypatch.setattr(geo, "_local_stamp_issued", False)
    monkeypatch.setattr(geo, "_local_stamp_epoch", 0)
    monkeypatch.setattr(geo, "_geo_cache", {})
    monkeypatch.setattr(geo, "_track_cache", {})

    tiles_dir = tmp_path / "tiles"
    monkeypatch.setattr(tile_renderer, "_CACHE_ROOT", tiles_dir)
    for attr in ("_feature_cache", "_builds", "_build_ticket", "_pending_futures"):
        monkeypatch.setattr(tile_renderer, attr, {})
    monkeypatch.setattr(tile_renderer, "_submit_prerender", lambda *_a, **_k: None)

    builds: list = []
    real_build = share_mod._build_features

    def counting_build(project):
        builds.append(1)
        return real_build(project)

    monkeypatch.setattr(share_mod, "_build_features", counting_build)

    with Session(engine) as sess:
        owner = UserInfo(display_name="Owner", email="owner@e.com")
        sess.add(owner); sess.commit(); sess.refresh(owner)
        project = DBProject(user_info_id=owner.id, name="Trip", share_token=TOKEN)
        sess.add(project); sess.commit(); sess.refresh(project)
        pid = project.id
        sess.add(DBActivity(
            id=111, user_info_id=owner.id, name="Ride", type="Ride",
            start_date="2026-06-01T00:00:00Z",
            summary_polyline=polyline_lib.encode(_OLD),
            start_latlng_json=json.dumps(list(_OLD[0])),
            end_latlng_json=json.dumps(list(_OLD[-1])),
        ))
        sess.add(DBProjectItem(project_id=pid, position=0,
                               item_type="activity", activity_id=111))
        sess.commit()

    app = FastAPI()
    app.include_router(share_router)

    class Env:
        pass

    e = Env()
    e.client, e.engine, e.pid, e.tiles_dir, e.builds = (
        TestClient(app), engine, pid, tiles_dir, builds)
    return e


# ── helpers ──────────────────────────────────────────────────────────────────

def _move_track(env, track) -> None:
    """The route write alone, as a writer that never queues a refresh does it."""
    with Session(env.engine) as sess:
        act = sess.exec(select(DBActivity).where(DBActivity.id == 111)).first()
        act.summary_polyline = polyline_lib.encode(track)
        sess.add(act)
        sess.commit()


def _geo(env, token=TOKEN):
    return env.client.get(f"/api/share/{token}/geo")


def _activity_coords(resp) -> list:
    assert resp.status_code == 200, resp.text
    (feat,) = [f for f in resp.json()["features"]
               if f["properties"].get("type") == "activity"]
    return feat["geometry"]["coordinates"]


def _assert_track(resp, track) -> None:
    coords = _activity_coords(resp)
    assert len(coords) == len(track)
    for got, want in zip(coords, _lonlat(track)):
        assert got == pytest.approx(want, abs=1e-5)


def _tile(env, tile, token=TOKEN, headers=None):
    z, x, y = tile
    return env.client.get(f"/api/share/{token}/tiles/{z}/{x}/{y}.png", headers=headers or {})


def _inked(png: bytes) -> bool:
    """Whether any track was drawn on the tile."""
    return Image.open(io.BytesIO(png)).getchannel("A").getbbox() is not None


def _tile_files(env) -> list[str]:
    return sorted(p.relative_to(env.tiles_dir).as_posix()
                  for p in env.tiles_dir.rglob("*.png"))


class _DownRedis:
    def get(self, *_a, **_k):
        raise ConnectionError("redis is down")

    def incr(self, *_a, **_k):
        raise ConnectionError("redis is down")


# ── a bust alone is enough ───────────────────────────────────────────────────

def test_after_a_bust_alone_geo_and_tiles_follow_the_trip(env):
    _assert_track(_geo(env), _OLD)
    first = _tile(env, _OLD_TILE)
    assert first.status_code == 200 and _inked(first.content)
    on_disk = _tile_files(env)
    assert len(on_disk) == 1

    _move_track(env, _NEW)
    geo.bust_geo_cache(env.pid)          # no refresh queued

    # The old tile is still on disk under the old generation…
    assert _tile_files(env) == on_disk
    # …and the 60 s share lookup still holds the old trip.
    assert share_mod._project_meta_cache.get(TOKEN) is not None \
        or share_mod._project_cache.get(TOKEN) is not None

    _assert_track(_geo(env), _NEW)
    old_place = _tile(env, _OLD_TILE)
    assert old_place.status_code == 200
    assert not _inked(old_place.content), "the tile was served from the old routes"
    new_place = _tile(env, _NEW_TILE)
    assert new_place.status_code == 200 and _inked(new_place.content)
    # Only the current generation is left on disk.
    assert on_disk[0] not in _tile_files(env)
    assert len({f.split("/")[1] for f in _tile_files(env)}) == 1


def test_twenty_concurrent_requests_after_a_bust_build_the_features_once(env, monkeypatch):
    _assert_track(_geo(env), _OLD)
    assert len(env.builds) == 1

    _move_track(env, _NEW)
    geo.bust_geo_cache(env.pid)

    # Slow builds, so the twenty overlap.
    counting = share_mod._build_features

    def slow(project):
        time.sleep(0.3)
        return counting(project)

    monkeypatch.setattr(share_mod, "_build_features", slow)
    start = threading.Barrier(20)
    responses: list = []

    def visit():
        start.wait(5)
        responses.append(_geo(env))

    threads = [threading.Thread(target=visit) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(responses) == 20
    for resp in responses:
        _assert_track(resp, _NEW)
    assert len(env.builds) == 2, "the burst built the features more than once"


def test_a_build_that_started_before_a_bust_is_not_kept_for_the_new_generation(
        env, monkeypatch):
    entered, gate = threading.Event(), threading.Event()
    counting = share_mod._build_features

    def held(project):
        feats = counting(project)     # the trip is already loaded here
        if not entered.is_set():
            entered.set()
            gate.wait(10)
        return feats

    monkeypatch.setattr(share_mod, "_build_features", held)
    early: list = []
    t = threading.Thread(target=lambda: early.append(_geo(env)))
    t.start()
    assert entered.wait(10)

    _move_track(env, _NEW)
    geo.bust_geo_cache(env.pid)
    gate.set()
    t.join(10)
    _assert_track(early[0], _OLD)    # began before the edit: fine to answer

    _assert_track(_geo(env), _NEW)
    assert not _inked(_tile(env, _OLD_TILE).content)


def test_the_same_when_the_refresh_runs_in_another_process(env, monkeypatch):
    """With a broker the refresh runs in a worker: its renderer cache is its
    own, and its bust reaches only Redis. The API must follow anyway."""
    server = fakeredis.FakeServer()
    client = fakeredis.FakeStrictRedis(server=server)
    monkeypatch.setattr(geo, "get_redis", lambda: client)
    monkeypatch.setattr(tile_renderer, "_PRERENDER_MAX_ZOOM", _Z)

    _assert_track(_geo(env), _OLD)
    assert _inked(_tile(env, _OLD_TILE).content)
    api_entry = tile_renderer._feature_cache[TOKEN]

    # The worker: the route write, its bust (Redis only), then the refresh,
    # all against its own renderer state.
    _move_track(env, _NEW)
    client.incr(geo._gen_redis_key(env.pid))
    with monkeypatch.context() as worker:
        for attr in ("_feature_cache", "_builds", "_build_ticket"):
            worker.setattr(tile_renderer, attr, {})
        worker.setattr(geo, "_geo_gen", {})
        # Its eviction of the share lookups never reaches the API process.
        worker.setattr(share_mod, "invalidate_share_cache", lambda _t: None)
        shared_module._refresh_share_tiles_once(env.pid)
        pending = tile_renderer._pending_futures.get(TOKEN)
        if pending is not None:
            pending.result(30)

    assert tile_renderer._feature_cache[TOKEN] is api_entry, \
        "the stand-in worker touched the API's renderer cache"

    _assert_track(_geo(env), _NEW)
    assert not _inked(_tile(env, _OLD_TILE).content)
    assert _inked(_tile(env, _NEW_TILE).content)
    assert {f.split("/")[1] for f in _tile_files(env)} == {"r1"}


# ── which counter a stamp came from ──────────────────────────────────────────

def _build_counter():
    calls: list = []

    def build():
        calls.append(1)
        return [{"geometry": {"coordinates": [[7.0, 46.0], [7.1, 46.1]]},
                 "properties": {"type": "activity"}}]
    return calls, build


def test_a_shared_stamp_and_a_local_stamp_of_the_same_number_do_not_match(env, monkeypatch):
    server = fakeredis.FakeServer()
    client = fakeredis.FakeStrictRedis(server=server)
    client.set(geo._gen_redis_key(env.pid), 2)
    geo._geo_gen[env.pid] = 2
    calls, build = _build_counter()

    monkeypatch.setattr(geo, "get_redis", lambda: client)
    shared = geo.project_cache_stamp(env.pid)
    tile_renderer.get_or_build_features(TOKEN, shared, build)

    monkeypatch.setattr(geo, "get_redis", lambda: _DownRedis())
    local = geo.project_cache_stamp(env.pid)
    assert shared == "r2"
    assert local.startswith("l") and local.endswith("-2")
    tile_renderer.get_or_build_features(TOKEN, local, build)
    assert len(calls) == 2


def test_a_local_stamp_issued_before_a_shared_read_never_matches_again(env, monkeypatch):
    server = fakeredis.FakeServer()
    client = fakeredis.FakeStrictRedis(server=server)
    calls, build = _build_counter()

    monkeypatch.setattr(geo, "get_redis", lambda: _DownRedis())
    first = geo.project_cache_stamp(env.pid)
    tile_renderer.get_or_build_features(TOKEN, first, build)
    assert geo.project_cache_stamp(env.pid) == first     # stable while down

    monkeypatch.setattr(geo, "get_redis", lambda: client)  # back: a worker edits
    geo.project_cache_stamp(env.pid)

    monkeypatch.setattr(geo, "get_redis", lambda: _DownRedis())  # down again
    again = geo.project_cache_stamp(env.pid)
    assert geo._geo_gen.get(env.pid, 0) == 0           # same local number…
    assert again != first                               # …yet another stamp
    tile_renderer.get_or_build_features(TOKEN, again, build)
    assert len(calls) == 2


@pytest.mark.parametrize("recovery_read", ["owner_generation", "other_trip_stamp"])
def test_any_redis_success_retires_local_stamps_issued_before_it(
        env, monkeypatch, recovery_read):
    """U1R1-1: no share request for the trip while Redis answers.

    A visitor opens the link during an outage (features kept under a local
    stamp); Redis comes back and a worker changes the trip — Redis counts it,
    this process does not; nobody opens the link meanwhile, but this process
    does read Redis for something else. Redis fails again: the link must not
    find what it kept under the old local stamp.
    """
    server = fakeredis.FakeServer()
    client = fakeredis.FakeStrictRedis(server=server)

    monkeypatch.setattr(geo, "get_redis", lambda: _DownRedis())
    first = geo.project_cache_stamp(env.pid)
    _assert_track(_geo(env), _OLD)
    assert tile_renderer._feature_cache[TOKEN][0] == first

    monkeypatch.setattr(geo, "get_redis", lambda: client)      # Redis is back
    if recovery_read == "owner_generation":
        geo.project_cache_generation(env.pid)    # the owner's /meta or /geo
    else:
        geo.project_cache_stamp(env.pid + 1000)  # another trip's link
    _move_track(env, _NEW)                       # a worker's edit…
    client.incr(geo._gen_redis_key(env.pid))     # …counted by Redis only

    monkeypatch.setattr(geo, "get_redis", lambda: _DownRedis())  # down again
    assert geo._geo_gen.get(env.pid, 0) == 0     # the local number is unchanged
    assert geo.project_cache_stamp(env.pid) != first
    _assert_track(_geo(env), _NEW)
    assert not _inked(_tile(env, _OLD_TILE).content)


def test_local_stamps_carry_a_value_chosen_once_per_process(env, monkeypatch):
    monkeypatch.setattr(geo, "_STAMP_START", "aaaa1111")
    assert geo.project_cache_stamp(env.pid) == "laaaa1111-0"
    monkeypatch.setattr(geo, "_STAMP_START", "bbbb2222")   # another process
    assert geo.project_cache_stamp(env.pid) == "lbbbb2222-0"


# ── ETag and caching headers ─────────────────────────────────────────────────

def test_the_tile_is_no_cache_with_an_etag_of_its_bytes(env):
    resp = _tile(env, _OLD_TILE)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-cache"
    etag = resp.headers["etag"]
    assert etag == share_mod._tile_etag(resp.content)

    again = _tile(env, _OLD_TILE, headers={"If-None-Match": etag})
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["etag"] == etag
    assert again.headers["cache-control"] == "no-cache"

    stale = _tile(env, _OLD_TILE, headers={"If-None-Match": '"not-this-one"'})
    assert stale.status_code == 200 and stale.content == resp.content


def test_an_etag_answers_304_only_while_the_bytes_are_the_same(env):
    first = _tile(env, _OLD_TILE)
    etag = first.headers["etag"]
    assert _tile(env, _OLD_TILE, headers={"If-None-Match": etag}).status_code == 304

    _move_track(env, _NEW)
    geo.bust_geo_cache(env.pid)
    after = _tile(env, _OLD_TILE, headers={"If-None-Match": etag})
    assert after.status_code == 200
    assert after.headers["etag"] != etag


def test_an_etag_after_a_restart_with_the_same_generation_number(env, monkeypatch):
    """No Redis: the counter restarts at zero, so the number repeats. Even
    with the very same stamp, the ETag only confirms identical bytes."""
    first = _tile(env, _OLD_TILE)
    etag = first.headers["etag"]
    stamp_before = geo.project_cache_stamp(env.pid)

    _move_track(env, _NEW)   # an edit, then the restart
    monkeypatch.setattr(geo, "_geo_gen", {})
    monkeypatch.setattr(geo, "_local_stamp_issued", False)
    monkeypatch.setattr(geo, "_local_stamp_epoch", 0)
    for attr in ("_feature_cache", "_builds", "_build_ticket"):
        monkeypatch.setattr(tile_renderer, attr, {})
    for attr in ("_project_cache", "_project_meta_cache", "_details_cache", "_meta_cache"):
        monkeypatch.setattr(share_mod, attr, share_mod._TTLCache(ttl=60.0))
    tile_renderer.empty_tile_cache()
    assert geo.project_cache_stamp(env.pid) == stamp_before   # same number

    after = _tile(env, _OLD_TILE, headers={"If-None-Match": etag})
    assert after.status_code == 200
    assert after.headers["etag"] != etag
    assert not _inked(after.content)


def test_an_etag_after_a_redis_outage_falls_back_to_an_equal_local_number(env, monkeypatch):
    server = fakeredis.FakeServer()
    client = fakeredis.FakeStrictRedis(server=server)
    monkeypatch.setattr(geo, "get_redis", lambda: client)
    geo.bust_geo_cache(env.pid)          # shared 1, local 1
    first = _tile(env, _OLD_TILE)
    etag = first.headers["etag"]
    assert {f.split("/")[1] for f in _tile_files(env)} == {"r1"}

    # A worker edits: Redis counts it, this process's own counter does not.
    _move_track(env, _NEW)
    client.incr(geo._gen_redis_key(env.pid))
    # Then Redis fails a read: the local counter answers 1, as Redis once did.
    monkeypatch.setattr(geo, "get_redis", lambda: _DownRedis())
    assert geo.project_cache_stamp(env.pid).endswith("-1")

    after = _tile(env, _OLD_TILE, headers={"If-None-Match": etag})
    assert after.status_code == 200
    assert after.headers["etag"] != etag
    assert not _inked(after.content)


# ── the token before the disk, and nothing blocking on the event loop ───────

def test_a_tile_on_disk_for_a_token_that_no_longer_resolves_is_404(env):
    assert _tile(env, _OLD_TILE).status_code == 200
    assert _tile_files(env)

    # Revoked by hand: the lookups are evicted, the tiles are not.
    with Session(env.engine) as sess:
        row = sess.get(DBProject, env.pid)
        row.share_token = None
        sess.add(row); sess.commit()
    share_mod.invalidate_share_cache(TOKEN)
    assert _tile_files(env)
    assert _tile(env, _OLD_TILE).status_code == 404

    # And a token never seen, with tiles in both layouts on disk.
    z, x, y = _OLD_TILE
    for rel in (f"ghostToken/r1/{z}/{x}", f"ghostToken/{z}/{x}"):
        (env.tiles_dir / rel).mkdir(parents=True, exist_ok=True)
        (env.tiles_dir / rel / f"{y}.png").write_bytes(b"old tile")
    assert _tile(env, _OLD_TILE, token="ghostToken").status_code == 404


def test_the_tile_route_runs_nothing_blocking_on_the_event_loop(env, monkeypatch):
    calls: list = []
    on_loop: list = []

    def off_loop(name, fn):
        def wrapper(*a, **k):
            calls.append(name)
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                on_loop.append(name)
            return fn(*a, **k)
        return wrapper

    for name in ("_get_meta_project_and_type", "_get_project_and_type",
                 "project_cache_stamp", "get_cached_tile", "get_or_create_tile",
                 "_build_features"):
        monkeypatch.setattr(share_mod, name, off_loop(name, getattr(share_mod, name)))

    assert _tile(env, _OLD_TILE).status_code == 200        # rendered
    assert _tile(env, _OLD_TILE).status_code == 200        # from disk
    assert _tile(env, _OLD_TILE, token="nope").status_code == 404
    assert {"_get_meta_project_and_type", "project_cache_stamp",
            "get_cached_tile", "get_or_create_tile"} <= set(calls)
    assert on_loop == [], f"called on the event loop: {on_loop}"


# ── emptied at start ─────────────────────────────────────────────────────────

def test_empty_tile_cache_removes_both_layouts(env):
    root = env.tiles_dir
    for rel in ("tokA/r3/1/2", "tokA/1/2", "tokB/l1a2b-0/0/0", "tokC/5/6"):
        (root / rel).mkdir(parents=True)
        (root / rel / "3.png").write_bytes(b"x")
    (root / "stray.txt").write_text("x")

    tile_renderer.empty_tile_cache()

    assert root.is_dir()
    assert list(root.iterdir()) == []


def test_empty_tile_cache_survives_a_missing_root(env):
    assert not env.tiles_dir.exists()
    tile_renderer.empty_tile_cache()      # must not raise
    assert not env.tiles_dir.exists()


def test_a_failure_to_empty_is_logged_by_type_and_never_raised(env, monkeypatch, caplog):
    (env.tiles_dir / TOKEN / "r1").mkdir(parents=True)

    def boom(d):
        raise PermissionError(f"cannot remove {d}")

    monkeypatch.setattr(tile_renderer, "_safe_rmtree", boom)
    with caplog.at_level(logging.WARNING, logger="src.tile_renderer"):
        tile_renderer.empty_tile_cache()   # must not raise

    messages = [r.getMessage() for r in caplog.records]
    assert any("PermissionError" in m for m in messages)
    assert not any(TOKEN in f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records)


def test_the_api_lifespan_empties_the_cache_and_a_worker_does_not():
    import api.router as router
    source = inspect.getsource(router.lifespan)
    worker_returns = source.index("if not _IS_API_PROCESS")
    call = source.index("empty_tile_cache()")
    assert call > worker_returns
    assert source.index("yield", call) > call   # before requests are served
