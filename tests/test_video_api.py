"""Trip video endpoints (docs/plans/TRIP_VIDEO_PLAN.md, U6).

Runs against the real app (for the 402 mapping and the request logging) on a
file-backed SQLite database: the concurrency test sends two requests from two
threads, which an in-memory StaticPool database can't serve.
"""
from __future__ import annotations

import json
import logging
import math
import os
import random
import stat
import threading
import time
from datetime import date, timedelta

import polyline as polyline_lib
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

import api.video as video_api
import models.db as db_module
import src.video.job_runner as runner
from api.deps import get_current_user
from api.router import app
from models.project_db import (
    DBActivity,
    DBProject,
    DBProjectItem,
    DBProjectMember,
    DBVideoJob,
)
from models.user import UserInfo
from src.video import paths
from src.video.timeline import timeline_for_project

ENVELOPE = "v1.d3JhcHBlZA.Y2lwaGVy"
PLAIN_LINE = polyline_lib.encode([(48.0, 2.0), (48.01, 2.01), (48.02, 2.03)])
# What the client sends after consent: the encrypted track, and the 2-point
# line of the trackless activity whose endpoints are encrypted.
SECRET_TRACK = polyline_lib.encode([(45.123456, 6.654321), (45.2, 6.7), (45.3, 6.8)])
SECRET_ENDPOINTS = polyline_lib.encode([(46.111111, 7.222222), (46.3, 7.4)])

_BILLING_ENV = ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_VIDEOS_PER_MONTH", "FREE_MAX_VIDEO_HEIGHT")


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


def _trip_pk(sess, owner: int, name: str) -> int:
    """The row id of *owner*'s trip *name*: the repo addresses trips by id (#681)."""
    return sess.exec(select(DBProject.id).where(
        DBProject.user_info_id == owner, DBProject.name == name)).one()


def _activity(sess, id, uid, **kw):
    base = dict(id=id, user_info_id=uid, name=f"act {id}", type="Ride",
                distance=5000.0, moving_time=1200, elapsed_time=1300,
                start_date="2026-06-10T09:00:00Z", start_date_local="2026-06-10T09:00:00Z",
                start_latlng_json="[48.0, 2.0]", end_latlng_json="[48.02, 2.03]")
    base.update(kw)
    sess.add(DBActivity(**base))


def _trip(sess, uid, name, activity_ids):
    proj = DBProject(user_info_id=uid, name=name)
    sess.add(proj); sess.commit(); sess.refresh(proj)
    for pos, aid in enumerate(activity_ids):
        sess.add(DBProjectItem(project_id=proj.id, position=pos, uid=f"{name}-{aid}",
                               item_type="activity", activity_id=aid))
    sess.commit()
    return proj.id


class _Env:
    pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}",
                           connect_args={"check_same_thread": False, "timeout": 30})
    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(paths, "_DATA_DIR", tmp_path / "data")
    for var in _BILLING_ENV:
        monkeypatch.delenv(var, raising=False)

    with Session(engine) as sess:
        owner = UserInfo(display_name="Owner", email="owner@example.com")
        friend = UserInfo(display_name="Friend", email="friend@example.com")
        stranger = UserInfo(display_name="Stranger", email="stranger@example.com")
        sess.add_all([owner, friend, stranger]); sess.commit()
        for u in (owner, friend, stranger):
            sess.refresh(u)
        e = _Env()
        e.owner, e.friend, e.stranger = owner.id, friend.id, stranger.id

        _activity(sess, 101, e.owner, summary_polyline=PLAIN_LINE)
        # Encrypted track, and a trackless activity with encrypted endpoints.
        _activity(sess, 201, e.owner, summary_polyline=ENVELOPE,
                  start_latlng_json=ENVELOPE, end_latlng_json=ENVELOPE)
        _activity(sess, 202, e.owner, summary_polyline=None,
                  start_latlng_json=ENVELOPE, end_latlng_json=ENVELOPE)
        sess.commit()
        e.trip_id = _trip(sess, e.owner, "Trip", [101])
        e.secret_id = _trip(sess, e.owner, "Secret", [201, 202])
        _trip(sess, e.owner, "Empty", [])
        sess.add(DBProjectMember(project_id=e.trip_id, user_info_id=e.friend, role="viewer",
                               invited_by=e.owner))
        sess.commit()

    e.engine = engine
    e.who = {"uid": e.owner}
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(e.who["uid"])}

    # A broker is there; the job is queued, not run, unless a test says so.
    e.enqueued = []
    monkeypatch.setattr(video_api, "queue_has_workers", lambda name: True)
    monkeypatch.setattr(video_api, "ffmpeg_available", lambda: True)

    def _enqueue(queue, func, *args, **kw):
        e.enqueued.append((queue, func, args, kw))
        return True
    monkeypatch.setattr(video_api, "enqueue", _enqueue)

    e.mail = []

    class _Mail:
        async def send(self, message):
            e.mail.append(message)
    monkeypatch.setattr(runner, "get_email_service", lambda: _Mail())

    e.client = TestClient(app)
    try:
        yield e
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def _jobs(env):
    with Session(env.engine) as sess:
        return sess.exec(select(DBVideoJob).order_by(DBVideoJob.id)).all()


def _free_plan_enforced(monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "1")
    monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")


def _fake_renderer(monkeypatch):
    seen = []

    def render_video(*, job_id, user_info_id, project_id, request, out_path,
                     geometry, progress, trip_bounds=None):
        seen.append(dict(geometry=geometry, request=request, project_id=project_id,
                         trip_bounds=trip_bounds))
        progress(0.5, "frames")
        out_path.write_bytes(bytes(range(256)) * 8)
        return out_path

    monkeypatch.setattr(runner, "_renderer", lambda: render_video)
    return seen


def _run_inline(env, monkeypatch):
    def _enqueue(queue, func, *args, **kw):
        env.enqueued.append((queue, func, args, kw))
        func(*args)
        return True
    monkeypatch.setattr(video_api, "enqueue", _enqueue)


# ── happy path, status, download, token routes ───────────────────────────────

def test_happy_path_renders_and_downloads(env, monkeypatch):
    seen = _fake_renderer(monkeypatch)
    _run_inline(env, monkeypatch)

    r = env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30})
    assert r.status_code == 201, r.text
    job_id = r.json()["job_id"]

    queue, func, args, kw = env.enqueued[0]
    assert (queue, func, args) == ("video", runner.run_video_job, (job_id,))
    assert kw == {"max_retries": 0, "allow_inline": False, "job_timeout": 1800}
    # Today's keys, plus the default pacing (VIDEO_LENGTH_OPTIONS_PLAN D10).
    assert seen[0]["request"] == {"length_s": 30, "height": 720, "width": 1280,
                                  "camera": "variable", "pacing": "fit"}
    assert seen[0]["geometry"] is None

    status = env.client.get(f"/api/projects/{_trip_id('Trip')}/video/{job_id}").json()
    assert status["status"] == "done" and status["progress"] == 1.0
    assert status["error_message"] is None and status["expires_at"] is not None

    r = env.client.get(f"/api/projects/{_trip_id('Trip')}/video/{job_id}/download")
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert len(r.content) == 2048
    r = env.client.get(f"/api/projects/{_trip_id('Trip')}/video/{job_id}/download",
                       headers={"Range": "bytes=0-9"})
    assert r.status_code == 206 and r.content == bytes(range(10))
    assert len(env.mail) == 1 and "is ready" in env.mail[0].subject


def test_token_routes_serve_status_and_file_without_a_session(env, monkeypatch):
    _fake_renderer(monkeypatch)
    job_id = env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 60}).json()["job_id"]
    with Session(env.engine) as sess:
        token = sess.get(DBVideoJob, job_id).download_token

    app.dependency_overrides.pop(get_current_user, None)
    assert env.client.get(f"/api/video/{token}").json()["status"] == "pending"
    assert env.client.get(f"/api/video/{token}/download").status_code == 404  # not ready
    assert env.client.get("/api/video/not-a-token").status_code == 404
    assert env.client.get("/api/video/not-a-token/download").status_code == 404

    runner.run_video_job(job_id)
    assert env.client.get(f"/api/video/{token}").json()["status"] == "done"
    r = env.client.get(f"/api/video/{token}/download", headers={"Range": "bytes=2-3"})
    assert r.status_code == 206 and r.content == bytes([2, 3])


def test_download_routes_set_content_disposition_attachment(env, monkeypatch):
    _fake_renderer(monkeypatch)
    job_id = env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30}).json()["job_id"]
    with Session(env.engine) as sess:
        token = sess.get(DBVideoJob, job_id).download_token
    runner.run_video_job(job_id)

    r = env.client.get(f"/api/projects/{_trip_id('Trip')}/video/{job_id}/download")
    disposition = r.headers["content-disposition"]
    assert disposition.startswith("attachment") and ".mp4" in disposition
    r = env.client.get(f"/api/projects/{_trip_id('Trip')}/video/{job_id}/download",
                       headers={"Range": "bytes=0-9"})
    assert r.status_code == 206

    app.dependency_overrides.pop(get_current_user, None)
    r = env.client.get(f"/api/video/{token}/download")
    disposition = r.headers["content-disposition"]
    assert disposition.startswith("attachment") and ".mp4" in disposition
    r = env.client.get(f"/api/video/{token}/download", headers={"Range": "bytes=0-9"})
    assert r.status_code == 206


def test_ownership_404s(env):
    job_id = env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30}).json()["job_id"]

    # A stranger can't reach the trip.
    env.who["uid"] = env.stranger
    assert env.client.get(f"/api/projects/{_trip_id('Trip')}/video/{job_id}").status_code == 404
    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video",
                           json={"length_s": 30}).status_code == 404

    # A companion reaches the trip but not the owner's job.
    env.who["uid"] = env.friend
    url = f"/api/projects/{_trip_id('Trip')}/video/{job_id}"
    assert env.client.get(url).status_code == 404
    assert env.client.get(
        f"/api/projects/{_trip_id('Trip')}/video/{job_id}/download").status_code == 404

    # The owner: an unknown job, a job under another trip's name, a job not done.
    env.who["uid"] = env.owner
    assert env.client.get(f"/api/projects/{_trip_id('Trip')}/video/9999").status_code == 404
    assert env.client.get(f"/api/projects/{_trip_id('Empty')}/video/{job_id}").status_code == 404
    assert env.client.get(f"/api/projects/{_trip_id('Trip')}/video/{job_id}/download").status_code == 404


