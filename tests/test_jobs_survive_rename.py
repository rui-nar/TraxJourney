"""Background work and create/import answers survive a rename (#681, U3).

Inside the server a trip is its row id (D7), which a rename keeps:

* a stats refresh and a route resolve queued before a rename still complete,
  against the renamed trip — their payloads carried its name before;
* ``POST /api/projects`` and ``POST /api/projects/import`` answer with the
  ``trip_id`` of the row they wrote, even when the trip is renamed right after
  its commit — they used to look it up again by name, and found nothing.
  (``/import-zip``: tests/test_import_zip.py.)
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

import api.projects as projects_mod
import api.project_transfer as transfer_mod
import api.segments as segments_mod
import models.db as db_module
import src.jobs.queue as queue_mod
from api.deps import get_current_user
from models.project_db import DBProject, DBRouteJob
from models.user import UserInfo
from src.project.project_io import ProjectIO


def _trip_id(name: str, owner: int | None = None) -> str:
    """The trip_id (#681) of the trip named *name* — *owner*'s, when given."""
    import models.db
    from models.project_db import DBProject
    from sqlmodel import select
    with models.db.get_session() as sess:
        query = select(DBProject.public_id).where(DBProject.name == name)
        if owner is not None:
            query = query.where(DBProject.user_info_id == owner)
        return sess.exec(query).one()


@pytest.fixture
def env(monkeypatch, tmp_path):
    """The real app, one account, a file-backed DB."""
    import api.router as router

    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_PROJECTS"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        user = UserInfo(display_name="owner", email="owner@e.com")
        sess.add(user)
        sess.commit()
        uid = user.id

    router.app.dependency_overrides[get_current_user] = lambda: {"sub": str(uid)}
    try:
        yield TestClient(router.app), engine, uid
    finally:
        router.app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _row(engine, uid: int, name: str) -> DBProject:
    with Session(engine) as sess:
        return sess.exec(select(DBProject).where(
            DBProject.user_info_id == uid, DBProject.name == name)).one()


def _rename(engine, uid: int, old: str, new: str) -> None:
    with Session(engine) as sess:
        row = sess.exec(select(DBProject).where(
            DBProject.user_info_id == uid, DBProject.name == old)).one()
        row.name = new
        sess.add(row)
        sess.commit()


# ── Queued jobs ───────────────────────────────────────────────────────────────

def test_a_stats_refresh_and_a_route_resolve_queued_before_a_rename_complete(
        env, monkeypatch):
    client, engine, uid = env
    assert client.post("/api/projects/", json={"name": "Alps"}).status_code == 201

    # Held, as a queue holds them, until the rename is done.
    queued: list = []

    def _hold(_queue, func, *args, background_tasks=None, **_kw):
        queued.append((func, args))
        return True

    monkeypatch.setattr(queue_mod, "enqueue", _hold)
    monkeypatch.setattr(segments_mod, "enqueue", _hold)

    r = client.post(f"/api/projects/{_trip_id('Alps')}/segments", json={
        "segment_type": "train", "label": "Geneva - Chamonix", "date": "2026-07-01",
        "start_lat": 46.21, "start_lon": 6.14, "end_lat": 45.92, "end_lon": 6.87})
    assert r.status_code == 201, r.text
    seg_id = r.json()["id"]
    r = client.post(f"/api/projects/{_trip_id('Alps')}/segments/{seg_id}/resolve-route", json={})
    assert r.status_code == 202, r.text
    names = [func.__name__ for func, _ in queued]
    assert "_refresh_stats_background" in names and "_resolve_route_job" in names

    r = client.put(f"/api/projects/{_trip_id('Alps')}", json={"new_name": "Pyrenees"})
    assert r.status_code == 200, r.text
    with Session(engine) as sess:
        row = sess.exec(select(DBProject).where(DBProject.name == "Pyrenees")).one()
        row.stats_json = None           # nothing computed but by the held job
        sess.add(row)
        sess.commit()

    line = [[6.14, 46.21], [6.5, 46.0], [6.87, 45.92]]
    monkeypatch.setattr(segments_mod, "_compute_segment_geometry",
                        lambda seg, params: segments_mod.SegmentGeometry(line, 2, False, "relation_endpoints"))
    for func, args in queued:
        func(*args)

    row = _row(engine, uid, "Pyrenees")
    assert row.stats_json is not None
    with Session(engine) as sess:
        project = segments_mod._repo.get_project(sess, row.id)
    (seg,) = [i.segment for i in project.items if i.item_type == "segment"]
    assert seg.route_status == "resolved"
    assert json.loads(seg.route_polyline) == line
    with Session(engine) as sess:
        (job,) = sess.exec(select(DBRouteJob)).all()
    assert (job.project_id, job.status) == (row.id, "done")


# ── Create and import answers ─────────────────────────────────────────────────

def _renamed_after(monkeypatch, module, method: str, engine, uid: int,
                   old: str, new: str) -> None:
    """Rename *old* to *new* right after ``module._repo.<method>`` commits."""
    real = getattr(module._repo, method)

    def _hooked(*args, **kwargs):
        result = real(*args, **kwargs)
        _rename(engine, uid, old, new)
        return result

    monkeypatch.setattr(module._repo, method, _hooked)


def test_a_trip_renamed_right_after_its_create_still_gets_its_trip_id(env, monkeypatch):
    client, engine, uid = env
    _renamed_after(monkeypatch, projects_mod, "create_project", engine, uid,
                   "Alps", "Pyrenees")

    r = client.post("/api/projects/", json={"name": "Alps"})

    assert r.status_code == 201, r.text
    assert r.json()["trip_id"] == _row(engine, uid, "Pyrenees").public_id


def test_a_trip_renamed_right_after_its_import_still_gets_its_trip_id(env, monkeypatch):
    client, engine, uid = env
    _renamed_after(monkeypatch, transfer_mod, "import_project", engine, uid,
                   "Alps", "Pyrenees")
    content = json.dumps({"version": 1, "name": "x", "items": [],
                          "activities": []}).encode("utf-8")

    r = client.post("/api/projects/import", files={
        "file": (f"Alps{ProjectIO.EXTENSION}", content, "application/json")})

    assert r.status_code == 201, r.text
    assert r.json()["trip_id"] == _row(engine, uid, "Pyrenees").public_id
