"""``/api/geo/project/low-res`` must load the project without heavy columns.

The payload is straight lines between each activity's start/end point plus
segment geometry — ``_compute_low_res_geo`` never reads ``summary_polyline`` or
``elevation_profile_json``. Loading them anyway meant every request paid for
those columns' SQLite overflow pages, which is why this endpoint took 13 s on a
cold cache in issue #178 — the client's whole budget for the pair of requests
its activity panel blocks on.
"""
from __future__ import annotations

import json

import polyline as polyline_lib
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import api.geo as geo_mod
import models.db as db_module
from api.deps import get_current_user
from api.geo import router as geo_router
from models.project_db import DBActivity, DBProject, DBProjectItem
from models.user import UserInfo

_LINE = [(60.0, 24.0), (60.5, 24.5), (61.0, 25.0)]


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
def env(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        user = UserInfo(display_name="Alice", email="a@b.c")
        sess.add(user)
        sess.commit()
        sess.refresh(user)
        uid = user.id
        project = DBProject(user_info_id=uid, name="Trip")
        sess.add(project)
        sess.commit()
        sess.refresh(project)

        sess.add(DBActivity(
            id=111, user_info_id=uid, name="Ride", type="Ride",
            start_date="2026-06-01T00:00:00Z",
            summary_polyline=polyline_lib.encode(_LINE),
            elevation_profile_json=json.dumps(
                {"distances_km": [0.0, 1.0], "elevations_m": [10.0, 20.0]}),
            start_latlng_json=json.dumps(list(_LINE[0])),
            end_latlng_json=json.dumps(list(_LINE[-1])),
        ))
        sess.add(DBProjectItem(project_id=project.id, position=0,
                               item_type="activity", activity_id=111))
        sess.commit()

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(uid), "email": "a@b.c"}
    app.include_router(geo_router)
    yield TestClient(app), uid


def test_the_project_is_loaded_without_the_heavy_columns(env, monkeypatch):
    client, _uid = env
    seen: list[dict] = []
    orig = geo_mod._repo.get_project

    def _spy(*args, **kwargs):
        seen.append(kwargs)
        return orig(*args, **kwargs)

    monkeypatch.setattr(geo_mod._repo, "get_project", _spy)

    assert client.get(f"/api/geo/project/low-res?trip_id={_trip_id('Trip')}").status_code == 200
    assert seen, "the endpoint no longer loads the project through _repo.get_project"
    assert all(kw.get("include_heavy") is False for kw in seen), (
        f"low-res still reads the deferred heavy columns: {seen}")


def test_the_payload_is_unchanged_by_the_lighter_load(env):
    """Straight lines come from start/end latlng — never from the polyline."""
    client, _uid = env
    feats = client.get(f"/api/geo/project/low-res?trip_id={_trip_id('Trip')}").json()["features"]
    acts = [f for f in feats if f["properties"]["type"] == "activity"]
    assert len(acts) == 1
    assert acts[0]["geometry"]["coordinates"] == [
        [_LINE[0][1], _LINE[0][0]],
        [_LINE[-1][1], _LINE[-1][0]],
    ]


def test_a_second_identical_request_is_served_from_cache(env, monkeypatch):
    """The endpoint must not recompute from scratch on a cache-warm repeat."""
    client, _uid = env
    seen: list[dict] = []
    orig = geo_mod._repo.get_project

    def _spy(*args, **kwargs):
        seen.append(kwargs)
        return orig(*args, **kwargs)

    monkeypatch.setattr(geo_mod._repo, "get_project", _spy)

    first = client.get(f"/api/geo/project/low-res?trip_id={_trip_id('Trip')}")
    assert first.status_code == 200
    assert first.headers["x-cache"] == "MISS"
    assert len(seen) == 1

    second = client.get(f"/api/geo/project/low-res?trip_id={_trip_id('Trip')}")
    assert second.status_code == 200
    assert second.headers["x-cache"] == "HIT"
    assert len(seen) == 1, "a cache HIT must not touch the DB again"
    assert second.json() == first.json()


# ── A failed segment is discoverable on the map itself ──
#
# route_status wasn't in the low-res geo feature properties at all — a failed
# resolve rendered as an ordinary great-circle line forever, with no signal on
# the map (see flutter_client map_panel.dart's _kFailedRouteColor), only in the
# tile list's "tap to retry" row.

def test_a_failed_segment_carries_route_status_in_low_res_geo(monkeypatch):
    from src.models.project import ConnectingSegment, ProjectItem, SegmentEndpoint
    from src.project.project_io import ProjectIO

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        user = UserInfo(display_name="Bob", email="bob@example.com")
        sess.add(user)
        sess.commit()
        sess.refresh(user)
        uid = user.id
        project = DBProject(user_info_id=uid, name="Trip")
        sess.add(project)
        sess.commit()
        sess.refresh(project)

        seg = ConnectingSegment(
            id="seg-1", segment_type="boat", label="Ferry",
            start=SegmentEndpoint(60.17, 24.94), end=SegmentEndpoint(59.44, 24.75),
            route_status="failed", route_error="no ferry route found",
        )
        item = ProjectItem(item_type="segment", segment=seg)
        sess.add(DBProjectItem(
            project_id=project.id, position=0, item_type="segment",
            segment_json=json.dumps(ProjectIO._serialise_item(item)["segment"]),
        ))
        sess.commit()

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": str(uid), "email": "bob@example.com"}
    app.include_router(geo_router)
    client = TestClient(app)

    feats = client.get(f"/api/geo/project/low-res?trip_id={_trip_id('Trip')}").json()["features"]
    segs = [f for f in feats if f["properties"]["type"] == "segment"]
    assert len(segs) == 1
    assert segs[0]["properties"]["route_status"] == "failed"
