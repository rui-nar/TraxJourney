"""A rename loses nothing (#681, U7).

A trip is addressed by its ``trip_id`` everywhere, and inside the server by
its row id (D7), so a co-owner renaming it changes nothing for anyone else:

* the owner and a member reach the trip on the same ``trip_id`` afterwards,
  for its metadata, stats, video plan, export, members, map and a new memory;
* a stats refresh queued before the rename completes, on the renamed trip.

The rename is the co-owner's, not the owner's: a lookup by the caller's own
trips, or by the owner's trip under its old name, would both go unnoticed if
the owner renamed and read back their own trip.
"""
from __future__ import annotations

import polyline as polyline_lib
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

import api.segments as segments_mod
import api.video as video_api
import models.db as db_module
import src.jobs.queue as queue_mod
from api.deps import get_current_user
from models.project_db import DBActivity, DBProject, DBProjectItem, DBProjectMember
from models.user import UserInfo


@pytest.fixture
def env(monkeypatch, tmp_path):
    """The real app, an owner, an editor and a co-owner, a file-backed DB."""
    import api.router as router

    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_PROJECTS", "FREE_MAX_VIDEOS_PER_MONTH", "FREE_MAX_VIDEO_HEIGHT"):
        monkeypatch.delenv(var, raising=False)
    # A video can be made, so the plan runs the whole timeline.
    monkeypatch.setattr(video_api, "queue_has_workers", lambda name: True)
    monkeypatch.setattr(video_api, "ffmpeg_available", lambda: True)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        users = {who: UserInfo(display_name=who, email=f"{who}@e.com")
                 for who in ("owner", "member", "coowner")}
        sess.add_all(users.values())
        sess.commit()
        uids = {who: u.id for who, u in users.items()}

    who = {"uid": uids["owner"]}
    router.app.dependency_overrides[get_current_user] = lambda: {"sub": str(who["uid"])}

    def act_as(name: str) -> None:
        who["uid"] = uids[name]

    try:
        yield TestClient(router.app), engine, uids, act_as
    finally:
        router.app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _add_activity(engine, owner: int, project_id: int) -> None:
    """One plain ride on the trip, so its map, stats and video have content."""
    with Session(engine) as sess:
        sess.add(DBActivity(
            id=101, user_info_id=owner, name="Ride", type="Ride",
            distance=5000.0, moving_time=1200, elapsed_time=1300,
            start_date="2026-06-10T09:00:00Z", start_date_local="2026-06-10T09:00:00Z",
            start_latlng_json="[48.0, 2.0]", end_latlng_json="[48.02, 2.03]",
            summary_polyline=polyline_lib.encode(
                [(48.0, 2.0), (48.01, 2.01), (48.02, 2.03)])))
        sess.add(DBProjectItem(project_id=project_id, position=0, uid="ride-101",
                               item_type="activity", activity_id=101))
        sess.commit()


def test_a_co_owner_rename_keeps_every_route_and_the_queued_refresh(env, monkeypatch):
    client, engine, uids, act_as = env

    # The owner creates the trip; a member and a co-owner join it.
    r = client.post("/api/projects/", json={"name": "Alps"})
    assert r.status_code == 201, r.text
    trip_id = r.json()["trip_id"]
    with Session(engine) as sess:
        project_id = sess.exec(
            select(DBProject.id).where(DBProject.public_id == trip_id)).one()
        sess.add(DBProjectMember(project_id=project_id, user_info_id=uids["member"],
                                 role="editor", invited_by=uids["owner"]))
        sess.add(DBProjectMember(project_id=project_id, user_info_id=uids["coowner"],
                                 role="co-owner", invited_by=uids["owner"]))
        sess.commit()
    _add_activity(engine, uids["owner"], project_id)

    # A stats refresh, held as a queue holds it until the rename is done.
    queued: list = []

    def _hold(_queue, func, *args, background_tasks=None, **_kw):
        queued.append((func, args))
        return True

    monkeypatch.setattr(queue_mod, "enqueue", _hold)
    monkeypatch.setattr(segments_mod, "enqueue", _hold)
    r = client.post(f"/api/projects/{trip_id}/segments", json={
        "segment_type": "train", "label": "Geneva - Chamonix", "date": "2026-06-10",
        "start_lat": 46.21, "start_lon": 6.14, "end_lat": 45.92, "end_lon": 6.87})
    assert r.status_code == 201, r.text
    assert "_refresh_stats_background" in [func.__name__ for func, _ in queued]

    # The co-owner renames it.
    act_as("coowner")
    r = client.put(f"/api/projects/{trip_id}", json={"new_name": "Pyrenees"})
    assert r.status_code == 200, r.text
    assert (r.json()["trip_id"], r.json()["name"]) == (trip_id, "Pyrenees")
    with Session(engine) as sess:
        row = sess.get(DBProject, project_id)
        assert (row.name, row.public_id) == ("Pyrenees", trip_id)
        row.stats_json = None           # nothing computed but by the held job
        sess.add(row)
        sess.commit()

    # The queued refresh completes, on the renamed trip.
    for func, args in queued:
        func(*args)
    with Session(engine) as sess:
        assert sess.get(DBProject, project_id).stats_json is not None

    # The owner and the member reach the trip on the same id.
    for who in ("owner", "member"):
        act_as(who)
        base = f"/api/projects/{trip_id}"

        r = client.get(f"{base}/meta")
        assert r.status_code == 200, (who, r.text)
        assert r.json()["name"] == "Pyrenees"
        assert r.json()["owner_id"] == uids["owner"]

        r = client.get(f"{base}/stats")
        assert r.status_code == 200, (who, r.text)

        r = client.post(f"{base}/video/plan", json={"length_s": 30})
        assert r.status_code == 200, (who, r.text)
        assert r.json()["clips"], (who, r.json())

        r = client.get(f"{base}/export")
        assert r.status_code == 200, (who, r.text)
        assert "Pyrenees" in r.headers["content-disposition"]

        r = client.get(f"{base}/members")
        assert r.status_code == 200, (who, r.text)
        assert {m["user_id"] for m in r.json()["members"]} >= {
            uids["member"], uids["coowner"]}

        r = client.get("/api/geo/project", params={"trip_id": trip_id})
        assert r.status_code == 200, (who, r.text)
        assert r.json()["features"], (who, r.json())

        r = client.post("/api/memories/", json={
            "trip_id": trip_id, "date": "2026-06-10", "name": f"by {who}",
            "geo_mode": "custom", "lat": 48.0, "lon": 2.0})
        assert r.status_code == 201, (who, r.text)

    with Session(engine) as sess:
        assert sess.exec(select(DBProject.id)).all() == [project_id]


def test_no_route_takes_a_trip_name_or_owner():
    """Nothing in the server can address a trip by name or owner (#681, D2)."""
    from api.router import app
    from tests.test_project_cache_invalidation import _all_routes

    offending = []
    for route in _all_routes(app.routes):
        if not isinstance(route, APIRoute):
            continue
        params = route.dependant.path_params + route.dependant.query_params
        names = {p.alias for p in params}
        if names & {"owner", "project", "project_name"} or (
                route.path.startswith("/api/projects") and "name" in names):
            offending.append(f"{sorted(route.methods)} {route.path} {sorted(names)}")
    assert not offending, "\n".join(offending)
