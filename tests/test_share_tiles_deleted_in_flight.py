"""A refresh or a tile in flight cannot bring back a deleted link's tiles (#735, I1-2).

Deleting a trip or an account, or revoking a link, clears the link's tiles and
cached features after its commit. A writer already past its token read used to
write them back: the share refresh (features stored, pre-render to zoom 14),
a ``/geo`` request, a tile request rendering on demand. In a worker process the
API's clear cannot even reach the refresh.

Now every writer asks the database again after it has written
(``api.share._link_alive``), and removes what it wrote if the link is gone.
With the clear after the commit and the check after the write, one of the two
always runs last.

What these pin, each driven by events at the exact point of the race:

* a refresh building features when the trip is deleted, the account is
  deleted, or the link is revoked leaves no folder and no cached features;
  the same for a ``/geo`` request in flight at the revoke;
* the same when the refresh runs with renderer state of its own, as in a
  worker, so the API's clear cannot cancel or outvote it;
* a tile request past the link lookup when the trip goes answers as it always
  did, and leaves no file;
* a pre-render stops within one zoom level of the link going;
* a live link keeps its tiles, and a tile served from disk costs no check;
* a refresh in a worker (``TRAXJOURNEY_ROLE=worker``) writes no tile and
  starts no pre-render, since the work-horse can be killed between a write
  and its check (I2-1); the API then draws the link's tiles on demand.

A file-backed SQLite: routes, the refresh and the pre-render pool each open
sessions of their own, from several threads.
"""
from __future__ import annotations

import concurrent.futures
import json
import logging
import threading

import mercantile
import polyline as polyline_lib
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

import api.geo as geo
import api.project_shared as shared_module
import api.share as share_mod
import models.db as db_module
import src.tile_renderer as tile_renderer
from api.deps import get_current_user
from api.project_shares import router as project_shares_router
from api.projects import router as projects_router
from api.share import router as share_router
from models.project_db import DBActivity, DBProject, DBProjectItem
from models.user import UserInfo

TOKEN = "tokInFlightFull3q"
TOKEN_NO_MEM = "tokInFlightNoMem7w"
TOKENS = (TOKEN, TOKEN_NO_MEM)

# (lat, lon)
_TRACK = [(46.0, 7.0), (46.1, 7.2), (46.3, 7.5), (46.4, 7.6)]
_MAX_ZOOM = 6      # the pre-render's last level, kept small for speed
_WAIT = 10


def _tile_at(z: int) -> tuple[int, int, int]:
    lat, lon = _TRACK[1]
    t = mercantile.tile(lon, lat, z)
    return t.z, t.x, t.y


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'inflight.db').as_posix()}",
                           connect_args={"check_same_thread": False})
    monkeypatch.setattr(db_module, "engine", engine)
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_TRIP_DAYS", "FREE_MAX_PROJECTS", "TRAXJOURNEY_ROLE"):
        monkeypatch.delenv(var, raising=False)    # the API process unless a test says
    SQLModel.metadata.create_all(engine)

    for attr in ("_project_cache", "_project_meta_cache", "_details_cache", "_meta_cache"):
        monkeypatch.setattr(share_mod, attr, share_mod._TTLCache(ttl=60.0))
    monkeypatch.setattr(share_mod, "_invalidated", {})

    monkeypatch.setattr(geo, "get_redis", lambda: None)
    monkeypatch.setattr(geo, "_geo_gen", {})
    monkeypatch.setattr(geo, "_local_stamp_issued", False)
    monkeypatch.setattr(geo, "_local_stamp_epoch", 0)
    monkeypatch.setattr(geo, "_geo_cache", {})
    monkeypatch.setattr(geo, "_track_cache", {})

    tiles_dir = tmp_path / "tiles"
    monkeypatch.setattr(tile_renderer, "_CACHE_ROOT", tiles_dir)
    for attr in ("_feature_cache", "_builds", "_build_ticket", "_pending_futures",
                 "_token_locks"):
        monkeypatch.setattr(tile_renderer, attr, {})
    monkeypatch.setattr(tile_renderer, "_PRERENDER_MAX_ZOOM", _MAX_ZOOM)
    # A pool of the test's own, so it can be drained.
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=2,
                                                 thread_name_prefix="test-prerender")
    monkeypatch.setattr(tile_renderer, "_prerender_pool", pool)

    with Session(engine) as sess:
        owner = UserInfo(display_name="Owner", email="owner@e.com")
        sess.add(owner); sess.commit(); sess.refresh(owner)
        uid = owner.id
        trip = DBProject(user_info_id=uid, name="Alps",
                         share_token=TOKEN, share_token_no_memories=TOKEN_NO_MEM)
        sess.add(trip); sess.commit(); sess.refresh(trip)
        pid, public_id = trip.id, trip.public_id
        sess.add(DBActivity(
            id=111, user_info_id=uid, name="Ride", type="Ride",
            start_date="2026-03-04T08:00:00Z",
            summary_polyline=polyline_lib.encode(_TRACK),
            start_latlng_json=json.dumps(list(_TRACK[0])),
            end_latlng_json=json.dumps(list(_TRACK[-1])),
        ))
        sess.add(DBProjectItem(project_id=pid, position=0,
                               item_type="activity", activity_id=111))
        sess.commit()

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(uid), "email": "o@e.com"}
    for router in (projects_router, project_shares_router, share_router):
        app.include_router(router)

    class Env:
        pass

    e = Env()
    e.client, e.engine, e.tiles_dir = TestClient(app), engine, tiles_dir
    e.uid, e.pid, e.public_id = uid, pid, public_id

    def drain() -> None:
        """Wait for every pre-render job handed to the pool so far."""
        nonlocal pool
        pool.shutdown(wait=True)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=2,
                                                     thread_name_prefix="test-prerender")
        monkeypatch.setattr(tile_renderer, "_prerender_pool", pool)

    e.drain = drain
    yield e
    pool.shutdown(wait=True)