def test_a_renamed_trip_still_answers_on_its_trip_id(env):
    """The trip id survives a rename (#681); a stranger still gets 404."""
    trip_id = _trip_id("Trip")
    with Session(env.engine) as sess:
        row = sess.get(DBProject, env.trip_id)
        row.name = "Renamed"
        sess.add(row); sess.commit()

    url = f"/api/projects/{trip_id}/video/plan"
    assert env.client.post(url, json={"length_s": 30}).status_code == 200
    env.who["uid"] = env.stranger
    assert env.client.post(url, json={"length_s": 30}).status_code == 404


# ── validation ───────────────────────────────────────────────────────────────

def test_nothing_to_animate_is_422(env):
    for url in (f"/api/projects/{_trip_id('Empty')}/video", f"/api/projects/{_trip_id('Empty')}/video/plan"):
        r = env.client.post(url, json={"length_s": 30})
        assert r.status_code == 422, r.text
    assert _jobs(env) == []


@pytest.mark.parametrize("length", [0, 5, 45, 120, "sixty"])
def test_length_other_than_10_30_60_90_is_422(env, length):
    for url in (f"/api/projects/{_trip_id('Trip')}/video", f"/api/projects/{_trip_id('Trip')}/video/plan"):
        assert env.client.post(url, json={"length_s": length}).status_code == 422
    assert _jobs(env) == []


def test_camera_mode_list_matches_the_renderers():
    """The API's accepted values are exactly camera_path's modes (D1)."""
    from typing import get_args

    from src.video.camera import CAMERA_MODES
    assert get_args(video_api.CameraMode) == CAMERA_MODES


@pytest.mark.parametrize("camera", ["variable", "overview", "fixed", "fixed_strict"])
def test_camera_is_stored_and_handed_to_the_renderer(env, monkeypatch, camera):
    seen = _fake_renderer(monkeypatch)
    _run_inline(env, monkeypatch)
    r = env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json={"length_s": 30, "camera": camera})
    assert r.status_code == 200, r.text
    r = env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30, "camera": camera})
    assert r.status_code == 201, r.text
    [job] = _jobs(env)
    assert json.loads(job.request_json)["camera"] == camera
    assert seen[0]["request"]["camera"] == camera


@pytest.mark.parametrize("camera", ["", "Overview", "zoom", 1, None])
def test_an_unknown_camera_is_422(env, camera):
    for url in (f"/api/projects/{_trip_id('Trip')}/video", f"/api/projects/{_trip_id('Trip')}/video/plan"):
        r = env.client.post(url, json={"length_s": 30, "camera": camera})
        assert r.status_code == 422, r.text
    assert _jobs(env) == []


def test_plan_reports_clips_quota_and_resolutions(env):
    r = env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json={"length_s": 60})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True
    assert body["legs"] == 1 and len(body["clips"]) == 1
    assert body["clip_counts"] == {"10": 1, "30": 1, "60": 1, "90": 1}
    # One dated day: every real-time length is the 10 s minimum or more.
    assert body["days"] == 1
    assert body["real_time_lengths"]["0.5"] == 10.0
    assert body["skipped"] == [] and body["consent_required"] == []
    assert body["quota"] == {"limit": None, "used": 0, "remaining": None}
    assert body["resolutions"] == [720, 1080]  # billing off ⇒ 1080p
    assert _jobs(env) == []


def test_plan_reports_unavailable_without_ffmpeg(env, monkeypatch):
    monkeypatch.setattr(video_api, "ffmpeg_available", lambda: False)
    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json={}).json()["available"] is False


# ── consent (D2) ─────────────────────────────────────────────────────────────

def test_an_encrypted_only_trip_gets_409_consent_not_422(env):
    for url in URLS[1:]:
        r = env.client.post(url.format(_trip_id("Secret")), json={"length_s": 30})
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "consent_required"
        # The trackless activity with encrypted endpoints is listed too (R3-2).
        assert detail["consent_required"] == [201, 202]
    assert _jobs(env) == []
    # The plan never asks (VIDEO_PLAN_ONCE_PLAN D3): pending, not 409 nor 422.
    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video/plan", json={"length_s": 30})
    assert r.status_code == 200, r.text
    assert r.json()["legs"] == 0 and r.json()["days"] == 1


def test_consent_geometry_is_accepted_and_drawn(env, monkeypatch):
    geometry = {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS}
    plan = env.client.post(f"/api/projects/{_trip_id('Secret')}/video/plan",
                           json={"length_s": 30, "decrypted_geometry": geometry})
    assert plan.status_code == 200, plan.text
    assert plan.json()["legs"] == 2 and plan.json()["skipped"] == []

    seen = _fake_renderer(monkeypatch)
    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video",
                        json={"length_s": 30, "decrypted_geometry": geometry})
    assert r.status_code == 201, r.text
    job_id = r.json()["job_id"]

    job = _jobs(env)[0]
    assert SECRET_TRACK not in job.request_json and SECRET_ENDPOINTS not in job.request_json
    assert paths.read_job_geometry(env.owner, job_id) == {201: SECRET_TRACK,
                                                          202: SECRET_ENDPOINTS}
    runner.run_video_job(job_id)
    assert seen[0]["geometry"] == {201: SECRET_TRACK, 202: SECRET_ENDPOINTS}
    assert not paths.geometry_path(env.owner, job_id).exists()

    # The 2-point line of the trackless activity becomes a leg of its own.
    from src.project.project_repo import ProjectRepo
    with Session(env.engine) as sess:
        project = ProjectRepo().get_project(sess, _trip_pk(sess, env.owner, "Secret"))
    legs = timeline_for_project(project, 30.0, geometry=seen[0]["geometry"]).legs
    trackless = next(leg for leg in legs if leg.ref == 202)
    assert tuple(trackless.points()) == ((7.22222, 46.11111), (7.4, 46.3))


def test_partial_consent_is_still_409(env):
    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video",
                        json={"length_s": 30, "decrypted_geometry": {"201": SECRET_TRACK}})
    assert r.status_code == 409
    assert r.json()["detail"]["consent_required"] == [202]


@pytest.mark.parametrize("trip, geometry", [
    ("Trip", {"101": SECRET_TRACK}),                                     # plaintext
    ("Secret", {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS,
                "101": SECRET_TRACK}),                                   # other trip's
    ("Secret", {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS,
                "999": SECRET_TRACK}),                                   # unknown
    ("Secret", {"201": SECRET_TRACK, "202": "not a polyline"}),         # invalid
])
def test_geometry_is_refused_for_plaintext_foreign_or_invalid_lines(env, trip, geometry):
    for url in (f"/api/projects/{_trip_id(trip)}/video", f"/api/projects/{_trip_id(trip)}/video/plan"):
        r = env.client.post(url, json={"length_s": 30, "decrypted_geometry": geometry})
        assert r.status_code == 422, r.text
        assert SECRET_TRACK not in r.text
    assert _jobs(env) == []
    assert not (paths._DATA_DIR / "users").exists()


def _spy_decode(monkeypatch):
    calls = []
    real = polyline_lib.decode

    def decode(encoded, *a, **kw):
        calls.append(len(encoded))
        return real(encoded, *a, **kw)
    monkeypatch.setattr(polyline_lib, "decode", decode)
    return calls


def _one_hz_line(points):
    """A 1 Hz recording at 35 m/s (a car) with GPS jitter."""
    rng = random.Random(1)
    lat, lon, coords = 45.0, 6.0, []
    for i in range(points):
        heading = i / 3000.0
        lat += 35 * math.cos(heading) / 111_000 + rng.gauss(0, 1e-5)
        lon += 35 * math.sin(heading) / (111_000 * math.cos(math.radians(lat))) \
            + rng.gauss(0, 1e-5)
        coords.append((lat, lon))
    return polyline_lib.encode(coords)


def test_a_line_one_character_too_long_is_422_before_any_decoding(env, monkeypatch):
    calls = _spy_decode(monkeypatch)
    line = "?" * (video_api.MAX_LINE_CHARS + 1)
    for url in (f"/api/projects/{_trip_id('Secret')}/video", f"/api/projects/{_trip_id('Secret')}/video/plan"):
        r = env.client.post(url, json={"length_s": 30, "decrypted_geometry": {
            "201": line, "202": SECRET_ENDPOINTS}})
        assert r.status_code == 422, r.text[:200]
        detail = r.json()["detail"]
        assert "[201]" in detail and str(video_api.MAX_LINE_CHARS) in detail
        assert line not in r.text and SECRET_ENDPOINTS not in r.text
    assert calls == []
    assert _jobs(env) == []
    assert not (paths._DATA_DIR / "users").exists()


def test_a_line_with_too_many_points_is_422(env):
    line = "??" * (video_api.MAX_LINE_POINTS + 1)       # 0,0 repeated
    assert len(line) <= video_api.MAX_LINE_CHARS
    for url in (f"/api/projects/{_trip_id('Secret')}/video", f"/api/projects/{_trip_id('Secret')}/video/plan"):
        r = env.client.post(url, json={"length_s": 30, "decrypted_geometry": {
            "201": line, "202": SECRET_ENDPOINTS}})
        assert r.status_code == 422, r.text[:200]
        detail = r.json()["detail"]
        assert "[201]" in detail and str(video_api.MAX_LINE_POINTS) in detail
        assert line not in r.text
    assert _jobs(env) == []


def test_a_48_hour_1_hz_activity_passes(env):
    line = _one_hz_line(170_000)
    geometry = {"201": line, "202": SECRET_ENDPOINTS}
    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video/plan",
                        json={"length_s": 30, "decrypted_geometry": geometry})
    assert r.status_code == 200, r.text[:200]
    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video",
                        json={"length_s": 30, "decrypted_geometry": geometry})
    assert r.status_code == 201, r.text[:200]
    assert paths.read_job_geometry(env.owner, r.json()["job_id"])[201] == line


