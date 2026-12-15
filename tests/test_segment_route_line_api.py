"""Choosing the rail line a train segment is drawn on (issue #780).

Covers the segment side of the line choice, against a stubbed rail resolver:
  - a resolve stores the lines it could have drawn, and every later resolve
    passes the user's choice back as ``prefer_relations``;
  - PUT .../segments/{id}/route-line with a key or null (Conventions, Endpoint);
  - a choice a resolve could not draw is kept and flagged, never erased;
  - the segment update clears what belonged to another leg or to the rail route;
  - the four fields survive a .traxj export and import.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import api.segments as segments_mod
import models.db as db_module
import src.jobs.queue as queue_mod
from api.deps import get_current_user
from api.segments import router as segments_router
from models.project_db import DBProject
from models.user import UserInfo
from src.models.project import ConnectingSegment, Project, ProjectItem
from src.project.project_io import ProjectIO

PARIS = (48.8768, 2.3592)
STRASBOURG = (48.5850, 7.7350)


@dataclass
class _Line:
    """Stands in for U2's ``RailLine``: the Convention fields and ``to_dict``."""
    key: str
    label: str
    length_km: float
    relation_ids: list = field(default_factory=list)
    shortest: bool = False
    preview: str = "_p~iF~ps|U_ulLnnqC"

    def to_dict(self) -> dict:
        return asdict(self)


LGV = _Line("r100", "via Champagne-Ardenne TGV", 438.0, [100, 101], shortest=True)
NANCY = _Line("r200", "via Nancy", 500.0, [200])
METZ = _Line("r300", "via Metz", 520.0, [300, 301])

#: The track each line is drawn with, so a test can tell which one was drawn.
_TRACKS = {
    "r100": [[2.3592, 48.8768], [4.4, 49.0], [7.735, 48.585]],
    "r200": [[2.3592, 48.8768], [6.17, 48.69], [7.735, 48.585]],
    "r300": [[2.3592, 48.8768], [6.18, 49.11], [7.735, 48.585]],
}
_CHORD = [[2.3592, 48.8768], [7.735, 48.585]]


class FakeRail:
    """A ``get_rail_geometry`` that answers per the Conventions (resolver result).

    It knows ``lines`` (the first is its default) and answers with ``strategy``.
    A relation strategy draws the preferred line when one of its relations is
    among ``lines``; strategy C and ``straight`` draw no line and offer none.
    """

    def __init__(self):
        self.lines = [LGV, NANCY, METZ]
        self.strategy = "relation_endpoints"
        self.calls: list = []

    def __call__(self, stops, prefer_relations=None):
        self.calls.append(None if prefer_relations is None else list(prefer_relations))
        if self.strategy not in ("relation_uic", "relation_endpoints"):
            return SimpleNamespace(
                polyline=_CHORD, strategy=self.strategy,
                degraded=self.strategy == "straight", source="local",
                lines=[], line_key=None,
                preference_found=None if prefer_relations is None else False)
        drawn, found = self.lines[0], None
        if prefer_relations is not None:
            match = next((line for line in self.lines
                          if set(line.relation_ids) & set(prefer_relations)), None)
            found = match is not None
            drawn = match or drawn
        offered = self.lines if len(self.lines) >= 2 else []
        return SimpleNamespace(
            polyline=_TRACKS[drawn.key], strategy=self.strategy, degraded=False,
            source="local", lines=offered,
            line_key=drawn.key if offered else None, preference_found=found)


# ── Harness ──────────────────────────────────────────────────────────────────