# ── helpers ──────────────────────────────────────────────────────────────────

def _delete_trip(env) -> None:
    resp = env.client.delete(f"/api/projects/{env.public_id}")
    assert resp.status_code == 204, resp.text


def _delete_account(env, monkeypatch) -> None:
    """As both account routes do: the real deletion, no Strava, no Redis."""
    import src.auth.account_deletion as account_deletion

    monkeypatch.setattr(account_deletion, "deauthorize_strava", lambda *a: None)
    with Session(env.engine) as sess:
        account_deletion.delete_user_and_data(sess, env.uid)


def _revoke_both(env) -> None:
    for path in ("share", "share/no-memories"):
        resp = env.client.delete(f"/api/projects/{env.public_id}/{path}")
        assert resp.status_code == 204, resp.text


def _assert_nothing_left(env, tokens=TOKENS) -> None:
    for token in tokens:
        left = sorted(p.relative_to(env.tiles_dir).as_posix()
                      for p in (env.tiles_dir / token).rglob("*")) \
            if (env.tiles_dir / token).exists() else []
        assert not (env.tiles_dir / token).exists(), f"left on disk: {left[:5]}"
        assert token not in tile_renderer._feature_cache, "features left cached"


def _hold(monkeypatch, module, name):
    """Make module.name stop after it has run, until released.

    Returns (entered, release): *entered* is released once per call that has
    reached the hold.
    """
    real = getattr(module, name)
    entered, release = threading.Semaphore(0), threading.Event()

    def held(*a, **k):
        out = real(*a, **k)
        entered.release()
        assert release.wait(_WAIT)
        return out

    monkeypatch.setattr(module, name, held)
    return entered, release


def _refresh_in_flight(env, monkeypatch, delete) -> None:
    """The API-process refresh: the tokens are read and the trip loaded, the
    features are being built when *delete* runs to completion."""
    entered, release = _hold(monkeypatch, share_mod, "_build_features")
    refresh = threading.Thread(target=shared_module._refresh_share_tiles_once,
                               args=(env.pid,))
    refresh.start()
    assert entered.acquire(timeout=_WAIT)

    delete()

    release.set()
    refresh.join(_WAIT)
    assert not refresh.is_alive()
    env.drain()


# ── 1–3: a refresh in flight at the deletion or the revoke ───────────────────

def test_a_refresh_in_flight_when_the_trip_is_deleted_leaves_nothing(env, monkeypatch):
    _refresh_in_flight(env, monkeypatch, lambda: _delete_trip(env))
    _assert_nothing_left(env)