def test_lines_over_the_total_are_422_with_nothing_written(env, monkeypatch):
    ids = list(range(301, 306))
    with Session(env.engine) as sess:
        for aid in ids:
            _activity(sess, aid, env.owner, summary_polyline=ENVELOPE,
                      start_latlng_json=ENVELOPE, end_latlng_json=ENVELOPE)
        sess.commit()
        _trip(sess, env.owner, "Long", ids)
    each = video_api.MAX_TOTAL_CHARS // len(ids) + 1
    assert each <= video_api.MAX_LINE_CHARS
    line = "?" * each
    calls = _spy_decode(monkeypatch)
    for url in (f"/api/projects/{_trip_id('Long')}/video", f"/api/projects/{_trip_id('Long')}/video/plan"):
        r = env.client.post(url, json={"length_s": 30, "decrypted_geometry": {
            str(aid): line for aid in ids}})
        assert r.status_code == 422, r.text[:200]
        detail = r.json()["detail"]
        assert "in total" in detail and str(video_api.MAX_TOTAL_CHARS) in detail
        assert line not in r.text
    assert calls == []
    assert _jobs(env) == []
    assert not (paths._DATA_DIR / "users").exists()


def test_logs_never_contain_the_consent_geometry(env, monkeypatch, caplog):
    _fake_renderer(monkeypatch)
    _run_inline(env, monkeypatch)
    good = {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS}
    with caplog.at_level(logging.DEBUG):
        env.client.post(f"/api/projects/{_trip_id('Secret')}/video/plan",
                        json={"length_s": 30, "decrypted_geometry": good})
        env.client.post(f"/api/projects/{_trip_id('Secret')}/video",
                        json={"length_s": 30, "decrypted_geometry": good})
        env.client.post(f"/api/projects/{_trip_id('Trip')}/video",
                        json={"length_s": 30, "decrypted_geometry": {"101": SECRET_TRACK}})
    assert len(caplog.records) > 0
    for secret in (SECRET_TRACK, SECRET_ENDPOINTS):
        assert secret not in caplog.text
        for record in caplog.records:
            assert secret not in record.getMessage()


# ── quota and resolution (D3, D10, D12) ──────────────────────────────────────

def test_a_second_free_video_is_402(env, monkeypatch):
    _free_plan_enforced(monkeypatch)
    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30}).status_code == 201
    r = env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30})
    assert r.status_code == 402
    assert r.json()["resource"] == "videos"
    assert len(_jobs(env)) == 1

    plan = env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json={}).json()
    assert plan["quota"] == {"limit": 1, "used": 1, "remaining": 0}


def test_1080p_on_free_is_402(env, monkeypatch):
    _free_plan_enforced(monkeypatch)
    for url in (f"/api/projects/{_trip_id('Trip')}/video", f"/api/projects/{_trip_id('Trip')}/video/plan"):
        r = env.client.post(url, json={"length_s": 30, "height": 1080})
        assert r.status_code == 402, r.text
        assert r.json()["resource"] == "video_height"
    assert _jobs(env) == []
    plan = env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json={"height": 720}).json()
    assert plan["resolutions"] == [720]


# ── format (docs/plans/MOBILE_VIDEO_FORMAT_PLAN.md D1, D2) ───────────────────

def test_format_list_matches_the_request_type():
    from typing import get_args
    assert get_args(video_api.VideoFormat) == video_api.FORMATS == ("wide", "mobile")


@pytest.mark.parametrize("height, wide, mobile", [
    (720, (1280, 720), (720, 1280)), (1080, (1920, 1080), (1080, 1920))])
def test_the_tier_is_the_short_side_of_the_frame(height, wide, mobile):
    assert video_api.frame_size(height, "wide") == wide
    assert video_api.frame_size(height, "mobile") == mobile


def test_an_explicit_wide_format_stores_todays_request(env, monkeypatch):
    seen = _fake_renderer(monkeypatch)
    _run_inline(env, monkeypatch)
    r = env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30, "format": "wide"})
    assert r.status_code == 201, r.text
    assert json.loads(_jobs(env)[0].request_json) == seen[0]["request"] == {
        "length_s": 30, "height": 720, "width": 1280, "camera": "variable", "pacing": "fit"}


@pytest.mark.parametrize("height, width, frame_height", [(720, 720, 1280), (1080, 1080, 1920)])
def test_a_mobile_video_stores_a_portrait_frame_and_its_format(
        env, monkeypatch, height, width, frame_height):
    seen = _fake_renderer(monkeypatch)
    _run_inline(env, monkeypatch)
    body = {"length_s": 30, "height": height, "format": "mobile"}
    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json=body).status_code == 200
    r = env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json=body)
    assert r.status_code == 201, r.text
    expected = {"length_s": 30, "pacing": "fit", "camera": "variable",
                "width": width, "height": frame_height, "format": "mobile"}
    assert json.loads(_jobs(env)[0].request_json) == seen[0]["request"] == expected


def test_mobile_1080p_on_free_is_402_and_mobile_720p_is_not(env, monkeypatch):
    """The paywall speaks about the tier: a 720×1280 video is a 720p one."""
    _free_plan_enforced(monkeypatch)
    for url in (f"/api/projects/{_trip_id('Trip')}/video", f"/api/projects/{_trip_id('Trip')}/video/plan"):
        r = env.client.post(url, json={"length_s": 30, "height": 1080, "format": "mobile"})
        assert r.status_code == 402, r.text
        assert r.json()["resource"] == "video_height"
    assert _jobs(env) == []
    body = {"length_s": 30, "height": 720, "format": "mobile"}
    plan = env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json=body)
    assert plan.status_code == 200 and plan.json()["resolutions"] == [720]
    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json=body).status_code == 201
    assert json.loads(_jobs(env)[0].request_json)["width"] == 720


@pytest.mark.parametrize("fmt", ["", "Mobile", "portrait", "square", 1, None])
def test_an_unknown_format_is_422(env, fmt):
    for url in (f"/api/projects/{_trip_id('Trip')}/video", f"/api/projects/{_trip_id('Trip')}/video/plan"):
        r = env.client.post(url, json={"length_s": 30, "format": fmt})
        assert r.status_code == 422, r.text
    assert _jobs(env) == []


def test_the_plan_lists_both_formats(env, monkeypatch):
    plan = env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json={"length_s": 30}).json()
    assert plan["formats"] == ["wide", "mobile"]
    # The early answer of an unavailable server lists them too.
    monkeypatch.setattr(video_api, "queue_has_workers", lambda name: False)
    plan = env.client.post(f"/api/projects/{_trip_id('Secret')}/video/plan", json={"length_s": 30}).json()
    assert plan["legs"] == 0 and plan["formats"] == ["wide", "mobile"]


def test_a_companions_render_is_charged_to_the_companion(env, monkeypatch):
    _free_plan_enforced(monkeypatch)
    env.who["uid"] = env.friend
    url = f"/api/projects/{_trip_id('Trip')}/video"
    assert env.client.post(url, json={"length_s": 30}).status_code == 201
    job = _jobs(env)[0]
    assert job.user_info_id == env.friend and job.project_id == env.trip_id
    assert env.client.post(url, json={"length_s": 30}).status_code == 402

    # The owner's own allowance is untouched.
    env.who["uid"] = env.owner
    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30}).status_code == 201


def test_a_failed_job_does_not_count(env, monkeypatch):
    _free_plan_enforced(monkeypatch)
    job_id = env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30}).json()["job_id"]
    runner.mark_video_job_interrupted(job_id, runner.REASON_NEVER_STARTED)
    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30}).status_code == 201


def test_two_concurrent_free_posts_make_exactly_one_job(env, monkeypatch):
    """The account lock serialises them: without it both read 0 videos this
    month in the window below, and both insert."""
    _free_plan_enforced(monkeypatch)
    barrier = threading.Barrier(2)
    real_lock, real_quota = video_api.lock_account, video_api.ensure_video_quota

    def lock(sess, uid):
        barrier.wait(timeout=10)
        real_lock(sess, uid)

    def slow_quota(sess, uid, now=None):
        real_quota(sess, uid, now)
        time.sleep(0.3)  # the window a racing request would slip into

    monkeypatch.setattr(video_api, "lock_account", lock)
    monkeypatch.setattr(video_api, "ensure_video_quota", slow_quota)

    codes = []

    def post():
        codes.append(env.client.post(f"/api/projects/{_trip_id('Trip')}/video",
                                     json={"length_s": 30}).status_code)

    threads = [threading.Thread(target=post) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert sorted(codes) == [201, 402]
    assert len(_jobs(env)) == 1


# ── no broker, enqueue failure (D7) ──────────────────────────────────────────

def test_no_broker_is_503_with_no_row_and_no_file(env, monkeypatch):
    monkeypatch.setattr(video_api, "queue_has_workers", lambda name: False)
    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video", json={
        "length_s": 30, "decrypted_geometry": {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS}})
    assert r.status_code == 503
    assert _jobs(env) == [] and env.enqueued == []
    assert not (paths._DATA_DIR / "users").exists()


def test_enqueue_failure_fails_the_row_and_deletes_the_geometry(env, monkeypatch):
    _free_plan_enforced(monkeypatch)
    monkeypatch.setattr(video_api, "enqueue", lambda *a, **k: False)
    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video", json={
        "length_s": 30, "decrypted_geometry": {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS}})
    assert r.status_code == 503

    [job] = _jobs(env)
    assert job.status == "failed" and job.error_message == runner.REASON_UNAVAILABLE
    assert not paths.geometry_path(env.owner, job.id).exists()
    assert env.mail == []

    # It didn't cost the free video.
    monkeypatch.setattr(video_api, "enqueue", lambda *a, **k: True)
    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30}).status_code == 201


def test_geometry_file_is_written_0600_after_the_row(env):
    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video", json={
        "length_s": 30, "decrypted_geometry": {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS}})
    job_id = r.json()["job_id"]
    path = paths.geometry_path(env.owner, job_id)
    assert json.loads(path.read_text()) == {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS}
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