@pytest.fixture
def env(monkeypatch):
    # One shared connection: requests here run one at a time, never at once.
    engine = create_engine("sqlite:///:memory:",
                           connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    monkeypatch.setattr(db_module, "engine", engine)
    for name in ("bust_geo_cache", "warm_geo_cache", "warm_meta_cache"):
        monkeypatch.setattr(segments_mod, name, lambda *a, **k: None)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        user = UserInfo(display_name="A", email="a@e.com")
        sess.add(user); sess.commit(); sess.refresh(user)
        trip = DBProject(user_info_id=user.id, name="My Trip")
        sess.add(trip); sess.commit(); sess.refresh(trip)
        uid, pid, trip_id = user.id, trip.id, trip.public_id

    # Every resolve is queued here instead of run, so a test runs it when it
    # chooses — and can see that none was queued. Other jobs (the stats
    # refresh a segment write queues) are dropped.
    queued: list = []

    def _enqueue(_queue, func, *args, **_kwargs):
        if func.__name__ == "_resolve_route_job":
            queued.append((func, args))
        return True

    monkeypatch.setattr(segments_mod, "enqueue", _enqueue)
    monkeypatch.setattr(queue_mod, "enqueue", _enqueue)

    rail = FakeRail()
    monkeypatch.setattr("src.services.overpass_service.get_rail_geometry", rail)

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(uid), "email": "a@e.com"}
    app.include_router(segments_router)
    return SimpleNamespace(client=TestClient(app), engine=engine, pid=pid,
                           trip_id=trip_id, queued=queued, rail=rail)


def _segment_body(**overrides) -> dict:
    body = {
        "segment_type": "train", "label": "Paris Est -> Strasbourg",
        "start_lat": PARIS[0], "start_lon": PARIS[1],
        "end_lat": STRASBOURG[0], "end_lon": STRASBOURG[1],
        "date": "2026-11-02",
    }
    body.update(overrides)
    return body