def test_a_refresh_in_flight_when_the_account_is_deleted_leaves_nothing(env, monkeypatch):
    _refresh_in_flight(env, monkeypatch, lambda: _delete_account(env, monkeypatch))
    with Session(env.engine) as sess:
        assert sess.get(UserInfo, env.uid) is None
    _assert_nothing_left(env)


def test_a_refresh_in_flight_when_the_links_are_revoked_leaves_nothing(env, monkeypatch):
    _refresh_in_flight(env, monkeypatch, lambda: _revoke_both(env))
    with Session(env.engine) as sess:
        assert sess.get(DBProject, env.pid) is not None   # the trip stays
    _assert_nothing_left(env)


def test_a_geo_request_in_flight_when_the_link_is_revoked_leaves_nothing(env, monkeypatch):
    """Past the link lookup, before its features build: the build finds the
    trip (a revoke keeps it), stores the features and starts a pre-render."""
    entered, release = _hold(monkeypatch, share_mod, "_resolve_link")
    answers: list = []
    request = threading.Thread(
        target=lambda: answers.append(env.client.get(f"/api/share/{TOKEN}/geo")))
    request.start()
    assert entered.acquire(timeout=_WAIT)

    resp = env.client.delete(f"/api/projects/{env.public_id}/share")
    assert resp.status_code == 204, resp.text

    release.set()
    request.join(_WAIT)
    env.drain()
    assert answers[0].status_code == 200     # already past the lookup: as before
    _assert_nothing_left(env, (TOKEN,))
    assert env.client.get(f"/api/share/{TOKEN}/geo").status_code == 404


# ── 4: the refresh runs in a worker process ──────────────────────────────────

def test_a_worker_refresh_the_api_cannot_reach_leaves_nothing(env, monkeypatch):
    """The renderer job holds its ticket and its build when the trip goes.
    The API's clear runs against the API process's own renderer state — its
    tickets, locks and futures — so nothing it does cancels the job."""
    entered, release = _hold(monkeypatch, tile_renderer, "_annotate_bboxes")
    shared_module._refresh_share_tiles_once(env.pid)   # hands both jobs to the pool
    for _ in TOKENS:
        assert entered.acquire(timeout=_WAIT)

    with monkeypatch.context() as api_process:
        for attr in ("_feature_cache", "_builds", "_build_ticket", "_pending_futures",
                     "_token_locks"):
            api_process.setattr(tile_renderer, attr, {})
        _delete_trip(env)
    # Back to the worker's state: its tickets still say "store".
    assert all(t in tile_renderer._build_ticket for t in TOKENS)

    release.set()
    env.drain()
    _assert_nothing_left(env)


def test_a_refresh_in_a_worker_writes_nothing_and_the_api_draws_on_demand(env, monkeypatch):
    """I2-1: the work-horse exits when the job returns and can kill a
    pre-render between a tile write and its check. So a worker's refresh
    starts none and builds no features; a live link is drawn by the API."""
    monkeypatch.setenv("TRAXJOURNEY_ROLE", "worker")
    submitted: list = []
    real_submit = tile_renderer._submit

    def recording_submit(token, work):
        submitted.append(token)
        real_submit(token, work)

    monkeypatch.setattr(tile_renderer, "_submit", recording_submit)
    built: list = []
    real_build = share_mod._build_features
    monkeypatch.setattr(share_mod, "_build_features",
                        lambda project: built.append(1) or real_build(project))

    shared_module._refresh_share_tiles_once(env.pid)
    env.drain()

    assert submitted == [], "a worker's refresh started a pre-render"
    assert built == [], "a worker's refresh built features nobody there serves"
    _assert_nothing_left(env)

    # Back in the API process: the live link's tile is drawn on demand.
    monkeypatch.setenv("TRAXJOURNEY_ROLE", "api")
    z, x, y = _tile_at(10)
    resp = env.client.get(f"/api/share/{TOKEN}/tiles/{z}/{x}/{y}.png")
    assert resp.status_code == 200
    assert resp.content.startswith(b"\x89PNG")
    assert list((env.tiles_dir / TOKEN).glob(f"*/{z}/{x}/{y}.png"))