# ── refuse early: no worker, no video left (F-b) ─────────────────────────────

@pytest.fixture
def fake_broker(env, monkeypatch):
    """A reachable fake Redis behind the real worker check."""
    import fakeredis

    import src.jobs.queue as queue_mod

    server = fakeredis.FakeServer()
    monkeypatch.setattr(video_api, "queue_has_workers", queue_mod.queue_has_workers)
    monkeypatch.setattr(queue_mod, "get_redis",
                        lambda: fakeredis.FakeStrictRedis(server=server))
    return server


def test_a_broker_with_no_video_worker_is_unavailable(env, fake_broker):
    plan = env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json={"length_s": 30})
    assert plan.status_code == 200, plan.text
    assert plan.json()["available"] is False

    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video", json={
        "length_s": 30, "decrypted_geometry": {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS}})
    assert r.status_code == 503
    assert _jobs(env) == [] and env.enqueued == []
    assert not (paths._DATA_DIR / "users").exists()


def test_a_listening_video_worker_makes_it_available(env, fake_broker):
    import fakeredis
    from rq import Queue, Worker

    connection = fakeredis.FakeStrictRedis(server=fake_broker)
    Worker([Queue("video", connection=connection)], connection=connection).register_birth()

    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan",
                           json={"length_s": 30}).json()["available"] is True
    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30}).status_code == 201


def test_a_worker_on_another_queue_does_not_count(env, fake_broker):
    import fakeredis
    from rq import Queue, Worker

    connection = fakeredis.FakeStrictRedis(server=fake_broker)
    Worker([Queue("poster", connection=connection)], connection=connection).register_birth()

    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan",
                           json={"length_s": 30}).json()["available"] is False


def test_a_redis_error_in_the_worker_check_is_unavailable_not_500(env, monkeypatch):
    import src.jobs.queue as queue_mod

    class _Exploding:
        def __getattr__(self, _name):
            raise RuntimeError("broker went away")

    monkeypatch.setattr(video_api, "queue_has_workers", queue_mod.queue_has_workers)
    monkeypatch.setattr(queue_mod, "get_redis", lambda: _Exploding())

    plan = env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json={"length_s": 30})
    assert plan.status_code == 200 and plan.json()["available"] is False
    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30}).status_code == 503
    assert _jobs(env) == []


def test_unavailable_does_not_ask_for_consent(env, monkeypatch):
    monkeypatch.setattr(video_api, "queue_has_workers", lambda name: False)
    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video/plan", json={"length_s": 30})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is False and body["consent_required"] == []


def _spend_the_free_video(env, monkeypatch):
    _free_plan_enforced(monkeypatch)
    assert env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 30}).status_code == 201


def test_no_video_left_on_an_encrypted_trip_is_said_without_asking_consent(env, monkeypatch):
    _spend_the_free_video(env, monkeypatch)

    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video/plan", json={"length_s": 30})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["quota"] == {"limit": 1, "used": 1, "remaining": 0}
    assert body["consent_required"] == [] and body["available"] is True
    assert body["legs"] == 0 and body["clips"] == []


def test_no_video_left_is_402_before_any_consent_or_geometry(env, monkeypatch):
    _spend_the_free_video(env, monkeypatch)
    calls = _spy_decode(monkeypatch)

    # Without geometry: 402, not 409.
    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video", json={"length_s": 30})
    assert r.status_code == 402 and r.json()["resource"] == "videos"
    # With geometry: 402, the lines never decoded, nothing written.
    r = env.client.post(f"/api/projects/{_trip_id('Secret')}/video", json={
        "length_s": 30, "decrypted_geometry": {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS}})
    assert r.status_code == 402
    assert calls == []
    assert len(_jobs(env)) == 1
    assert not (paths._DATA_DIR / "users").exists()


def test_the_409_body_carries_quota_and_availability(env, monkeypatch):
    _free_plan_enforced(monkeypatch)
    # The plan no longer answers 409 (VIDEO_PLAN_ONCE_PLAN D3); the preview does.
    for url in URLS[1:]:
        r = env.client.post(url.format(_trip_id("Secret")), json={"length_s": 30})
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["quota"] == {"limit": 1, "used": 0, "remaining": 1}
        assert detail["available"] is True


# ── lengths, pacing and selection (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md) ──

def _days_trip(env, name, spec):
    """A trip of one activity per ``(id, day, encrypted)`` of *spec*, in that
    order; an encrypted one has an encrypted track and endpoints."""
    with Session(env.engine) as sess:
        for aid, day, encrypted in spec:
            kw = dict(start_date=f"{day}T09:00:00Z", start_date_local=f"{day}T09:00:00Z")
            if encrypted:
                kw.update(summary_polyline=ENVELOPE, start_latlng_json=ENVELOPE,
                          end_latlng_json=ENVELOPE)
            else:
                kw.update(summary_polyline=PLAIN_LINE)
            _activity(sess, aid, env.owner, **kw)
        sess.commit()
        return _trip(sess, env.owner, name, [aid for aid, _, _ in spec])


def _undated_trip(env, name):
    """A trip of one great-circle segment with no date: nothing on it is dated."""
    with Session(env.engine) as sess:
        proj = DBProject(user_info_id=env.owner, name=name)
        sess.add(proj); sess.commit(); sess.refresh(proj)
        sess.add(DBProjectItem(project_id=proj.id, position=0, uid=f"{name}-s1",
                               item_type="segment", segment_id="s1",
                               segment_json=json.dumps({
                                   "id": "s1", "segment_type": "train",
                                   "start": {"lat": 48.85, "lon": 2.35},
                                   "end": {"lat": 45.76, "lon": 4.84}})))
        sess.commit()


def _load_trip(env, name):
    from src.project.project_repo import ProjectRepo
    with Session(env.engine) as sess:
        return ProjectRepo().get_project(sess, _trip_pk(sess, env.owner, name), include_elevation=False)


URLS = ("/api/projects/{}/video/plan", "/api/projects/{}/video", "/api/projects/{}/video/preview")


def _iso_days(n):
    """*n* consecutive days from 1 January 2026, as ISO strings."""
    return [(date(2026, 1, 1) + timedelta(k)).isoformat() for k in range(n)]


def test_a_10_s_video_is_planned_and_stored(env):
    plan = env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json={"length_s": 10}).json()
    assert plan["length_s"] == 10 and plan["clip_counts"]["10"] == 1
    r = env.client.post(f"/api/projects/{_trip_id('Trip')}/video", json={"length_s": 10})
    assert r.status_code == 201, r.text
    assert json.loads(_jobs(env)[0].request_json) == {
        "length_s": 10, "pacing": "fit", "height": 720, "width": 1280, "camera": "variable"}


def test_a_real_time_video_stores_its_computed_length_and_the_worker_renders_it(
        env, monkeypatch):
    """The stored length is the one the plan gave for that step, and the
    worker's timeline — rebuilt from the row — is the API's, sample for
    sample, with the length's tile budget (D6, D10, D13)."""
    from src.video import options as video_options
    from src.video import renderer
    from src.video.camera import max_tiles_for

    _days_trip(env, "Week", [(401, "2026-06-10", False), (402, "2026-06-12", False)])
    length = video_options.real_time_length(3, 5.0)    # 10, 11 (rest), 12 June

    plan = env.client.post(f"/api/projects/{_trip_id('Week')}/video/plan", json={
        "pacing": "per_day", "seconds_per_day": 5.0}).json()
    assert plan["days"] == 3 and plan["real_time_lengths"]["5.0"] == length

    api_timelines = []
    real_builder = video_api.timeline_for_options

    def spy(*args, **kw):
        api_timelines.append(real_builder(*args, **kw))
        return api_timelines[-1]
    monkeypatch.setattr(video_api, "timeline_for_options", spy)

    rendered = []

    def fake_render_timeline(timeline, size, out_path, **kw):
        rendered.append((timeline, kw["max_tiles"]))
        out_path.write_bytes(b"mp4")
        return out_path
    monkeypatch.setattr(renderer, "render_timeline", fake_render_timeline)
    _run_inline(env, monkeypatch)

    r = env.client.post(f"/api/projects/{_trip_id('Week')}/video", json={
        "pacing": "per_day", "seconds_per_day": 5.0, "length_s": 90})
    assert r.status_code == 201, r.text
    [job] = _jobs(env)
    assert job.status == "done", job.error_message
    assert json.loads(job.request_json) == {
        "length_s": length, "pacing": "per_day", "seconds_per_day": 5.0,
        "height": 720, "width": 1280, "camera": "variable"}

    [api_tl] = api_timelines
    [(worker_tl, max_tiles)] = rendered
    assert worker_tl.total_s == api_tl.total_s == length
    assert max_tiles == max_tiles_for(length)
    frames = int(round(length * worker_tl.fps))
    assert [worker_tl.sample(n / 30) for n in range(frames)] == \
        [api_tl.sample(n / 30) for n in range(frames)]


def test_a_selection_is_stored_sorted_and_unique(env):
    _days_trip(env, "Week", [(401, "2026-06-10", False), (402, "2026-06-12", False)])
    r = env.client.post(f"/api/projects/{_trip_id('Week')}/video", json={
        "length_s": 30, "days": ["2026-06-12", "2026-06-10", "2026-06-12"]})
    assert r.status_code == 201, r.text
    assert json.loads(_jobs(env)[0].request_json) == {
        "length_s": 30, "pacing": "fit", "days": ["2026-06-10", "2026-06-12"],
        "height": 720, "width": 1280, "camera": "variable"}


def test_real_time_needs_no_length_and_fit_does(env):
    _days_trip(env, "Week", [(401, "2026-06-10", False)])
    for url in URLS[1:]:
        r = env.client.post(url.format(_trip_id("Week")), json={"pacing": "per_day",
                                                      "seconds_per_day": 1.0})
        assert r.status_code == 201, r.text
        assert json.loads(_jobs(env)[-1].request_json)["length_s"] == 10    # the minimum
    for url in URLS[1:]:
        r = env.client.post(url.format(_trip_id("Week")), json={})
        assert r.status_code == 422 and "length_s" in r.text
    assert len(_jobs(env)) == 2


