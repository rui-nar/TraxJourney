"""Every route writer refreshes the share link; deleting a trip clears it (#735, U2; #768).

Five writers changed a trip's routes without refreshing the share link: the
Strava enrichment task, the activity re-fetch job, the encrypted-field write,
the route-resolve job and the Strava sync. Each now evicts the share lookups
of the trip it wrote and bumps its geo generation, which is what the link's
full ``/geo`` is served under (#768, Decision 2). ``enqueue`` is stubbed to
record, as a broker would take a job and run it elsewhere. For the
encrypted-field write, which runs in a request of the API process, the link's
cached lookups are gone before the response.

Deleting a trip, or an account, removes its links' cached lookups after the
commit, as a revoke does: the links answer 404. An account deletion that takes
rows out of another user's trip bumps that trip's generation.

A file-backed SQLite: the routes and jobs open sessions of their own, and the
TestClient runs sync handlers in worker threads.
"""
from __future__ import annotations

import base64
import json

import polyline as polyline_lib
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

import api.activities as activities_module
import api.segments as segments_module
import api.share as share_mod
import api.strava as strava_module
import models.db as db_module
import src.jobs.queue as queue_module
from api.activities import activity_fields_router, router as activities_router
from api.deps import get_current_user
from api.projects import router as projects_router
from api.share import router as share_router
from api.strava import router as strava_router
from models.project_db import DBActivity, DBProject, DBProjectItem
from models.user import StravaToken, UserInfo
from src.models.project import ConnectingSegment, ProjectItem, SegmentEndpoint
from src.project.project_io import ProjectIO

TOKEN = "tokWritersFull8k"
TOKEN_NO_MEM = "tokWritersNoMem2v"
OTHER_TOKEN = "tokWritersOther5n"
STRAVA_ID = 555001

_TRACK = [(46.0, 7.0), (46.1, 7.2), (46.3, 7.5)]


def _env(seed: int) -> str:
    """An envelope as ``EncryptedField.encode`` writes one (see
    test_activity_shared_rows.py)."""
    wrapped = b"\xfb\xff\xbf" * 24
    ciphertext = bytes([seed % 256]) * 41
    return (f"v1.{base64.b64encode(wrapped).decode()}"
            f".{base64.b64encode(ciphertext).decode()}")


def _segment_json(seg_id: str) -> str:
    seg = ConnectingSegment(
        id=seg_id, segment_type="train", label="Sion → Brig",
        start=SegmentEndpoint(46.23, 7.36), end=SegmentEndpoint(46.32, 7.99),
    )
    return json.dumps(ProjectIO._serialise_item(
        ProjectItem(item_type="segment", segment=seg))["segment"])


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'writers.db').as_posix()}",
                           connect_args={"check_same_thread": False})
    monkeypatch.setattr(db_module, "engine", engine)
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_TRIP_DAYS", "FREE_MAX_PROJECTS"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)

    for attr in ("_project_cache", "_project_meta_cache", "_details_cache", "_meta_cache"):
        monkeypatch.setattr(share_mod, attr, share_mod._TTLCache(ttl=60.0))
    monkeypatch.setattr(share_mod, "_invalidated", {})

    with Session(engine) as sess:
        owner = UserInfo(display_name="Owner", email="owner@e.com")
        stranger = UserInfo(display_name="Other", email="other@e.com")
        sess.add(owner); sess.add(stranger); sess.commit()
        sess.refresh(owner); sess.refresh(stranger)
        uid, other_uid = owner.id, stranger.id
        sess.add(StravaToken(user_info_id=uid, access_token="t", refresh_token="r",
                             expires_at=9e12))
        trip = DBProject(user_info_id=uid, name="Alps",
                         share_token=TOKEN, share_token_no_memories=TOKEN_NO_MEM)
        other = DBProject(user_info_id=other_uid, name="Elsewhere",
                          share_token=OTHER_TOKEN)
        sess.add(trip); sess.add(other); sess.commit()
        sess.refresh(trip); sess.refresh(other)
        pid, other_pid = trip.id, other.id
        sess.add(DBActivity(
            id=111, user_info_id=uid, name="Ride", type="Ride",
            strava_id=STRAVA_ID, strava_user_id=uid,
            distance=4000.0, moving_time=1000, elapsed_time=1200,
            start_date="2026-03-04T08:00:00Z", start_date_local="2026-03-04T09:00:00Z",
            summary_polyline=polyline_lib.encode(_TRACK),
            start_latlng_json=json.dumps(list(_TRACK[0])),
            end_latlng_json=json.dumps(list(_TRACK[-1])),
        ))
        sess.add(DBProjectItem(project_id=pid, position=0,
                               item_type="activity", activity_id=111))
        sess.add(DBProjectItem(project_id=pid, position=1, item_type="segment",
                               segment_json=_segment_json("seg-1")))
        sess.commit()

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(uid), "email": "o@e.com"}
    for router in (projects_router, activities_router, activity_fields_router,
                   share_router, strava_router):
        app.include_router(router)

    class Env:
        pass

    e = Env()
    e.client, e.engine = TestClient(app), engine
    e.uid, e.pid, e.other_uid, e.other_pid = uid, pid, other_uid, other_pid
    return e


