"""The share links' raster tiles are retired — issue #768.

What these pin:

* the tile route answers 410 to every request, live token or not, without
  reading the database;
* the share ``/geo`` is the owner's full-resolution geo with ``encoded=0``,
  from the same cache entry: same features, gzip, dropped by the
  ``bust_geo_cache`` every writer calls — also when the bust came from another
  process — and a 404 once the link or the trip is gone;
* the API start removes ``data/tiles`` and carries on when it cannot;
* two cold builds of one trip's share ``/geo`` at once log a warning that
  names the trip, never the token (R1-2 guard);
* nothing under ``api/`` or ``src/`` imports the renderer or mercantile.

A file-backed SQLite: the routes open sessions of their own, and the
concurrency test runs requests in threads.
"""
from __future__ import annotations

import ast
import base64
import json
import logging
import threading
from pathlib import Path

import polyline as polyline_lib
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

import api.geo as geo_mod
import api.share as share_mod
import models.db as db_module
from api.activities import activity_fields_router
from api.deps import get_current_user
from api.geo import router as geo_router
from api.project_shares import router as project_shares_router
from api.projects import router as projects_router
from api.share import router as share_router
from models.project_db import DBActivity, DBProject, DBProjectItem
from models.user import UserInfo

TOKEN = "tokRetiredFull7q"
TOKEN_NO_MEM = "tokRetiredNoMem3x"

_ROOT = Path(__file__).resolve().parent.parent
_TRACK = [(46.0, 7.0), (46.1, 7.2), (46.3, 7.5)]
_NEW_TRACK = [(44.0, 5.0), (44.2, 5.3), (44.5, 5.9)]


def _env(seed: int) -> str:
    """An envelope as ``EncryptedField.encode`` writes one (see
    test_activity_shared_rows.py)."""
    wrapped = b"\xfb\xff\xbf" * 24
    ciphertext = bytes([seed % 256]) * 41
    return (f"v1.{base64.b64encode(wrapped).decode()}"
            f".{base64.b64encode(ciphertext).decode()}")


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'retired.db').as_posix()}",
                           connect_args={"check_same_thread": False})
    monkeypatch.setattr(db_module, "engine", engine)
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_TRIP_DAYS", "FREE_MAX_PROJECTS"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)

    monkeypatch.setattr(geo_mod, "get_redis", lambda: None)
    geo_mod._geo_cache.clear()
    geo_mod._geo_gen.clear()
    geo_mod._track_cache.clear()
    for attr in ("_project_cache", "_project_meta_cache", "_details_cache", "_meta_cache"):
        monkeypatch.setattr(share_mod, attr, share_mod._TTLCache(ttl=60.0))
    monkeypatch.setattr(share_mod, "_invalidated", {})
    monkeypatch.setattr(share_mod, "_geo_builds", {})

    with Session(engine) as sess:
        owner = UserInfo(display_name="Owner", email="owner@e.com")
        sess.add(owner); sess.commit(); sess.refresh(owner)
        uid = owner.id
        trip = DBProject(user_info_id=uid, name="Alps",
                         share_token=TOKEN, share_token_no_memories=TOKEN_NO_MEM)
        sess.add(trip); sess.commit(); sess.refresh(trip)
        pid, trip_id = trip.id, trip.public_id
        sess.add(DBActivity(
            id=111, user_info_id=uid, name="Ride", type="Ride",
            distance=4000.0, moving_time=1000, elapsed_time=1200,
            start_date="2026-03-04T08:00:00Z", start_date_local="2026-03-04T09:00:00Z",
            summary_polyline=polyline_lib.encode(_TRACK),
            start_latlng_json=json.dumps(list(_TRACK[0])),
            end_latlng_json=json.dumps(list(_TRACK[-1])),
        ))
        sess.add(DBProjectItem(project_id=pid, position=0,
                               item_type="activity", activity_id=111))
        sess.add(DBProjectItem(
            project_id=pid, position=1, item_type="segment", segment_id="seg-1",
            segment_json=json.dumps({
                "id": "seg-1", "segment_type": "boat", "label": "Ferry",
                "start": {"lat": 46.3, "lon": 7.5}, "end": {"lat": 46.5, "lon": 8.0},
                "route_mode": "ferry",
                "route_polyline": json.dumps([[7.5, 46.3], [7.6, 46.1], [8.0, 46.5]]),
                "route_status": "resolved",
            }),
        ))
        sess.commit()

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(uid)}
    for router in (share_router, geo_router, projects_router, project_shares_router,
                   activity_fields_router):
        app.include_router(router)

    class Env:
        pass

    e = Env()
    e.client, e.engine, e.app = TestClient(app), engine, app
    e.uid, e.pid, e.trip_id = uid, pid, trip_id
    return e