def test_over_180_s_is_422_on_create_and_preview_with_nothing_written_and_no_quota_used(
        env, monkeypatch):
    _free_plan_enforced(monkeypatch)
    _days_trip(env, "Long", [(401, "2026-06-01", False), (402, "2026-06-19", False)])
    body = {"pacing": "per_day", "seconds_per_day": 10.0}     # 19 days: 195.5 s
    for url in URLS[1:]:
        r = env.client.post(url.format(_trip_id("Long")), json=body)
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["code"] == "video_too_long"
        assert r.json()["detail"]["max_length_s"] == 180
    assert _jobs(env) == [] and env.enqueued == []
    assert not (paths._DATA_DIR / "users").exists()

    # The plan answers 200: too long for 10 s a day, fine for 9 (R1-5).
    r = env.client.post(f"/api/projects/{_trip_id('Long')}/video/plan", json=body)
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["days"] == 19
    assert plan["real_time_lengths"]["10.0"] is None
    assert plan["real_time_lengths"]["9.0"] == 176.5        # 171 + 2.5 + 3
    assert plan["quota"] == {"limit": 1, "used": 0, "remaining": 1}

    # The month's free video is still there.
    r = env.client.post(f"/api/projects/{_trip_id('Long')}/video", json={**body, "seconds_per_day": 9.0})
    assert r.status_code == 201, r.text
    assert json.loads(_jobs(env)[0].request_json)["length_s"] == 176.5


def test_real_time_on_an_undated_trip_is_422_no_dates_and_fit_still_works(env):
    _undated_trip(env, "Undated")
    body = {"pacing": "per_day", "seconds_per_day": 1.0}
    for url in URLS[1:]:
        r = env.client.post(url.format(_trip_id("Undated")), json=body)
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["code"] == "no_dates"
    assert _jobs(env) == []

    # The plan answers 200, with no day and no real-time length (R1-6).
    r = env.client.post(f"/api/projects/{_trip_id('Undated')}/video/plan", json=body)
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["days"] == 0 and plan["legs"] == 1
    assert set(plan["real_time_lengths"].values()) == {None}
    assert len(plan["real_time_lengths"]) == 20

    assert env.client.post(f"/api/projects/{_trip_id('Undated')}/video",
                           json={"length_s": 30}).status_code == 201


@pytest.mark.parametrize("body", [
    {"pacing": "per_day"},                                   # no seconds_per_day
    {"pacing": "per_day", "seconds_per_day": 1.25},          # off-step
    {"pacing": "per_day", "seconds_per_day": 0},
    {"pacing": "per_day", "seconds_per_day": 10.5},
    {"pacing": "per_day", "seconds_per_day": -1.0},
    {"pacing": "per_day", "seconds_per_day": True},
    {"pacing": "per_day", "seconds_per_day": "1.5"},
    {"length_s": 30, "seconds_per_day": 1.0},                # with fit
    {"length_s": 30, "pacing": "fit", "seconds_per_day": 1.0},
    {"length_s": 30, "pacing": "daily"},
])
def test_bad_pacing_options_are_422_with_nothing_written(env, body):
    geometry = {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS}
    for url in URLS:
        r = env.client.post(url.format(_trip_id("Secret")), json={**body, "decrypted_geometry": geometry})
        assert r.status_code == 422, (url, r.text)
        # The error names the option, never echoes the body's geometry.
        assert SECRET_TRACK not in r.text and SECRET_ENDPOINTS not in r.text
    assert _jobs(env) == [] and env.enqueued == []
    assert not (paths._DATA_DIR / "users").exists()


@pytest.mark.parametrize("days", [
    _iso_days(1001),                                         # over 1000
    [],
    ["2026-13-01"],
    ["20260610"],
    ["2026-6-10"],
    [1781049600],                                            # a timestamp
    ["2026-06-10T00:00:00"],                                 # a datetime
    "2026-06-10",                                            # not a list
    [None],
])
def test_bad_days_are_422_with_nothing_written(env, days):
    geometry = {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS}
    for url in URLS:
        r = env.client.post(url.format(_trip_id("Secret")), json={"length_s": 30, "days": days,
                                                         "decrypted_geometry": geometry})
        assert r.status_code == 422, (url, r.text[:300])
        assert SECRET_TRACK not in r.text and SECRET_ENDPOINTS not in r.text
    assert _jobs(env) == [] and env.enqueued == []


def test_1000_days_are_allowed_and_empty_days_are_rest_days(env):
    days = _iso_days(1000)
    _days_trip(env, "Year", [(401, days[0], False), (402, days[-1], False)])
    r = env.client.post(f"/api/projects/{_trip_id('Year')}/video/plan", json={"length_s": 30, "days": days})
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["legs"] == 2 and plan["days"] == 1000
    assert set(plan["real_time_lengths"].values()) == {None}     # ≥ 500 s


def test_a_selection_with_no_leg_is_422_nothing_to_animate(env):
    _days_trip(env, "Gap", [(401, "2026-06-10", False), (402, "2026-06-14", False)])
    for url in URLS:
        for body in ({"length_s": 30, "days": ["2026-06-12"]},
                     {"pacing": "per_day", "seconds_per_day": 1.0, "days": ["2026-06-12"]}):
            r = env.client.post(url.format(_trip_id("Gap")), json=body)
            assert r.status_code == 422, r.text
            assert "Nothing in the selected days can be animated" in r.text
    assert _jobs(env) == []


def test_days_outside_the_trip_are_422_naming_them_with_nothing_written(env, monkeypatch):
    _free_plan_enforced(monkeypatch)
    _days_trip(env, "Week", [(401, "2026-06-10", False), (402, "2026-06-14", False)])
    days = ["2026-06-08", "2026-06-10", "2026-06-12", "2026-06-15"]
    for url in URLS:
        for body in ({"length_s": 30, "days": days},
                     {"pacing": "per_day", "seconds_per_day": 1.0, "days": days}):
            r = env.client.post(url.format(_trip_id("Week")), json=body)
            assert r.status_code == 422, (url, r.text)
            detail = r.json()["detail"]
            assert detail["code"] == "days_outside_trip"
            assert detail["days"] == ["2026-06-08", "2026-06-15"]
    assert _jobs(env) == [] and env.enqueued == []
    r = env.client.post(f"/api/projects/{_trip_id('Week')}/video/plan", json={})
    assert r.json()["quota"] == {"limit": 1, "used": 0, "remaining": 1}


def test_a_selection_plans_only_its_days(env):
    _days_trip(env, "Week", [(401, "2026-06-10", False), (402, "2026-06-11", False),
                             (403, "2026-06-14", False)])
    full = env.client.post(f"/api/projects/{_trip_id('Week')}/video/plan", json={}).json()
    assert full["legs"] == 3 and full["days"] == 5               # 10 … 14 June
    # Non-consecutive days: both count, the gap between them doesn't.
    some = env.client.post(f"/api/projects/{_trip_id('Week')}/video/plan",
                           json={"days": ["2026-06-10", "2026-06-14"]}).json()
    assert some["legs"] == 2 and some["days"] == 2
    assert [c["date"] for c in some["clips"]] == ["2026-06-10", "2026-06-14"]


# ── consent for a selection (D9, review R1-1) ───────────────────────────────

def _secret_week(env):
    """501 and 502 encrypted on 10 and 11 June, 503 in plaintext on 12 June."""
    _days_trip(env, "SecretWeek", [(501, "2026-06-10", True), (502, "2026-06-11", True),
                                   (503, "2026-06-12", False)])


def test_a_selection_asks_consent_only_for_its_encrypted_activities(env):
    _secret_week(env)
    # The plan asks nothing (VIDEO_PLAN_ONCE_PLAN D3): see the plan tests below.
    for url in URLS[1:]:
        r = env.client.post(url.format(_trip_id("SecretWeek")), json={"length_s": 30})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["consent_required"] == [501, 502]
        r = env.client.post(url.format(_trip_id("SecretWeek")),
                            json={"length_s": 30, "days": ["2026-06-10"]})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["consent_required"] == [501]
        r = env.client.post(url.format(_trip_id("SecretWeek")),
                            json={"length_s": 30, "days": ["2026-06-12"]})
        assert r.status_code in (200, 201), r.text
    assert not (paths._DATA_DIR / "users").exists()


@pytest.mark.parametrize("url", URLS[1:])
def test_geometry_outside_the_selection_is_checked_not_drawn_and_never_written(env, url):
    _secret_week(env)
    geometry = {"501": SECRET_TRACK, "502": SECRET_ENDPOINTS}
    body = {"length_s": 30, "days": ["2026-06-10"], "decrypted_geometry": geometry}

    plan = env.client.post(URLS[0].format(_trip_id("SecretWeek")), json=body).json()
    assert plan["legs"] == 1 and plan["skipped"] == []

    r = env.client.post(url.format(_trip_id("SecretWeek")), json=body)
    assert r.status_code == 201, r.text
    job_id = r.json()["job_id"]
    path = paths.geometry_path(env.owner, job_id)
    assert json.loads(path.read_text()) == {"501": SECRET_TRACK}
    assert SECRET_ENDPOINTS not in path.read_text()
    assert SECRET_ENDPOINTS not in _jobs(env)[0].request_json

    # A line outside the selection is still checked as today.
    bad = {**body, "decrypted_geometry": {"501": SECRET_TRACK, "502": "not a polyline"}}
    for u in (URLS[0], url):
        r = env.client.post(u.format(_trip_id("SecretWeek")), json=bad)
        assert r.status_code == 422 and "[502]" in r.text
    foreign = {**body, "decrypted_geometry": {"501": SECRET_TRACK, "503": SECRET_TRACK}}
    r = env.client.post(url.format(_trip_id("SecretWeek")), json=foreign)
    assert r.status_code == 422 and "[503]" in r.text
    assert len(_jobs(env)) == 1