@pytest.fixture
def events(monkeypatch):
    """Records each share-lookup eviction and each job handed to the queue.

    The queued jobs never run, as with a broker whose worker is elsewhere.
    """
    log: list = []
    real_invalidate = share_mod.invalidate_share_cache

    def recording_invalidate(token):
        log.append(("evict", token))
        real_invalidate(token)

    def recording_enqueue(queue_name, func, *args, **kwargs):
        log.append(("enqueue", func.__name__, args))
        return True

    monkeypatch.setattr(share_mod, "invalidate_share_cache", recording_invalidate)
    monkeypatch.setattr(queue_module, "enqueue", recording_enqueue)
    return log


def _trip_id(env) -> str:
    with Session(env.engine) as sess:
        return sess.get(DBProject, env.pid).public_id


def _generation(env) -> int:
    import api.geo as geo_mod

    return geo_mod.project_cache_generation(env.pid)


def _assert_refreshed_for_the_trip(env, events, generation_before: int) -> None:
    evicted = {e[1] for e in events if e[0] == "evict"}
    assert {TOKEN, TOKEN_NO_MEM} <= evicted
    assert OTHER_TOKEN not in evicted
    # The link's /geo is the trip's geo cache entry: the writer must bust it.
    assert _generation(env) > generation_before


# ── The five writers ─────────────────────────────────────────────────────────

class _FakeStrava:
    remaining_requests = 100

    def get_activity(self, _strava_id):
        start = "2026-03-04T08:00:00Z"
        return {"id": STRAVA_ID, "name": "Ride again", "type": "Ride",
                "distance": 5000.0, "moving_time": 1000, "elapsed_time": 1200,
                "total_elevation_gain": 10.0,
                "start_date": start, "start_date_local": start}

    def get_activity_streams(self, _strava_id):
        return {"latlng": {"data": [[46.0, 7.0], [46.2, 7.3], [46.4, 7.6]]},
                "altitude": {"data": [500.0, 600.0, 700.0]},
                "distance": {"data": [0.0, 1000.0, 2000.0]}}


def test_strava_enrichment_queues_the_share_refresh_for_its_trip(env, events, monkeypatch):
    monkeypatch.setattr(activities_module, "_strava_client_for_user",
                        lambda _uid: _FakeStrava())
    before = _generation(env)
    activities_module._enrich_activities_background([111], env.uid, env.pid)
    _assert_refreshed_for_the_trip(env, events, before)


def test_activity_refetch_job_queues_the_share_refresh_for_its_trip(env, events, monkeypatch):
    monkeypatch.setattr(activities_module, "_strava_client_for_user",
                        lambda _uid: _FakeStrava())
    before = _generation(env)
    activities_module._refresh_activity_job(env.uid, env.pid, 111)
    with Session(env.engine) as sess:
        assert sess.get(DBActivity, 111).refresh_status == "resolved"
    _assert_refreshed_for_the_trip(env, events, before)


def test_route_resolve_job_queues_the_share_refresh_for_its_trip(env, events, monkeypatch):
    line = [[7.36, 46.23], [7.6, 46.3], [7.99, 46.32]]
    monkeypatch.setattr(segments_module, "_compute_segment_geometry",
                        lambda seg, params: segments_module.SegmentGeometry(line, 2, False, "relation_endpoints"))
    before = _generation(env)
    segments_module._resolve_route_job(env.pid, "seg-1", {})
    _assert_refreshed_for_the_trip(env, events, before)


def test_strava_sync_queues_the_share_refresh_for_its_trip(env, events, monkeypatch):
    start = "2026-03-05T08:00:00Z"
    listed = [{"id": STRAVA_ID + 1, "name": "New ride", "type": "Ride",
               "distance": 1000.0, "moving_time": 100, "elapsed_time": 120,
               "total_elevation_gain": 0.0, "start_date": start, "start_date_local": start,
               "map": {"summary_polyline": polyline_lib.encode(_TRACK)}}]
    monkeypatch.setattr(strava_module, "_strava_client_for_token", lambda _row: object())
    monkeypatch.setattr(strava_module, "_fetch_all_strava", lambda _c, **_k: list(listed))
    monkeypatch.setattr(strava_module, "_save_cache", lambda *_a: None)

    before = _generation(env)
    resp = env.client.post(f"/api/projects/{_trip_id(env)}/strava/sync")
    assert resp.status_code == 200, resp.text
    assert resp.json()["added"] == 1
    _assert_refreshed_for_the_trip(env, events, before)