def _create(env, **overrides) -> str:
    resp = env.client.post(f"/api/projects/{env.trip_id}/segments",
                           json=_segment_body(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _set(env, seg_id: str, **fields) -> None:
    with Session(env.engine) as sess:
        assert segments_mod._repo.update_segment_fields(sess, env.pid, seg_id, fields)
        sess.commit()


def _load(env, seg_id: str) -> ConnectingSegment:
    with Session(env.engine) as sess:
        project = segments_mod._repo.get_project(sess, env.pid)
    return next(i.segment for i in project.items
                if i.item_type == "segment" and i.segment.id == seg_id)


def _run_queued(env) -> None:
    jobs, env.queued[:] = list(env.queued), []
    for func, args in jobs:
        func(*args)


def _resolve(env, seg_id: str, params: dict | None = None) -> None:
    """One resolve as the trigger and the sweeps run it: the job, by row id."""
    segments_mod._resolve_route_job(env.pid, seg_id, params or {})


def _resolved(env, **overrides) -> str:
    """A train segment resolved on the LGV, offering all three lines."""
    seg_id = _create(env, **overrides)
    _resolve(env, seg_id)
    return seg_id


def _put_line(env, seg_id: str, key, **extra):
    return env.client.put(
        f"/api/projects/{env.trip_id}/segments/{seg_id}/route-line",
        json={"key": key, **extra})


def _choose(env, seg_id: str, key: str) -> None:
    """Choose *key* and let its resolve run."""
    resp = _put_line(env, seg_id, key)
    assert resp.status_code == 202, resp.text
    _run_queued(env)


# ── A resolve stores the lines ───────────────────────────────────────────────

def test_a_resolve_stores_its_three_lines(env):
    seg_id = _resolved(env)

    seg = _load(env, seg_id)
    assert seg.route_lines == [LGV.to_dict(), NANCY.to_dict(), METZ.to_dict()]
    assert seg.route_line == "r100"
    assert seg.route_line_prefer == []
    assert seg.route_line_lost is False
    assert json.loads(seg.route_polyline) == _TRACKS["r100"]
    # No choice, no preference: the resolver is called as it always was.
    assert env.rail.calls == [None]


def test_the_lines_reach_the_segment_dict(env):
    seg_id = _resolved(env)
    d = _load(env, seg_id).to_dict()
    assert [line["key"] for line in d["route_lines"]] == ["r100", "r200", "r300"]
    assert d["route_line"] == "r100"
    assert d["route_line_prefer"] == []
    assert d["route_line_lost"] is False


# ── PUT .../route-line with a key ─────────────────────────────────────────────

def test_choosing_a_stored_line_resolves_with_it_preferred(env):
    seg_id = _resolved(env)

    resp = _put_line(env, seg_id, "r200")
    assert resp.status_code == 202, resp.text
    assert resp.json() == {"status": "pending", "route_status": "pending"}
    seg = _load(env, seg_id)
    assert seg.route_status == "pending"
    assert seg.route_line_prefer == [200]
    assert seg.route_line == "r200"
    assert len(env.queued) == 1

    _run_queued(env)
    assert env.rail.calls[-1] == [200]
    seg = _load(env, seg_id)
    assert seg.route_status == "resolved"
    assert seg.route_line == "r200"
    assert json.loads(seg.route_polyline) == _TRACKS["r200"]
    assert seg.route_line_prefer == [200]
    assert seg.route_line_lost is False


def test_an_unknown_key_is_refused(env):
    seg_id = _resolved(env)
    resp = _put_line(env, seg_id, "r999")
    assert resp.status_code == 400
    assert _load(env, seg_id).route_line_prefer == []
    assert env.queued == []


def test_a_non_train_segment_is_refused(env):
    seg_id = _create(env, segment_type="boat")
    _set(env, seg_id, route_mode="ferry", route_status="resolved",
         route_lines=[LGV.to_dict(), NANCY.to_dict()])
    assert _put_line(env, seg_id, "r200").status_code == 400
    assert _put_line(env, seg_id, None).status_code == 400
    assert env.queued == []


def test_a_missing_segment_is_404(env):
    assert _put_line(env, "nope", "r200").status_code == 404
    assert _put_line(env, "nope", None).status_code == 404


def test_an_edited_track_needs_force(env):
    seg_id = _resolved(env)
    env.client.put(f"/api/projects/{env.trip_id}/segments/{seg_id}/track",
                   json={"points": [{"lat": 48.87, "lng": 2.35},
                                    {"lat": 48.58, "lng": 7.73}]})
    assert _load(env, seg_id).route_edited is True

    resp = _put_line(env, seg_id, "r200")
    assert resp.status_code == 409
    seg = _load(env, seg_id)
    assert seg.route_line_prefer == []
    assert seg.route_edited is True
    assert env.queued == []

    resp = _put_line(env, seg_id, "r200", force=True)
    assert resp.status_code == 202, resp.text
    _run_queued(env)
    seg = _load(env, seg_id)
    assert env.rail.calls[-1] == [200]
    assert seg.route_edited is False
    assert seg.route_line == "r200"


# ── A choice survives resolves that cannot draw it ───────────────────────────

def test_a_lost_preference_is_flagged_and_kept(env):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")

    env.rail.lines = [LGV, METZ]          # the data no longer holds the Nancy line
    _resolve(env, seg_id)

    seg = _load(env, seg_id)
    assert env.rail.calls[-1] == [200]
    assert seg.route_line_lost is True
    assert seg.route_line_prefer == [200]
    assert seg.route_line == "r100"
    assert [line["key"] for line in seg.route_lines] == ["r100", "r300"]


def test_a_lost_choice_with_one_line_left_is_still_flagged(env):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")

    env.rail.lines = [LGV]
    _resolve(env, seg_id)

    seg = _load(env, seg_id)
    assert seg.route_lines == []
    assert seg.route_line is None
    assert seg.route_line_lost is True
    assert seg.route_line_prefer == [200]


def test_finding_the_preference_again_clears_the_flag(env):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")
    env.rail.lines = [LGV, METZ]
    _resolve(env, seg_id)
    assert _load(env, seg_id).route_line_lost is True

    env.rail.lines = [LGV, NANCY, METZ]
    _resolve(env, seg_id)

    seg = _load(env, seg_id)
    assert seg.route_line_lost is False
    assert seg.route_line == "r200"
    assert seg.route_line_prefer == [200]


@pytest.mark.parametrize("strategy", ["straight", "coordinate_dijkstra"])
def test_a_result_with_no_lines_keeps_the_choice_and_flags_it(env, strategy):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")

    env.rail.strategy = strategy
    _resolve(env, seg_id)
    seg = _load(env, seg_id)
    assert seg.route_line_prefer == [200]
    assert seg.route_line_lost is True
    assert seg.route_lines == []
    assert seg.route_line is None

    # The next rail resolve still asks for the chosen line, and draws it.
    env.rail.strategy = "relation_endpoints"
    _resolve(env, seg_id)
    assert env.rail.calls[-1] == [200]
    seg = _load(env, seg_id)
    assert seg.route_line == "r200"
    assert seg.route_line_lost is False


def _match_train(monkeypatch):
    from src.services.hafas_service import TrainRoute
    stops = [{"lat": PARIS[0], "lon": PARIS[1]},
             {"lat": STRASBOURG[0], "lon": STRASBOURG[1]}]
    track = [[2.3592, 48.8768], [5.0, 48.9], [7.735, 48.585]]
    monkeypatch.setattr("src.services.hafas_service.get_train_route",
                        lambda **_kw: TrainRoute(stops, track))
    return track


def test_a_matched_train_clears_the_flag_and_the_lines_and_keeps_the_choice(
        env, monkeypatch):
    seg_id = _resolved(env, train_number="TGV 2401")
    _choose(env, seg_id, "r200")
    env.rail.lines = [LGV, METZ]
    _resolve(env, seg_id)
    assert _load(env, seg_id).route_line_lost is True

    track = _match_train(monkeypatch)
    calls = len(env.rail.calls)
    _resolve(env, seg_id, {"train_number": "TGV 2401"})

    seg = _load(env, seg_id)
    assert len(env.rail.calls) == calls      # the train's own track, no rail resolve
    assert seg.route_strategy == "motis_trip"
    assert json.loads(seg.route_polyline) == track
    assert seg.route_line_lost is False
    assert seg.route_line_prefer == [200]
    assert seg.route_lines == []
    assert seg.route_line is None


def test_a_matched_train_clears_the_lines(env, monkeypatch):
    seg_id = _resolved(env, train_number="TGV 2401")
    assert len(_load(env, seg_id).route_lines) == 3

    _match_train(monkeypatch)
    _resolve(env, seg_id, {"train_number": "TGV 2401"})

    seg = _load(env, seg_id)
    assert seg.route_lines == []
    assert seg.route_line is None
    assert seg.route_line_lost is False


def test_a_later_automatic_resolve_passes_the_stored_preference(env):
    """The stale-resolver sweep queues the same job, which reads the choice."""
    from src.jobs.route_jobs import sweep_stale_resolver_segments

    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")
    _set(env, seg_id, route_resolver_version=0)   # as if the resolver were bumped

    assert sweep_stale_resolver_segments() == 1
    _run_queued(env)

    assert env.rail.calls[-1] == [200]
    seg = _load(env, seg_id)
    assert seg.route_line == "r200"
    assert seg.route_line_prefer == [200]


def test_a_retry_through_resolve_route_passes_the_stored_preference(env):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")

    resp = env.client.post(
        f"/api/projects/{env.trip_id}/segments/{seg_id}/resolve-route", json={})
    assert resp.status_code == 202
    _run_queued(env)
    assert env.rail.calls[-1] == [200]
    assert _load(env, seg_id).route_line == "r200"


# ── PUT .../route-line with key null ─────────────────────────────────────────

def test_null_on_a_lost_choice_clears_it_without_a_resolve(env):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")
    env.rail.lines = [LGV, METZ]
    _resolve(env, seg_id)
    before = _load(env, seg_id)
    calls = len(env.rail.calls)

    resp = _put_line(env, seg_id, None)
    assert resp.status_code == 200, resp.text
    assert resp.json()["route_status"] == "resolved"
    seg = _load(env, seg_id)
    assert seg.route_line_prefer == []
    assert seg.route_line_lost is False
    assert seg.route_polyline == before.route_polyline
    assert seg.route_status == "resolved"
    assert env.queued == []
    assert len(env.rail.calls) == calls


def test_null_on_a_drawn_choice_resolves_with_no_preference(env):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")

    resp = _put_line(env, seg_id, None)
    assert resp.status_code == 202, resp.text
    assert resp.json() == {"status": "pending", "route_status": "pending"}
    seg = _load(env, seg_id)
    assert seg.route_line_prefer == []
    assert seg.route_status == "pending"

    _run_queued(env)
    assert env.rail.calls[-1] is None
    seg = _load(env, seg_id)
    assert seg.route_line == "r100"
    assert json.loads(seg.route_polyline) == _TRACKS["r100"]
    assert seg.route_line_lost is False


def test_null_on_an_edited_track_never_resolves(env):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")
    points = [{"lat": 48.87, "lng": 2.35}, {"lat": 48.7, "lng": 5.0},
              {"lat": 48.58, "lng": 7.73}]
    env.client.put(f"/api/projects/{env.trip_id}/segments/{seg_id}/track",
                   json={"points": points})
    manual = _load(env, seg_id).route_polyline

    resp = _put_line(env, seg_id, None, force=True)
    assert resp.status_code == 200, resp.text
    seg = _load(env, seg_id)
    assert seg.route_line_prefer == []
    assert seg.route_line_lost is False
    assert seg.route_edited is True
    assert seg.route_polyline == manual
    assert seg.route_strategy == "manual"
    assert env.queued == []


def test_null_on_a_matched_train_keeps_its_track(env, monkeypatch):
    """U3-R1-1: a matched train keeps the choice with the flag off, but its
    track is the train's own, not the choice, and nothing could restore it."""
    seg_id = _resolved(env, train_number="TGV 2401")
    _choose(env, seg_id, "r200")
    track = _match_train(monkeypatch)
    _resolve(env, seg_id, {"train_number": "TGV 2401"})
    before = _load(env, seg_id)
    assert before.route_strategy == "motis_trip"
    assert before.route_line_prefer == [200]
    assert before.route_line_lost is False
    calls = len(env.rail.calls)

    resp = _put_line(env, seg_id, None)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "ok", "route_status": "resolved"}
    seg = _load(env, seg_id)
    assert seg.route_line_prefer == []
    assert seg.route_line_lost is False
    assert seg.route_strategy == "motis_trip"
    assert seg.route_polyline == before.route_polyline
    assert json.loads(seg.route_polyline) == track
    assert env.queued == []
    assert len(env.rail.calls) == calls


@pytest.mark.parametrize("strategy", ["straight", "coordinate_dijkstra"])
def test_null_on_a_track_with_no_line_never_resolves(env, strategy):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")
    env.rail.strategy = strategy
    _resolve(env, seg_id)
    # The verdict flags the choice lost; clear the flag so the strategy
    # alone has to keep the track.
    _set(env, seg_id, route_line_lost=False)
    before = _load(env, seg_id)

    resp = _put_line(env, seg_id, None)
    assert resp.status_code == 200, resp.text
    seg = _load(env, seg_id)
    assert seg.route_line_prefer == []
    assert seg.route_line_lost is False
    assert seg.route_strategy == strategy
    assert seg.route_polyline == before.route_polyline
    assert env.queued == []


def test_null_on_a_great_circle_train_clears_the_fields(env):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")
    _set(env, seg_id, route_mode="great_circle", route_line_lost=True)

    resp = _put_line(env, seg_id, None)
    assert resp.status_code == 200, resp.text
    seg = _load(env, seg_id)
    assert seg.route_line_prefer == []
    assert seg.route_line_lost is False
    assert env.queued == []


def test_null_with_no_choice_answers_200(env):
    seg_id = _resolved(env)
    resp = _put_line(env, seg_id, None)
    assert resp.status_code == 200
    assert resp.json()["route_status"] == "resolved"
    assert env.queued == []


def test_the_key_is_required(env):
    seg_id = _resolved(env)
    assert env.client.put(
        f"/api/projects/{env.trip_id}/segments/{seg_id}/route-line",
        json={}).status_code == 422


# ── The segment update ───────────────────────────────────────────────────────

def _update(env, seg_id: str, **overrides):
    resp = env.client.put(f"/api/projects/{env.trip_id}/segments/{seg_id}",
                          json=_segment_body(**overrides))
    assert resp.status_code == 204, resp.text


def test_moving_an_endpoint_clears_the_choice_and_the_lines(env):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")
    _set(env, seg_id, route_line_lost=True)

    _update(env, seg_id, end_lat=48.69, end_lon=6.17)

    seg = _load(env, seg_id)
    assert seg.route_mode == "great_circle"
    assert seg.route_line_prefer == []
    assert seg.route_line_lost is False
    assert seg.route_lines == []
    assert seg.route_line is None


@pytest.mark.parametrize("change", [{"date": "2026-11-03"},
                                    {"train_number": "TGV 2405"}])
def test_another_date_or_train_clears_the_choice(env, change):
    seg_id = _resolved(env, route_mode="rail")
    _choose(env, seg_id, "r200")
    _set(env, seg_id, route_line_lost=True)

    _update(env, seg_id, route_mode="rail", **change)

    seg = _load(env, seg_id)
    assert seg.route_line_prefer == []
    assert seg.route_line_lost is False
    # The track is untouched, and so are the lines that describe it.
    assert seg.route_line == "r200"
    assert len(seg.route_lines) == 3


def test_an_unchanged_update_keeps_the_choice(env):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")

    _update(env, seg_id, label="Renamed", route_mode="rail")

    seg = _load(env, seg_id)
    assert seg.route_line_prefer == [200]
    assert seg.route_line == "r200"
    assert len(seg.route_lines) == 3


_SUB_MICRO_WARNING = "line choice cleared by a sub-1e-6 endpoint change"


def _warned(caplog) -> bool:
    return any(_SUB_MICRO_WARNING in r.getMessage() for r in caplog.records
               if r.name == "api.segments")


def test_a_sub_micro_degree_endpoint_change_warns_and_clears_the_choice(env, caplog):
    # Stored with 7 decimals; the dialog saves it back rounded to 6 (I-R1-1).
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")
    _set(env, seg_id, start=dict(
        lat=PARIS[0] + 4e-7, lon=PARIS[1]))

    with caplog.at_level(logging.WARNING, logger="api.segments"):
        _update(env, seg_id, route_mode="rail")

    assert _warned(caplog)
    assert f"seg={seg_id}" in caplog.text
    assert _load(env, seg_id).route_line_prefer == []


def test_a_real_move_clears_the_choice_without_the_warning(env, caplog):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")

    with caplog.at_level(logging.WARNING, logger="api.segments"):
        _update(env, seg_id, end_lat=STRASBOURG[0] + 0.01)

    assert not _warned(caplog)
    assert _load(env, seg_id).route_line_prefer == []


def test_an_identical_update_does_not_warn_and_keeps_the_choice(env, caplog):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")

    with caplog.at_level(logging.WARNING, logger="api.segments"):
        _update(env, seg_id, route_mode="rail")

    assert not _warned(caplog)
    assert _load(env, seg_id).route_line_prefer == [200]


def test_turning_off_rail_lines_clears_the_lines_and_keeps_the_choice(env):
    seg_id = _resolved(env)
    _choose(env, seg_id, "r200")
    _set(env, seg_id, route_line_lost=True)

    _update(env, seg_id, route_mode="great_circle")

    seg = _load(env, seg_id)
    assert seg.route_mode == "great_circle"
    assert seg.route_lines == []
    assert seg.route_line is None
    assert seg.route_line_lost is False
    # Turning rail back on draws the chosen line again (Decision 6b).
    assert seg.route_line_prefer == [200]

    # An old key is no longer the segment's.
    assert _put_line(env, seg_id, "r200").status_code == 400
    _update(env, seg_id, route_mode="rail")
    assert _put_line(env, seg_id, "r100").status_code == 400

    resp = env.client.post(
        f"/api/projects/{env.trip_id}/segments/{seg_id}/resolve-route", json={})
    assert resp.status_code == 202
    _run_queued(env)
    assert env.rail.calls[-1] == [200]
    assert _load(env, seg_id).route_line == "r200"


# ── Storage and .traxj ───────────────────────────────────────────────────────

def _chosen_segment() -> ConnectingSegment:
    return ConnectingSegment(
        id="seg-1", segment_type="train", route_mode="rail",
        route_status="resolved",
        route_polyline=json.dumps(_TRACKS["r100"]),
        route_lines=[LGV.to_dict(), NANCY.to_dict()],
        route_line="r100", route_line_prefer=[200], route_line_lost=True)


def test_a_traxj_round_trip_keeps_the_four_fields(tmp_path):
    path = tmp_path / "trip.traxj"
    project = Project(name="T", items=[ProjectItem(item_type="segment",
                                                   segment=_chosen_segment())])
    ProjectIO.save(project, str(path))
    seg = ProjectIO.load(str(path)).items[0].segment
    assert seg.route_lines == [LGV.to_dict(), NANCY.to_dict()]
    assert seg.route_line == "r100"
    assert seg.route_line_prefer == [200]
    assert seg.route_line_lost is True


def test_an_older_export_imports_with_the_defaults(tmp_path):
    project = Project(name="T", items=[ProjectItem(item_type="segment",
                                                   segment=_chosen_segment())])
    doc = ProjectIO.to_dict(project)
    for key in ("route_lines", "route_line", "route_line_prefer", "route_line_lost"):
        del doc["items"][0]["segment"][key]
    path = tmp_path / "old.traxj"
    path.write_text(json.dumps(doc), encoding="utf-8")

    seg = ProjectIO.load(str(path)).items[0].segment
    assert seg.route_lines == []
    assert seg.route_line is None
    assert seg.route_line_prefer == []
    assert seg.route_line_lost is False


def test_a_malformed_route_line_is_refused_on_import():
    from src.project import traxj_schema

    project = Project(name="T", items=[ProjectItem(item_type="segment",
                                                   segment=_chosen_segment())])
    doc = ProjectIO.to_dict(project)
    doc["items"][0]["segment"]["route_lines"][0]["relation_ids"] = ["200"]
    assert traxj_schema.fault(doc) is not None
    doc["items"][0]["segment"]["route_lines"][0]["relation_ids"] = [200]
    assert traxj_schema.fault(doc) is None


def test_an_old_row_reads_with_the_defaults():
    from src.project.repo_row_mappers import RowMappersMixin
    seg = RowMappersMixin._json_to_segment(json.dumps(
        {"id": "s", "segment_type": "train", "route_status": "resolved"}))
    assert (seg.route_lines, seg.route_line, seg.route_line_prefer,
            seg.route_line_lost) == ([], None, [], False)


def test_the_row_mapper_carries_the_four_fields():
    """A structural save rewrites every payload from what the mapper read: a
    field it dropped would erase the user's choice on the next reorder."""
    from src.project.repo_row_mappers import RowMappersMixin
    seg = RowMappersMixin._json_to_segment(json.dumps(_chosen_segment().to_dict()))
    assert seg.route_lines == [LGV.to_dict(), NANCY.to_dict()]
    assert seg.route_line == "r100"
    assert seg.route_line_prefer == [200]
    assert seg.route_line_lost is True