def test_the_worker_draws_only_the_selected_days_consented_lines(env, monkeypatch):
    _secret_week(env)
    seen = _fake_renderer(monkeypatch)
    _run_inline(env, monkeypatch)
    r = env.client.post(f"/api/projects/{_trip_id('SecretWeek')}/video", json={
        "length_s": 30, "days": ["2026-06-10", "2026-06-12"],
        "decrypted_geometry": {"501": SECRET_TRACK, "502": SECRET_ENDPOINTS}})
    assert r.status_code == 201, r.text
    assert seen[0]["geometry"] == {501: SECRET_TRACK}
    assert seen[0]["request"]["days"] == ["2026-06-10", "2026-06-12"]

    from src.video.options import VideoOptions, timeline_for_options
    tl = timeline_for_options(_load_trip(env, "SecretWeek"),
                              VideoOptions.from_request(seen[0]["request"]),
                              seen[0]["geometry"])
    assert [leg.ref for leg in tl.legs] == [501, 503] and tl.skipped == ()


# ── overview framing and the rest of the trip (VIDEO_OVERVIEW_FRAMING_PLAN) ──

OVERVIEW = {"length_s": 30, "camera": "overview"}
# Digits no other value here has, so a leak into a row, a log line or an
# error detail shows (Convention 2).
BOUNDS = {"west": 11.987654, "south": 39.876543, "east": 13.765432, "north": 41.654321}
BOUND_TEXTS = ("11.987654", "39.876543", "13.765432", "41.654321")


def _bounds_leaks(text):
    return [t for t in BOUND_TEXTS if t in text]


@pytest.mark.parametrize("body", [
    {"camera": "variable", "days": ["2026-06-12"], "overview_framing": "trip"},
    {"camera": "fixed", "days": ["2026-06-12"], "overview_context": "faded"},
    {"camera": "overview", "overview_framing": "trip"},                  # no days
    {"camera": "overview", "overview_context": "faded"},
    {"camera": "overview", "days": ["2026-06-12"], "overview_framing": "whole"},
    {"camera": "overview", "days": ["2026-06-12"], "overview_context": "dim"},
])
def test_overview_options_need_the_overview_camera_and_days(env, body):
    """A 422 before consent (D1): an encrypted trip answers 422, not 409."""
    _secret_week(env)
    for url in URLS:
        r = env.client.post(url.format(_trip_id("SecretWeek")), json={"length_s": 30, **body})
        assert r.status_code == 422, (url, r.text)
    assert _jobs(env) == [] and env.enqueued == []
    assert not (paths._DATA_DIR / "users").exists()


def test_default_overview_options_store_todays_request(env):
    """Sent or not, the defaults store exactly the request stored before
    these options existed, with any camera."""
    _days_trip(env, "Week", [(401, "2026-06-10", False), (402, "2026-06-12", False)])
    defaults = {"overview_framing": "selection", "overview_context": "none"}
    for camera in ("overview", "variable"):
        for extra in ({}, defaults):
            r = env.client.post(f"/api/projects/{_trip_id('Week')}/video", json={
                "length_s": 30, "camera": camera, "days": ["2026-06-10"], **extra})
            assert r.status_code == 201, r.text
            assert json.loads(_jobs(env)[-1].request_json) == {
                "length_s": 30, "pacing": "fit", "days": ["2026-06-10"],
                "height": 720, "width": 1280, "camera": camera}


def test_the_plan_says_the_overview_options_are_understood(env, monkeypatch):
    plan = env.client.post(f"/api/projects/{_trip_id('Trip')}/video/plan", json={"length_s": 30}).json()
    assert plan["overview_options"] is True
    monkeypatch.setattr(video_api, "queue_has_workers", lambda name: False)
    plan = env.client.post(f"/api/projects/{_trip_id('Secret')}/video/plan", json={"length_s": 30}).json()
    assert plan["legs"] == 0 and plan["overview_options"] is True


def test_whole_trip_framing_of_an_encrypted_trip_asks_for_bounds_not_tracks(env, caplog):
    """The selection's encrypted activities need their tracks; the others,
    only the box (D5). The box goes to bounds.json alone: never the row,
    a log line or an error (D7, Convention 2)."""
    _secret_week(env)
    body = {**OVERVIEW, "days": ["2026-06-11", "2026-06-12"], "overview_framing": "trip"}
    track = {"decrypted_geometry": {"502": SECRET_TRACK}}
    with caplog.at_level(logging.DEBUG):
        # The plan asks for neither (VIDEO_PLAN_ONCE_PLAN D3).
        for extra in ({}, track, {"trip_bounds": BOUNDS}, {**track, "trip_bounds": BOUNDS}):
            r = env.client.post(URLS[0].format(_trip_id("SecretWeek")), json={**body, **extra})
            assert r.status_code == 200, r.text
            assert not _bounds_leaks(r.text)
        for url in URLS[1:]:
            r = env.client.post(url.format(_trip_id("SecretWeek")), json=body)
            assert r.status_code == 409, r.text
            detail = r.json()["detail"]
            assert detail["code"] == "consent_required"
            assert detail["consent_required"] == [502] and detail["bounds_required"] == [501]
            r = env.client.post(url.format(_trip_id("SecretWeek")), json={**body, **track})
            assert r.status_code == 409, r.text
            detail = r.json()["detail"]
            assert detail["consent_required"] == [] and detail["bounds_required"] == [501]
            # The box without the tracks: still the tracks.
            r = env.client.post(url.format(_trip_id("SecretWeek")), json={**body, "trip_bounds": BOUNDS})
            assert r.status_code == 409, r.text
            detail = r.json()["detail"]
            assert detail["consent_required"] == [502] and detail["bounds_required"] == []

            r = env.client.post(url.format(_trip_id("SecretWeek")),
                                json={**body, **track, "trip_bounds": BOUNDS})
            assert r.status_code in (200, 201), r.text
            assert not _bounds_leaks(r.text)

    jobs = _jobs(env)
    assert [j.kind for j in jobs] == ["video", "preview"]
    for job in jobs:
        request = json.loads(job.request_json)
        assert request["overview_framing"] == "trip" and "overview_context" not in request
        assert "trip_bounds" not in request and not _bounds_leaks(job.request_json)
        path = paths.bounds_path(env.owner, job.id)
        assert json.loads(path.read_text()) == BOUNDS
        assert paths.read_job_bounds(env.owner, job.id) == video_api.TripBounds(**BOUNDS)
        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert paths.read_job_geometry(env.owner, job.id) == {502: SECRET_TRACK}
    assert len(caplog.records) > 0
    assert not _bounds_leaks(caplog.text)
    for record in caplog.records:
        assert not _bounds_leaks(record.getMessage())


@pytest.mark.parametrize("trip, extra", [
    ("Week", {"overview_framing": "trip"}),                     # nothing encrypted
    ("SecretWeek", {"overview_framing": "selection"}),          # selection framing
    ("SecretWeek", {"overview_framing": "trip", "overview_context": "faded",
                    "decrypted_geometry": {"501": SECRET_TRACK, "502": SECRET_ENDPOINTS}}),
])
def test_trip_bounds_not_needed_are_ignored_and_never_written(env, trip, extra):
    _days_trip(env, "Week", [(401, "2026-06-10", False), (402, "2026-06-12", False)])
    _secret_week(env)
    for url in URLS[1:]:
        r = env.client.post(url.format(_trip_id(trip)), json={
            **OVERVIEW, "days": ["2026-06-12"], "trip_bounds": BOUNDS, **extra})
        assert r.status_code == 201, r.text
    for job in _jobs(env):
        assert not paths.bounds_path(env.owner, job.id).exists()
        assert not _bounds_leaks(job.request_json)


def test_the_faded_trip_asks_consent_for_the_whole_trip_and_keeps_its_lines(env):
    """Faded draws every activity of the trip, so every encrypted one needs
    its track and every line is kept (D6) — unlike a plain selection, whose
    other lines are dropped (D9)."""
    _secret_week(env)
    body = {**OVERVIEW, "days": ["2026-06-12"], "overview_context": "faded"}
    # The plan asks nothing (VIDEO_PLAN_ONCE_PLAN D3): see the plan tests.
    for url in URLS[1:]:
        for framing in ("selection", "trip"):
            r = env.client.post(url.format(_trip_id("SecretWeek")),
                                json={**body, "overview_framing": framing})
            assert r.status_code == 409, r.text
            detail = r.json()["detail"]
            assert detail["consent_required"] == [501, 502]
            assert detail["bounds_required"] == []
    geometry = {"501": SECRET_TRACK, "502": SECRET_ENDPOINTS}
    for url in URLS[1:]:
        r = env.client.post(url.format(_trip_id("SecretWeek")),
                            json={**body, "decrypted_geometry": geometry})
        assert r.status_code == 201, r.text
        job_id = r.json()["job_id"]
        assert json.loads(paths.geometry_path(env.owner, job_id).read_text()) == geometry
        assert json.loads(_jobs(env)[-1].request_json)["overview_context"] == "faded"


@pytest.mark.parametrize("bounds", [
    {"west": 11.987654, "south": 41.654321, "east": 13.765432, "north": 39.876543},
    {"west": 13.765432, "south": 39.876543, "east": 11.987654, "north": 41.654321},
    {"west": -211.987654, "south": 39.876543, "east": 213.765432, "north": 41.654321},
    {"west": 11.987654, "south": 39.876543, "east": 13.765432, "north": 91.654321},
    {"west": 11.987654, "south": -91.654321, "east": 13.765432, "north": 41.654321},
    {"west": -541.987654, "south": 39.876543, "east": -513.765432, "north": 41.654321},
    {"west": 541.987654, "south": 39.876543, "east": 543.765432, "north": 41.654321},
    {"west": float("nan"), "south": 39.876543, "east": 13.765432, "north": 41.654321},
    {"west": 11.987654, "south": 39.876543, "east": float("inf"), "north": 41.654321},
])
def test_invalid_trip_bounds_are_422_naming_no_coordinate(env, caplog, bounds):
    _secret_week(env)
    texts = [repr(v) for v in bounds.values() if math.isfinite(v)]
    payload = json.dumps({**OVERVIEW, "days": ["2026-06-12"], "overview_framing": "trip",
                          "trip_bounds": bounds})                # NaN/Infinity tokens too
    with caplog.at_level(logging.DEBUG):
        for url in URLS:
            r = env.client.post(url.format(_trip_id("SecretWeek")), content=payload,
                                headers={"Content-Type": "application/json"})
            assert r.status_code == 422, (url, r.text)
            if len(texts) == 4:     # NaN and Infinity stop at api/json_guard.py first
                assert "trip_bounds" in r.text
            for text in texts + ["NaN", "Infinity"]:
                assert text.lstrip("-") not in r.text, text
    for text in texts:
        assert text.lstrip("-") not in caplog.text
    assert _jobs(env) == [] and env.enqueued == []
    assert not (paths._DATA_DIR / "users").exists()


