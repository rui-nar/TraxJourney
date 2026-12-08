"""A 402 ``quota_exceeded`` says whose account was measured (#716, Decision 1).

The owner's for trip data (a companion's write included), the caller's for a new
trip, a video and a video height. ``quota_body`` is the one builder of the
body's fields; the handler adds only ``request_id``.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel

import api.people as people_mod
import api.video as video_mod
import models.db as db_module
from api.deps import get_current_user
from api.router import app
from models.billing import UserUsage
from models.project_db import DBMemory, DBProject, DBProjectMember
from models.user import UserInfo
from src.billing.entitlements import (
    ensure_project_quota,
    ensure_storage_quota,
    ensure_trip_days_quota,
    ensure_video_quota,
    quota_body,
)
from src.billing.over_plan import ensure_can_add
from src.billing.plans import PLAN_ORDER
from src.exceptions.errors import QuotaExceeded

_MB = 1024 * 1024


@pytest.fixture
def env(monkeypatch, tmp_path):
    """User 1 owns "Trip 1" (10 days, at the Free limits); user 2 edits it."""
    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(people_mod, "_DATA_DIR", str(tmp_path))
    for var in ("STRIPE_SECRET_KEY", "TRIAL_PLAN", "TRIAL_DAYS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("BILLING_ENABLED", "1")
    monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
    monkeypatch.setenv("FREE_MAX_PROJECTS", "1")
    monkeypatch.setenv("FREE_MAX_STORAGE_MB", "1")
    monkeypatch.setenv("FREE_MAX_TRIP_DAYS", "10")
    monkeypatch.setenv("FREE_MAX_VIDEOS_PER_MONTH", "0")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        sess.add(UserInfo(id=1, email="owner@example.com", display_name="Owner"))
        sess.add(UserInfo(id=2, email="mate@example.com", display_name="Mate"))
        sess.add(DBProject(id=1, user_info_id=1, name="Trip 1"))
        sess.commit()
        sess.add(DBProjectMember(project_id=1, user_info_id=2, role="editor", invited_by=1))
        sess.add(DBMemory(project_id=1, date="2026-06-01", geo_mode="custom", photos_json="[]"))
        sess.add(DBMemory(project_id=1, date="2026-06-10", geo_mode="custom", photos_json="[]"))
        sess.add(UserUsage(user_info_id=1, storage_bytes=_MB))
        sess.commit()
    try:
        with Session(engine) as sess:
            yield sess
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _refusal(fn, *args, **kwargs) -> QuotaExceeded:
    with pytest.raises(QuotaExceeded) as caught:
        fn(*args, **kwargs)
    return caught.value


def test_a_new_trip_names_the_caller(env):
    exc = _refusal(ensure_project_quota, env, 1)
    assert (exc.resource, exc.account_id) == ("projects", 1)
    assert quota_body(exc)["account_id"] == 1


def test_storage_names_the_account_it_measured(env):
    exc = _refusal(ensure_storage_quota, env, 1, 10)
    assert (exc.resource, exc.account_id) == ("storage", 1)
    assert quota_body(exc)["account_id"] == 1


def test_trip_days_names_the_owner(env):
    exc = _refusal(ensure_trip_days_quota, env, 1, 1, "2026-06-20")
    assert (exc.resource, exc.account_id) == ("trip_days", 1)
    assert quota_body(exc)["account_id"] == 1


def test_a_video_names_the_requester(env):
    exc = _refusal(ensure_video_quota, env, 2)
    assert (exc.resource, exc.account_id) == ("videos", 2)
    assert quota_body(exc)["account_id"] == 2


def test_a_video_height_names_the_requester_and_says_subscribed(env):
    exc = _refusal(video_mod._ensure_height, env, 2, 1080)
    assert (exc.resource, exc.account_id, exc.subscribed) == ("video_height", 2, False)
    body = quota_body(exc)
    assert (body["account_id"], body["subscribed"]) == (2, False)


def test_ensure_can_add_names_the_owner_whoever_asks(env):
    env.add(DBProject(id=2, user_info_id=1, name="Trip 2"))
    env.commit()
    exc = _refusal(ensure_can_add, env, 1, 1)
    assert (exc.resource, exc.account_id) == ("projects", 1)
    assert quota_body(exc)["account_id"] == 1


def test_a_companion_refused_on_the_owners_trip_sees_the_owners_id(env, monkeypatch):
    """Over its plan, the owner's account refuses the companion's write."""
    env.add(DBProject(id=2, user_info_id=1, name="Trip 2"))
    env.commit()
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": "2", "email": "mate@example.com"}
    trip = env.get(DBProject, 1).public_id

    r = TestClient(app).post("/api/people/", json={"trip_id": trip, "name": "Bo"})

    assert r.status_code == 402, r.text
    body = r.json()
    assert body["code"] == "quota_exceeded"
    assert body["account_id"] == 1
    assert "request_id" in body


def test_the_body_leaves_out_what_the_raiser_did_not_say():
    exc = QuotaExceeded("no", plan="free", limit=1, used=1, resource="projects")
    body = quota_body(exc)
    assert "account_id" not in body and "subscribed" not in body
    assert body["needed"] == 1 and "request_id" not in body


def test_the_catalogue_carries_the_video_limits_per_plan(env):
    plans = TestClient(app).get("/api/billing/plans").json()
    assert [p["id"] for p in plans] == list(PLAN_ORDER)
    for plan in plans:
        assert "max_videos_per_month" in plan["limits"]
        assert "max_video_height" in plan["limits"]
    free = plans[0]["limits"]
    assert (free["max_videos_per_month"], free["max_video_height"]) == (0, 720)
    assert plans[1]["limits"]["max_video_height"] == 1080