def _set_track(env, points) -> None:
    with Session(env.engine) as sess:
        act = sess.get(DBActivity, 111)
        act.summary_polyline = polyline_lib.encode(points)
        sess.add(act)
        sess.commit()


def _activity_coords(resp) -> list:
    [feature] = [f for f in resp.json()["features"]
                 if f["properties"].get("type") == "activity"]
    return feature["geometry"]["coordinates"]


def _as_coords(points) -> list:
    return [[lon, lat] for lat, lon in points]


# ── (a) The tile route ───────────────────────────────────────────────────────

def test_the_tile_route_answers_410_without_touching_the_database(env, monkeypatch):
    with Session(env.engine) as sess:
        trip = sess.get(DBProject, env.pid)
        trip.share_token_no_memories = None  # a revoked link
        sess.add(trip); sess.commit()

    def no_db(*_a, **_k):
        raise AssertionError("the tile route read the database")

    monkeypatch.setattr(share_mod, "get_session", no_db)
    monkeypatch.setattr(db_module, "get_session", no_db)
    monkeypatch.setattr(share_mod, "_get_meta_project_and_type", no_db)
    monkeypatch.setattr(share_mod, "_get_project_and_type", no_db)

    for path in (f"{TOKEN}/tiles/3/4/2.png",          # live
                 f"{TOKEN_NO_MEM}/tiles/3/4/2.png",   # revoked
                 "no-such-token/tiles/0/0/0.png",     # never existed
                 f"{TOKEN}/tiles/99/-1/abc.png"):     # garbage coordinates
        resp = env.client.get(f"/api/share/{path}")
        assert resp.status_code == 410, path
        assert resp.content == b"", path


# ── (b) Same features as the owner's full-resolution geo ─────────────────────

def test_the_share_geo_is_the_owners_full_resolution_geo(env):
    owner = env.client.get(f"/api/geo/project?trip_id={env.trip_id}&encoded=0")
    assert owner.status_code == 200, owner.text
    for token in (TOKEN, TOKEN_NO_MEM):
        shared = env.client.get(f"/api/share/{token}/geo")
        assert shared.status_code == 200, shared.text
        assert shared.headers["content-encoding"] == "gzip"
        assert shared.json() == owner.json()
        # Served from the owner's cache entry, which the owner's call filled.
        assert shared.headers["x-cache"] == "HIT"


def test_the_share_geo_fills_the_entry_the_owner_reads(env):
    assert env.client.get(f"/api/share/{TOKEN}/geo").headers["x-cache"] == "MISS"
    owner = env.client.get(f"/api/geo/project?trip_id={env.trip_id}&encoded=0")
    assert owner.headers["x-cache"] == "HIT"
    assert _activity_coords(owner) == _as_coords(_TRACK)


# ── (c) An edit shows at once ────────────────────────────────────────────────

def test_an_edit_and_one_bust_show_on_the_share_geo(env):
    assert _activity_coords(env.client.get(f"/api/share/{TOKEN}/geo")) == _as_coords(_TRACK)

    _set_track(env, _NEW_TRACK)
    geo_mod.bust_geo_cache(env.pid)

    for token in (TOKEN, TOKEN_NO_MEM):
        assert _activity_coords(env.client.get(f"/api/share/{token}/geo")) \
            == _as_coords(_NEW_TRACK)