@pytest.mark.parametrize("extra, expect_bounds", [
    ({"overview_framing": "trip", "trip_bounds": BOUNDS,
      "decrypted_geometry": {"502": SECRET_TRACK}}, True),
    ({"overview_framing": "trip", "overview_context": "faded",
      "decrypted_geometry": {"501": SECRET_TRACK, "502": SECRET_ENDPOINTS}}, False),
])
def test_the_worker_frames_and_fades_what_the_api_built(env, monkeypatch, extra, expect_bounds):
    """The worker's timeline, rebuilt from the row, geometry.json and
    bounds.json, has the API's frame box and context (D3, D7); bounds.json
    is gone once the job ends."""
    from src.video import renderer
    from src.video.camera import lonlat_to_world

    _secret_week(env)
    api_timelines = []
    real_builder = video_api.timeline_for_options

    def spy(*args, **kw):
        api_timelines.append(real_builder(*args, **kw))
        return api_timelines[-1]
    monkeypatch.setattr(video_api, "timeline_for_options", spy)

    rendered = []

    def fake_render_timeline(timeline, size, out_path, **kw):
        rendered.append(timeline)
        out_path.write_bytes(b"mp4")
        return out_path
    monkeypatch.setattr(renderer, "render_timeline", fake_render_timeline)
    _run_inline(env, monkeypatch)

    r = env.client.post(f"/api/projects/{_trip_id('SecretWeek')}/video", json={
        **OVERVIEW, "days": ["2026-06-11", "2026-06-12"], **extra})
    assert r.status_code == 201, r.text
    [job] = _jobs(env)
    assert job.status == "done", job.error_message
    assert not paths.bounds_path(env.owner, job.id).exists()
    assert not paths.geometry_path(env.owner, job.id).exists()

    [api_tl] = api_timelines
    [worker_tl] = rendered
    assert worker_tl.frame_box is not None
    assert worker_tl.frame_box == api_tl.frame_box
    assert len(worker_tl.context) == len(api_tl.context)
    east, south = lonlat_to_world(BOUNDS["east"], BOUNDS["south"])
    widened = worker_tl.frame_box[2] >= east and worker_tl.frame_box[3] >= south
    assert widened == expect_bounds
    assert bool(worker_tl.context) != expect_bounds                    # 501, faded


# ── one plan for both scopes, no consent (docs/plans/VIDEO_PLAN_ONCE_PLAN.md) ──

SCOPE_FIGURES = ("legs", "clip_counts", "days", "real_time_lengths", "skipped")


def _plan(env, trip, **body):
    r = env.client.post(URLS[0].format(_trip_id(trip)), json={"length_s": 30, **body})
    assert r.status_code == 200, r.text
    return r.json()


def _figures(plan):
    return {k: plan[k] for k in SCOPE_FIGURES}


def _top(plan):
    return {k: v for k, v in plan.items() if k != "selection"}


def _pending(days):
    return {"legs": 0, "clip_counts": {"10": 0, "30": 0, "60": 0, "90": 0}, "days": days,
            "real_time_lengths": video_api.real_time_lengths(days), "skipped": []}


def test_a_plan_with_selection_days_answers_both_scopes(env):
    """The top level is the full trip's plan, the selection today's plan
    with days (D1)."""
    _days_trip(env, "Week", [(401, "2026-06-10", False), (402, "2026-06-11", False),
                             (403, "2026-06-14", False)])
    full = _plan(env, "Week")
    assert full["both_scopes"] is True and full["selection"] is None
    both = _plan(env, "Week", selection_days=["2026-06-14", "2026-06-10", "2026-06-14"])
    assert _top(both) == _top(full)
    some = _plan(env, "Week", days=["2026-06-10", "2026-06-14"])
    assert some["selection"] is None
    assert both["selection"] == {**_figures(some), "error": None}
    assert both["selection"]["legs"] == 2 and both["selection"]["days"] == 2


def test_an_encrypted_trip_without_geometry_is_pending_never_409(env):
    """Makeable, no geometry: 200 with a pending full trip and selection,
    and a day count from plaintext dates (D3, D4)."""
    _secret_week(env)
    plan = _plan(env, "SecretWeek", selection_days=["2026-06-11"])
    assert plan["available"] is True and plan["quota"]["remaining"] is None
    assert _figures(plan) == _pending(3)                    # 10 … 12 June
    assert plan["clips"] == [] and plan["consent_required"] == []
    assert plan["selection"] == {**_pending(1), "error": None}
    assert not (paths._DATA_DIR / "users").exists()


@pytest.mark.parametrize("spec", [
    # Encrypted activities on both sides of the plaintext ones: they widen the axis.
    [(601, "2026-06-05", True), (602, "2026-06-10", False), (603, "2026-06-20", True)],
    # Only encrypted activities.
    [(601, "2026-06-05", True), (603, "2026-06-08", True)],
    # A plaintext one alone in the middle, an encrypted one first.
    [(601, "2026-06-01", True), (602, "2026-06-03", False)],
])
def test_the_pending_day_count_is_the_count_after_consent(env, spec):
    _days_trip(env, "Mixed", spec)
    secret = [aid for aid, _, encrypted in spec if encrypted]
    lines = [SECRET_TRACK, SECRET_ENDPOINTS]
    geometry = {str(aid): lines[n % 2] for n, aid in enumerate(secret)}

    pending = _plan(env, "Mixed")
    assert pending["legs"] == 0
    full = _plan(env, "Mixed", decrypted_geometry=geometry)
    assert full["legs"] == len(spec)
    assert pending["days"] == full["days"] > 1
    assert pending["real_time_lengths"] == full["real_time_lengths"]
    # One line of two: still pending, still the same count.
    partial = _plan(env, "Mixed", decrypted_geometry={str(secret[0]): SECRET_TRACK})
    if len(secret) > 1:
        assert partial["legs"] == 0 and partial["days"] == full["days"]


def test_trip_day_count_counts_the_waiting_activities_by_their_dates(env):
    """A waiting activity counts by its plaintext date, as its leg will once
    it has a line (D4)."""
    from src.video.options import trip_day_count
    _days_trip(env, "Mixed", [(601, "2026-06-05", True), (602, "2026-06-09", False)])
    project = _load_trip(env, "Mixed")
    assert trip_day_count(project, {}, [601]) == 5
    assert trip_day_count(project, {601: SECRET_TRACK}, []) == 5
    assert trip_day_count(project, {}, []) == 1         # the plaintext one alone
    assert trip_day_count(_load_trip(env, "Empty"), {}, []) == 0


def test_geometry_for_the_selection_only_plans_it_and_leaves_the_trip_pending(env):
    _secret_week(env)
    body = {"decrypted_geometry": {"501": SECRET_TRACK}}
    plan = _plan(env, "SecretWeek", selection_days=["2026-06-10", "2026-06-12"], **body)
    assert _figures(plan) == _pending(3) and plan["clips"] == []
    selection = plan["selection"]
    assert selection["legs"] == 2 and selection["days"] == 2 and selection["error"] is None
    assert selection["clip_counts"]["30"] >= 1
    today = _plan(env, "SecretWeek", days=["2026-06-10", "2026-06-12"], **body)
    assert selection == {**_figures(today), "error": None}


def test_a_selection_that_cannot_be_made_is_an_error_beside_the_full_trip(env):
    """Nothing to animate, or days outside the trip: the selection says
    why, with today's messages, and the full trip's figures are intact (D5)."""
    _days_trip(env, "Gap", [(401, "2026-06-10", False), (402, "2026-06-14", False)])
    full = _plan(env, "Gap")
    assert full["legs"] == 2

    plan = _plan(env, "Gap", selection_days=["2026-06-12"])
    assert _top(plan) == _top(full)
    assert plan["selection"] == {**_pending(0), "error": {
        "code": "nothing_to_animate",
        "message": "Nothing in the selected days can be animated", "days": None}}

    plan = _plan(env, "Gap", selection_days=["2026-06-15", "2026-06-08", "2026-06-10"])
    assert _top(plan) == _top(full)
    assert plan["selection"] == {**_pending(0), "error": {
        "code": "days_outside_trip", "message": "Some selected days are not in this trip.",
        "days": ["2026-06-08", "2026-06-15"]}}


def test_a_pending_selection_outside_the_trip_is_reported_from_dates_alone(env):
    _secret_week(env)
    plan = _plan(env, "SecretWeek", selection_days=["2026-06-01", "2026-06-10"])
    assert _figures(plan) == _pending(3)
    assert plan["selection"]["error"]["code"] == "days_outside_trip"
    assert plan["selection"]["error"]["days"] == ["2026-06-01"]
    assert plan["selection"]["legs"] == 0 and plan["selection"]["days"] == 0


def test_the_full_trips_errors_stay_422_with_selection_days(env):
    r = env.client.post(URLS[0].format(_trip_id("Empty")),
                        json={"length_s": 30, "selection_days": ["2026-06-10"]})
    assert r.status_code == 422 and "Nothing in this trip can be animated" in r.text