# ── 5: a tile request in flight ──────────────────────────────────────────────

def test_a_tile_request_past_the_lookup_when_the_trip_goes_leaves_no_file(env, monkeypatch):
    monkeypatch.setattr(tile_renderer, "_submit_prerender", lambda *a, **k: None)
    entered, release = _hold(monkeypatch, share_mod, "_link_features")
    z, x, y = _tile_at(10)
    answers: list = []
    request = threading.Thread(target=lambda: answers.append(
        env.client.get(f"/api/share/{TOKEN}/tiles/{z}/{x}/{y}.png")))
    request.start()
    assert entered.acquire(timeout=_WAIT)    # it holds the features

    _delete_trip(env)

    release.set()
    request.join(_WAIT)
    assert answers[0].status_code == 200     # what the route answered before
    assert answers[0].content.startswith(b"\x89PNG")
    _assert_nothing_left(env, (TOKEN,))


# ── 6: a pre-render stops early ──────────────────────────────────────────────

def test_a_prerender_stops_within_one_zoom_level_of_the_link_going(env, monkeypatch):
    stop_at = 3
    zooms: list = []
    real_render = tile_renderer.render_tile

    def render(features, z, x, y):
        if z == stop_at and stop_at not in zooms:
            with Session(env.engine) as sess:      # the revoke's commit
                row = sess.get(DBProject, env.pid)
                row.share_token = None
                sess.add(row); sess.commit()
        zooms.append(z)
        return real_render(features, z, x, y)

    monkeypatch.setattr(tile_renderer, "render_tile", render)
    features = [{"geometry": {"coordinates": [[lon, lat] for lat, lon in _TRACK]},
                 "properties": {"type": "activity"}}]

    tile_renderer._do_prerender(TOKEN, "r0", features, share_mod._link_alive)

    assert max(zooms) == stop_at, f"rendered on to zoom {max(zooms)}"
    assert not (env.tiles_dir / TOKEN).exists()


# ── 7: a live link is unaffected ─────────────────────────────────────────────

def test_a_live_link_keeps_its_tiles_and_a_tile_from_disk_costs_no_check(env, monkeypatch):
    checks: list = []
    real_alive = share_mod._link_alive

    def counting_alive(token):
        checks.append(token)
        return real_alive(token)

    monkeypatch.setattr(share_mod, "_link_alive", counting_alive)

    shared_module._refresh_share_tiles_once(env.pid)
    env.drain()
    for token in TOKENS:
        assert (env.tiles_dir / token).is_dir()
        assert token in tile_renderer._feature_cache
    assert checks, "the refresh never checked the link"

    z, x, y = _tile_at(_MAX_ZOOM)            # pre-rendered
    checks.clear()
    resp = env.client.get(f"/api/share/{TOKEN}/tiles/{z}/{x}/{y}.png")
    assert resp.status_code == 200
    assert checks == [], "a tile served from disk read the database"

    z, x, y = _tile_at(_MAX_ZOOM + 4)        # drawn on demand
    resp = env.client.get(f"/api/share/{TOKEN}/tiles/{z}/{x}/{y}.png")
    assert resp.status_code == 200
    assert checks == [TOKEN], "one check per newly drawn tile"
    gens = [p.name for p in (env.tiles_dir / TOKEN).iterdir()]
    assert len(gens) == 1
    assert (env.tiles_dir / TOKEN / gens[0] / str(z) / str(x) / f"{y}.png").exists()


def test_a_failing_check_drops_the_tile_and_never_logs_the_token(env, caplog):
    def broken(_token):
        raise OSError(f"database unreachable for {TOKEN}")

    features = [{"geometry": {"coordinates": [[lon, lat] for lat, lon in _TRACK]},
                 "properties": {"type": "activity"}}]
    with caplog.at_level(logging.WARNING, logger="src.tile_renderer"):
        png = tile_renderer.get_or_create_tile(TOKEN, "r0", features, 0, 0, 0,
                                               alive=broken)
    assert png.startswith(b"\x89PNG")          # the request still gets its tile
    assert not (env.tiles_dir / TOKEN).exists()
    assert any("OSError" in r.getMessage() for r in caplog.records)
    assert not any(TOKEN in f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