def test_an_encrypted_track_leaves_the_warm_share_geo(env):
    """End to end through the real writer, ``bust_geo_cache`` left real and
    the link's ``/geo`` warmed first (#735, R2-1)."""
    plaintext = json.dumps(_as_coords(_TRACK)[1])
    warm = env.client.get(f"/api/share/{TOKEN}/geo")
    assert plaintext in json.dumps(warm.json())

    resp = env.client.put("/api/activities/111", json={"summary_polyline": _env(1)})
    assert resp.status_code == 200, resp.text

    # The first request rebuilds (the warm entry is gone), the second reads
    # what it stored.
    for token, cache in ((TOKEN, "MISS"), (TOKEN_NO_MEM, "HIT")):
        shared = env.client.get(f"/api/share/{token}/geo")
        assert shared.status_code == 200
        assert shared.headers["x-cache"] == cache
        assert plaintext not in json.dumps(shared.json())
        assert not [f for f in shared.json()["features"]
                    if f["properties"].get("type") == "activity"]


# ── (d) A bust from another process ──────────────────────────────────────────

def test_a_bust_from_another_process_rebuilds_the_share_geo(env, monkeypatch):
    shared_gen = {"n": 4}
    monkeypatch.setattr(geo_mod, "_shared_generation", lambda _pid: shared_gen["n"])

    assert env.client.get(f"/api/share/{TOKEN}/geo").headers["x-cache"] == "MISS"
    assert env.client.get(f"/api/share/{TOKEN}/geo").headers["x-cache"] == "HIT"

    # A worker edits the trip and bumps the shared counter; this process's
    # local counter never moves.
    _set_track(env, _NEW_TRACK)
    shared_gen["n"] += 1

    resp = env.client.get(f"/api/share/{TOKEN}/geo")
    assert resp.headers["x-cache"] == "MISS"
    assert _activity_coords(resp) == _as_coords(_NEW_TRACK)


# ── (e) Revoked links and deleted trips ──────────────────────────────────────

def test_a_revoked_link_is_404_on_geo(env):
    assert env.client.get(f"/api/share/{TOKEN}/geo").status_code == 200  # warm
    assert env.client.delete(f"/api/projects/{env.trip_id}/share").status_code == 204
    assert env.client.get(f"/api/share/{TOKEN}/geo").status_code == 404
    assert env.client.get(f"/api/share/{TOKEN_NO_MEM}/geo").status_code == 200


def test_a_deleted_trip_is_404_on_geo(env):
    for token in (TOKEN, TOKEN_NO_MEM):
        assert env.client.get(f"/api/share/{token}/geo").status_code == 200  # warm
    assert env.client.delete(f"/api/projects/{env.trip_id}").status_code == 204
    for token in (TOKEN, TOKEN_NO_MEM):
        assert env.client.get(f"/api/share/{token}/geo").status_code == 404


def test_a_trip_gone_between_lookup_and_load_is_404(env, monkeypatch):
    assert env.client.get(f"/api/share/{TOKEN}").status_code == 200  # lookup cached
    monkeypatch.setattr(share_mod._repo, "get_project", lambda *_a, **_k: None)
    assert env.client.get(f"/api/share/{TOKEN}/geo").status_code == 404
    assert share_mod._geo_builds == {}


# ── (f) The API start removes data/tiles ─────────────────────────────────────

def _start_api(monkeypatch) -> int:
    """Run the API's lifespan against a fake scheduler; the /api/version status."""
    import api.router as router

    class _Scheduler:
        def add_job(self, *a, **k): pass
        def add_listener(self, *a, **k): pass
        def start(self): pass
        def shutdown(self, *a, **k): pass

    monkeypatch.setattr(router, "_IS_API_PROCESS", True)
    monkeypatch.setattr(router.alembic_command, "upgrade", lambda *a, **k: None)
    monkeypatch.setattr(router, "_check_schema_contract", lambda: None)
    monkeypatch.setattr(router, "seed_admin", lambda: None)
    monkeypatch.setattr(router, "sweep_orphaned_jobs", lambda: 0)
    monkeypatch.setattr(router, "sweep_orphaned_poster_jobs", lambda: 0)
    monkeypatch.setattr(router, "move_companion_avatars", lambda: None)
    monkeypatch.setattr(router, "_scheduler", _Scheduler())
    with TestClient(router.app) as client:
        return client.get("/api/version").status_code