def test_selection_days_with_days_is_422_and_days_alone_is_todays_plan(env):
    _days_trip(env, "Week", [(401, "2026-06-10", False), (402, "2026-06-11", False),
                             (403, "2026-06-14", False)])
    geometry = {"201": SECRET_TRACK, "202": SECRET_ENDPOINTS}
    r = env.client.post(URLS[0].format(_trip_id("Week")), json={
        "length_s": 30, "days": ["2026-06-10"], "selection_days": ["2026-06-11"]})
    assert r.status_code == 422 and "selection_days" in r.text
    r = env.client.post(URLS[0].format(_trip_id("Secret")), json={
        "length_s": 30, "days": ["2026-06-10"], "selection_days": ["2026-06-10"],
        "decrypted_geometry": geometry})
    assert r.status_code == 422 and SECRET_TRACK not in r.text

    # An older client's days: the top level is those days, as before.
    plan = _plan(env, "Week", days=["2026-06-11"])
    assert plan["legs"] == 1 and plan["days"] == 1 and plan["selection"] is None
    assert [c["date"] for c in plan["clips"]] == ["2026-06-11"]


@pytest.mark.parametrize("days", [[], _iso_days(1001), ["2026-6-10"], "2026-06-10"])
def test_bad_selection_days_are_422(env, days):
    r = env.client.post(URLS[0].format(_trip_id("Trip")),
                        json={"length_s": 30, "selection_days": days})
    assert r.status_code == 422, r.text


def test_selection_days_geometry_is_still_checked_in_full(env):
    """A line outside both scopes is checked as before (D3 asks nothing,
    refuses the same)."""
    _secret_week(env)
    for geometry in ({"501": SECRET_TRACK, "502": "not a polyline"},
                     {"501": SECRET_TRACK, "503": SECRET_TRACK}):
        r = env.client.post(URLS[0].format(_trip_id("SecretWeek")), json={
            "length_s": 30, "selection_days": ["2026-06-10"], "decrypted_geometry": geometry})
        assert r.status_code == 422, r.text
        assert SECRET_TRACK not in r.text
    assert not (paths._DATA_DIR / "users").exists()


@pytest.mark.parametrize("extra, legs", [
    ({"overview_framing": "trip"}, 0),                                       # no track
    ({"overview_framing": "trip", "decrypted_geometry": {"502": SECRET_TRACK}}, 2),  # no box
    ({"overview_framing": "trip", "trip_bounds": BOUNDS}, 0),
    ({"overview_context": "faded"}, 0),
    ({"overview_context": "faded", "decrypted_geometry": {"502": SECRET_TRACK}}, 2),
])
def test_an_older_clients_overview_plan_is_200_never_409(env, extra, legs):
    """Days and overview options, with missing bounds or tracks: the figures
    of those days, pending while one of their tracks is missing (D2, D3)."""
    _secret_week(env)
    plan = _plan(env, "SecretWeek", **OVERVIEW, days=["2026-06-11", "2026-06-12"], **extra)
    assert plan["legs"] == legs and plan["days"] == 2
    assert plan["consent_required"] == [] and not _bounds_leaks(json.dumps(plan))


@pytest.mark.parametrize("extra", [
    {"overview_framing": "trip"}, {"overview_context": "faded"},
    {"overview_framing": "trip", "overview_context": "faded"}])
def test_overview_options_beside_selection_days_are_422(env, extra):
    _secret_week(env)
    r = env.client.post(URLS[0].format(_trip_id("SecretWeek")), json={
        **OVERVIEW, "selection_days": ["2026-06-12"], **extra})
    assert r.status_code == 422, r.text


def test_create_and_preview_still_ask_consent_where_they_did(env):
    """Every 409 of POST /video and POST /video/preview is unchanged (D3):
    the whole trip, a selection, its whole-trip framing and the faded trip."""
    _secret_week(env)
    cases = [
        ({"length_s": 30}, [501, 502], []),
        ({"length_s": 30, "days": ["2026-06-11"]}, [502], []),
        ({**OVERVIEW, "days": ["2026-06-11"], "overview_framing": "trip",
          "decrypted_geometry": {"502": SECRET_TRACK}}, [], [501]),
        ({**OVERVIEW, "days": ["2026-06-12"], "overview_context": "faded"}, [501, 502], []),
    ]
    for url in URLS[1:]:
        for body, tracks, boxes in cases:
            r = env.client.post(url.format(_trip_id("SecretWeek")), json=body)
            assert r.status_code == 409, (url, body, r.text)
            detail = r.json()["detail"]
            assert detail["consent_required"] == tracks and detail["bounds_required"] == boxes
            # The plan with the same body asks nothing.
            assert env.client.post(URLS[0].format(_trip_id("SecretWeek")),
                                   json=body).status_code == 200
    assert _jobs(env) == [] and env.enqueued == []


# ── the brand mark (docs/plans/BRAND_MARK_PLAN.md, #713, U3) ─────────────────

def _paid(env):
    """An administrator's override to a paid plan, the owner's own."""
    from models.billing import Subscription
    from src.billing.plans import TIER_1
    with Session(env.engine) as sess:
        sess.add(Subscription(user_info_id=env.owner, admin_override_plan=TIER_1))
        sess.commit()


def _worker_marks(monkeypatch):
    """The ``brand_mark`` the real worker renders each job with: the video's
    ``render_timeline`` and the preview's frame renderer, both replaced."""
    from src.video import renderer
    marks = []

    def fake_render_timeline(timeline, size, out_path, **kw):
        marks.append(("video", kw["brand_mark"]))
        out_path.write_bytes(b"mp4")
        return out_path

    def fake_preview_frames(timeline, target_size, camera, title, tile_fetcher=None, *,
                            brand_mark):
        marks.append(("preview", brand_mark))
        return None

    def fake_write(frames, out_path, **kw):
        out_path.write_bytes(b"webp")
        return out_path

    monkeypatch.setattr(renderer, "render_timeline", fake_render_timeline)
    monkeypatch.setattr(renderer, "_preview_frame_renderer", fake_preview_frames)
    monkeypatch.setattr(renderer, "_write_preview_webp", fake_write)
    return marks


_TODAY = {"length_s": 30, "pacing": "fit", "height": 720, "width": 1280, "camera": "variable"}


def _post_both(env, body):
    for url in URLS[1:]:
        r = env.client.post(url.format(_trip_id("Trip")), json=body)
        assert r.status_code == 201, (url, r.text)
    jobs = _jobs(env)
    assert [j.kind for j in jobs] == ["video", "preview"]
    assert all(j.status == "done" for j in jobs), [j.error_message for j in jobs]
    return [json.loads(j.request_json) for j in jobs]


def test_a_free_accounts_opt_out_is_overridden_and_the_worker_draws_the_mark(
        env, monkeypatch):
    """Decision 5: not refused, but stored as today's request, and rendered
    with the mark, on create and on preview."""
    monkeypatch.setenv("BILLING_ENABLED", "1")
    marks = _worker_marks(monkeypatch)
    _run_inline(env, monkeypatch)
    assert _post_both(env, {"length_s": 30, "brand_mark": False}) == [_TODAY, _TODAY]
    assert marks == [("video", True), ("preview", True)]


def test_a_trial_alone_cannot_remove_the_mark(env, monkeypatch):
    from models.billing import PlanGrant
    from src.billing.grants import TRIAL
    from src.billing.plans import TIER_2
    monkeypatch.setenv("BILLING_ENABLED", "1")
    now = time.time()
    with Session(env.engine) as sess:
        sess.add(PlanGrant(user_info_id=env.owner, plan=TIER_2, source=TRIAL,
                           starts_at=now - 86_400, ends_at=now + 86_400))
        sess.commit()
    marks = _worker_marks(monkeypatch)
    _run_inline(env, monkeypatch)
    assert _post_both(env, {"length_s": 30, "brand_mark": False}) == [_TODAY, _TODAY]
    assert marks == [("video", True), ("preview", True)]


@pytest.mark.parametrize("billing", ["paid", "off"])
def test_a_permitted_opt_out_is_stored_and_the_worker_leaves_the_mark_out(
        env, monkeypatch, billing):
    if billing == "paid":
        monkeypatch.setenv("BILLING_ENABLED", "1")
        _paid(env)
    marks = _worker_marks(monkeypatch)
    _run_inline(env, monkeypatch)
    expected = {**_TODAY, "brand_mark": False}
    assert _post_both(env, {"length_s": 30, "brand_mark": False}) == [expected, expected]
    assert marks == [("video", False), ("preview", False)]


@pytest.mark.parametrize("billing", ["free", "paid", "off"])
@pytest.mark.parametrize("sent", [{}, {"brand_mark": True}])
def test_a_request_with_the_mark_stores_todays_request(env, monkeypatch, billing, sent):
    if billing != "off":
        monkeypatch.setenv("BILLING_ENABLED", "1")
    if billing == "paid":
        _paid(env)
    marks = _worker_marks(monkeypatch)
    _run_inline(env, monkeypatch)
    assert _post_both(env, {"length_s": 30, **sent}) == [_TODAY, _TODAY]
    assert marks == [("video", True), ("preview", True)]


@pytest.mark.parametrize("value", ["", "maybe", None, [], {}])
def test_a_brand_mark_that_is_not_a_boolean_is_422(env, value):
    for url in URLS[1:]:
        r = env.client.post(url.format(_trip_id("Trip")),
                            json={"length_s": 30, "brand_mark": value})
        assert r.status_code == 422, (url, r.text)
    assert _jobs(env) == []


@pytest.mark.parametrize("billing, expected", [
    ("free", False), ("paid", True), ("off", True)])
def test_the_plan_says_whether_the_mark_may_be_removed(env, monkeypatch, billing, expected):
    if billing != "off":
        monkeypatch.setenv("BILLING_ENABLED", "1")
    if billing == "paid":
        _paid(env)
    plan = env.client.post(URLS[0].format(_trip_id("Trip")), json={"length_s": 30})
    assert plan.status_code == 200, plan.text
    assert plan.json()["brand_mark_removable"] is expected


def test_a_stored_request_without_the_key_draws_the_mark():
    """Jobs queued before the upgrade, and every job with the mark."""
    from src.video import renderer
    assert renderer._brand_mark(dict(_TODAY)) is True
    assert renderer._brand_mark({**_TODAY, "brand_mark": True}) is True
    assert renderer._brand_mark({**_TODAY, "brand_mark": False}) is False