def test_encrypted_field_write_evicts_the_holder_trips_share_lookups_before_the_response(
        env, events):
    for token in (TOKEN, TOKEN_NO_MEM, OTHER_TOKEN):
        assert env.client.get(f"/api/share/{token}").status_code == 200
        assert share_mod._project_cache.get(token) is not None
    events.clear()
    before = _generation(env)

    resp = env.client.put("/api/activities/111", json={"summary_polyline": _env(1)})
    assert resp.status_code == 200, resp.text

    # Evicted in the request itself: the queued jobs never run here, so
    # nothing else could have evicted them.
    _assert_refreshed_for_the_trip(env, events, before)
    assert share_mod._project_cache.get(TOKEN) is None
    assert share_mod._project_cache.get(TOKEN_NO_MEM) is None
    assert share_mod._project_cache.get(OTHER_TOKEN) is not None
    # The link no longer carries the plaintext track.
    shared = env.client.get(f"/api/share/{TOKEN}").json()
    assert polyline_lib.encode(_TRACK) not in json.dumps(shared)


# ── Deleting a trip ──────────────────────────────────────────────────────────

def _assert_links_gone(env, *tokens) -> None:
    for token in tokens:
        assert env.client.get(f"/api/share/{token}").status_code == 404
        assert env.client.get(f"/api/share/{token}/geo").status_code == 404
        assert env.client.get(f"/api/share/{token}/tiles/0/0/0.png").status_code == 410


def test_deleting_a_trip_makes_its_links_answer_404(env):
    for token in (TOKEN, TOKEN_NO_MEM):
        assert env.client.get(f"/api/share/{token}").status_code == 200  # cached lookup
        assert env.client.get(f"/api/share/{token}/geo").status_code == 200

    resp = env.client.delete(f"/api/projects/{_trip_id(env)}")
    assert resp.status_code == 204, resp.text

    _assert_links_gone(env, TOKEN, TOKEN_NO_MEM)
    assert env.client.get(f"/api/share/{OTHER_TOKEN}").status_code == 200


# ── Deleting an account ──────────────────────────────────────────────────────

@pytest.fixture
def delete_account(env, monkeypatch):
    """Deletes an account as both routes do; no Strava, no Redis."""
    import api.geo as geo_mod
    import src.auth.account_deletion as account_deletion

    monkeypatch.setattr(account_deletion, "deauthorize_strava", lambda *a: None)
    monkeypatch.setattr(geo_mod, "get_redis", lambda: None)

    def run(user_info_id: int) -> None:
        with Session(env.engine) as sess:
            account_deletion.delete_user_and_data(sess, user_info_id)

    return run


def test_deleting_an_account_makes_its_links_answer_404(env, delete_account):
    for token in (TOKEN, TOKEN_NO_MEM):
        assert env.client.get(f"/api/share/{token}").status_code == 200  # cached lookup
        assert env.client.get(f"/api/share/{token}/geo").status_code == 200

    delete_account(env.uid)

    _assert_links_gone(env, TOKEN, TOKEN_NO_MEM)
    assert env.client.get(f"/api/share/{OTHER_TOKEN}").status_code == 200


def test_deleting_an_account_whose_rows_sat_in_another_users_trip_bumps_its_generation(
        env, delete_account):
    """The stranger's encrypted row in the owner's trip goes with the
    stranger's account (#592, review R2-5): that trip's routes change."""
    import api.geo as geo_mod

    with Session(env.engine) as sess:
        sess.add(DBActivity(id=222, user_info_id=env.other_uid, name=_env(5), type="Ride",
                            start_date="2026-03-06T08:00:00Z",
                            summary_polyline=_env(6)))
        sess.add(DBProjectItem(project_id=env.pid, position=2,
                               item_type="activity", activity_id=222))
        sess.commit()
    before = geo_mod.project_cache_generation(env.pid)

    delete_account(env.other_uid)

    with Session(env.engine) as sess:
        assert sess.get(DBActivity, 222) is None
        assert sess.get(DBProject, env.pid) is not None
    assert geo_mod.project_cache_generation(env.pid) > before