def _old_tiles(tmp_path) -> Path:
    tiles = tmp_path / "data" / "tiles"
    tile = tiles / TOKEN / "r3" / "4" / "8" / "5.png"
    tile.parent.mkdir(parents=True)
    tile.write_bytes(b"\x89PNG old route")
    (tiles / "stray.txt").write_text("x")
    return tiles


def test_the_api_start_removes_the_tile_folder(tmp_path, monkeypatch):
    import api.router as router

    tiles = _old_tiles(tmp_path)
    monkeypatch.setattr(router, "_RETIRED_TILES_DIR", str(tiles))
    assert _start_api(monkeypatch) == 200
    assert not tiles.exists()
    assert (tmp_path / "data").is_dir()  # only the tile folder goes

    assert _start_api(monkeypatch) == 200  # and a start without one is fine


def test_a_failed_removal_does_not_stop_the_start(tmp_path, monkeypatch, caplog):
    import api.router as router

    tiles = _old_tiles(tmp_path)
    monkeypatch.setattr(router, "_RETIRED_TILES_DIR", str(tiles))

    def boom(path, *a, **k):
        raise PermissionError(f"cannot remove {path}/{TOKEN}")

    monkeypatch.setattr(router.shutil, "rmtree", boom)
    with caplog.at_level(logging.WARNING):
        assert _start_api(monkeypatch) == 200

    warnings = [r for r in caplog.records if "retired tile cache" in r.getMessage()]
    assert len(warnings) == 1
    assert "PermissionError" in warnings[0].getMessage()
    assert not any(TOKEN in f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records)


# ── (h) Concurrent cold builds are logged (R1-2 guard) ───────────────────────

def test_two_concurrent_cold_builds_log_the_overlap(env, monkeypatch, caplog):
    both_in = threading.Barrier(2, timeout=10)
    real_build = share_mod._build_features

    def build_when_both_in(project):
        both_in.wait()  # neither finishes before the other has started
        return real_build(project)

    monkeypatch.setattr(share_mod, "_build_features", build_when_both_in)

    results: list = []

    def fetch(token):
        results.append(TestClient(env.app).get(f"/api/share/{token}/geo"))

    threads = [threading.Thread(target=fetch, args=(t,)) for t in (TOKEN, TOKEN_NO_MEM)]
    with caplog.at_level(logging.WARNING, logger=share_mod.__name__):
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)

    assert [r.status_code for r in results] == [200, 200]
    assert [r.headers["x-cache"] for r in results] == ["MISS", "MISS"]
    overlaps = [r for r in caplog.records if "builds in flight" in r.getMessage()]
    assert len(overlaps) == 1
    assert f"2 builds in flight for trip {env.pid}" in overlaps[0].getMessage()
    assert not any(t in r.getMessage() for r in caplog.records
                   for t in (TOKEN, TOKEN_NO_MEM))
    assert share_mod._geo_builds == {}


def test_a_slow_build_logs_its_duration(env, monkeypatch, caplog):
    monkeypatch.setattr(share_mod, "_SLOW_SHARE_GEO_SECONDS", 0.0)
    with caplog.at_level(logging.WARNING, logger=share_mod.__name__):
        assert env.client.get(f"/api/share/{TOKEN}/geo").status_code == 200
    slow = [r for r in caplog.records if "took" in r.getMessage()]
    assert len(slow) == 1
    assert f"trip {env.pid}" in slow[0].getMessage()
    assert TOKEN not in slow[0].getMessage()
    assert not any("builds in flight" in r.getMessage() for r in caplog.records)


# ── (g) Nothing imports the renderer or mercantile ───────────────────────────

def _imported_modules(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def test_nothing_imports_the_renderer_or_mercantile():
    assert not (_ROOT / "src" / "tile_renderer.py").exists()
    offenders = []
    for top in ("api", "src"):
        for path in (_ROOT / top).rglob("*.py"):
            for name in _imported_modules(path):
                parts = name.split(".")
                if "tile_renderer" in parts or parts[0] == "mercantile":
                    offenders.append(f"{path.relative_to(_ROOT)}: {name}")
    assert offenders == []
