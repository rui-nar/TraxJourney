"""`/me` and the admin view report the trial (#718, U4).

``/me`` gains six additive fields — ``trial``, ``trial_grants_plan``,
``trial_ended_at``, ``over_plan``, ``over_plan_reasons`` and
``subscribed_plan`` — and the admin dashboard resolves the plan with the same
rule as ``plan_for``, adding ``trial_ends_at``.

Drives the real ``api.router.app`` against a file database for ``/me``, and the
admin router for the dashboard.
"""
from __future__ import annotations

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel

import models.db as db_module
import src.admin.storage as storage_mod
from api.admin import router as admin_router
from api.deps import get_current_user
from api.router import app
from models.billing import PlanGrant, StoreSubscription, Subscription
from models.project_db import DBProject
from models.user import LocalUser, UserInfo
from src.billing.grants import TRIAL
from src.billing.plans import FREE, TIER_1, TIER_2, TIER_3

_DAY = 86_400.0

#: The keys ``/me`` answered with before #718.
_EXISTING_KEYS = {
    "billing_enabled", "quotas_enforced", "plan", "plan_name", "status",
    "cancel_at_period_end", "current_period_end", "admin_override",
    "pending_plan", "pending_plan_name", "pending_plan_at", "withdrawal_open",
    "withdrawal_closes_at", "limits", "usage", "store", "subscriptions",
    "duplicate", "purchase_channels", "store_account_token", "portal_available",
}
_DEFAULTS = {
    "trial": None, "trial_grants_plan": False, "trial_ended_at": 0.0,
    "over_plan": False, "over_plan_reasons": [], "subscribed_plan": FREE,
}


@pytest.fixture
def engine(monkeypatch, tmp_path):
    test_engine = db_module._make_engine(
        f"sqlite:///{(tmp_path / 'trial_api.db').as_posix()}")
    db_module._configure_sqlite(test_engine)
    monkeypatch.setattr(db_module, "engine", test_engine)
    monkeypatch.setattr(storage_mod, "_DATA_DIR", str(tmp_path))
    storage_mod.refresh_storage_cache()
    SQLModel.metadata.create_all(test_engine)
    for var in ("BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY", "TRIAL_PLAN",
                "TRIAL_DAYS", "FREE_MAX_PROJECTS", "FREE_MAX_STORAGE_MB",
                "FREE_MAX_TRIP_DAYS", "TIER_2_MAX_PROJECTS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("BILLING_ENABLED", "1")
    with Session(test_engine) as sess:
        _user(sess, 1, "a@x.io", "A")
        sess.commit()
    yield test_engine
    app.dependency_overrides.clear()
    storage_mod.refresh_storage_cache()
    test_engine.dispose()


@pytest.fixture
def enforcing(monkeypatch):
    monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")


def _user(sess, uid, email, name, is_admin=False):
    local = LocalUser(username=email)
    sess.add(local)
    sess.commit()
    sess.refresh(local)
    sess.add(UserInfo(id=uid, local_auth_id=local.id, email=email,
                      display_name=name, is_admin=is_admin))


def _me() -> dict:
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": "1", "email": "a@x.io", "auth_provider": "local"}
    res = TestClient(app).get("/api/billing/me")
    assert res.status_code == 200
    return res.json()


def _trial(engine, *, start, end, plan=TIER_2, uid=1):
    with Session(engine) as sess:
        sess.add(PlanGrant(user_info_id=uid, plan=plan, source=TRIAL,
                           starts_at=start, ends_at=end))
        sess.commit()


def _live_trial(engine, uid=1) -> float:
    now = time.time()
    end = now + 10 * _DAY
    _trial(engine, start=now - 4 * _DAY, end=end, uid=uid)
    return end


def _ended_trial(engine, uid=1) -> float:
    now = time.time()
    end = now - 6 * _DAY
    _trial(engine, start=end - 14 * _DAY, end=end, uid=uid)
    return end


def _subscribe(engine, plan, uid=1):
    with Session(engine) as sess:
        sess.add(StoreSubscription(
            user_info_id=uid, store="stripe", external_id=f"sub_{plan}_{uid}",
            customer_id=f"cus_{uid}", plan=plan, status="active",
            current_period_end=time.time() + 30 * _DAY))
        sess.commit()


def _trips(engine, n, first=None, last=None, uid=1):
    with Session(engine) as sess:
        for i in range(n):
            sess.add(DBProject(user_info_id=uid, name=f"Trip {i}",
                               trip_start=first, trip_end=last))
        sess.commit()


# ── /me ──────────────────────────────────────────────────────────────────────

def test_no_trial_leaves_the_new_fields_at_their_defaults(engine):
    me = _me()

    assert set(me) == _EXISTING_KEYS | set(_DEFAULTS) | {"brand_mark_removable"}
    assert {k: me[k] for k in _DEFAULTS} == _DEFAULTS
    assert (me["plan"], me["status"], me["store"]) == (FREE, "none", "")


def test_a_live_trial_is_reported_and_grants_the_plan(engine):
    ends_at = _live_trial(engine)

    me = _me()

    assert (me["plan"], me["plan_name"], me["status"]) == (TIER_2, "Tier 2", "none")
    assert me["trial"] == {"plan": TIER_2, "plan_name": "Tier 2",
                           "ends_at": pytest.approx(ends_at)}
    assert me["trial_grants_plan"] is True
    assert me["trial_ended_at"] == 0.0
    assert me["subscribed_plan"] == FREE
    assert me["limits"]["max_projects"] == 10


def test_a_stronger_subscription_does_not_come_from_the_trial(engine):
    _live_trial(engine)
    _subscribe(engine, TIER_3)

    me = _me()

    assert me["plan"] == TIER_3
    assert me["trial_grants_plan"] is False
    assert me["subscribed_plan"] == TIER_3
    # The trial is still running; it just is not what decides the plan.
    assert me["trial"]["plan"] == TIER_2


def test_tier_1_bought_during_a_tier_2_trial(engine):
    _live_trial(engine)
    _subscribe(engine, TIER_1)

    me = _me()

    assert (me["plan"], me["subscribed_plan"]) == (TIER_2, TIER_1)
    assert me["trial_grants_plan"] is True
    assert (me["status"], me["store"]) == ("active", "stripe")


def test_an_ended_trial_with_three_trips_is_over_plan(engine, enforcing):
    ends_at = _ended_trial(engine)
    _trips(engine, 3)

    me = _me()

    assert me["plan"] == FREE
    assert me["trial"] is None
    assert me["trial_grants_plan"] is False
    assert me["trial_ended_at"] == pytest.approx(ends_at)
    assert me["over_plan"] is True
    assert me["over_plan_reasons"] == ["projects"]


def test_without_enforcement_nothing_is_over_plan(engine):
    ends_at = _ended_trial(engine)
    _trips(engine, 3)

    me = _me()

    assert me["trial_ended_at"] == pytest.approx(ends_at)
    assert me["over_plan"] is False
    assert me["over_plan_reasons"] == []


def test_an_ended_trial_with_one_long_trip(engine, enforcing):
    _ended_trial(engine)
    _trips(engine, 1, "2025-01-01", "2025-03-01")  # 60 days, Free covers 10

    me = _me()

    assert me["over_plan"] is True
    assert me["over_plan_reasons"] == ["trip_days"]


def test_a_live_trial_covers_what_free_would_not(engine, enforcing):
    _live_trial(engine)
    _trips(engine, 3, "2025-01-01", "2025-03-01")

    me = _me()

    assert me["over_plan"] is False
    assert me["over_plan_reasons"] == []


def test_billing_off_reports_the_defaults(engine, monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "0")
    monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
    _live_trial(engine)
    _trips(engine, 3)

    me = _me()

    assert me["billing_enabled"] is False
    assert {k: me[k] for k in _DEFAULTS} == _DEFAULTS


def test_billing_off_does_not_report_an_ended_trial(engine, monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "0")
    _ended_trial(engine)

    assert _me()["trial_ended_at"] == 0.0


# ── Admin view ───────────────────────────────────────────────────────────────

@pytest.fixture
def admin(engine):
    """Accounts 2 (trial only), 3 (Tier 3 subscriber on a trial), 4 (trial
    ended), 5 (comped Tier 1 on a trial); 9 is the admin calling."""
    with Session(engine) as sess:
        _user(sess, 2, "trial@x.io", "Trial")
        _user(sess, 3, "paying@x.io", "Paying")
        _user(sess, 4, "ended@x.io", "Ended")
        _user(sess, 5, "comped@x.io", "Comped")
        _user(sess, 9, "admin@x.io", "Admin", is_admin=True)
        sess.add(Subscription(user_info_id=5, admin_override_plan=TIER_1))
        sess.commit()
    trial_end = _live_trial(engine, uid=2)
    _live_trial(engine, uid=3)
    _subscribe(engine, TIER_3, uid=3)
    _ended_trial(engine, uid=4)
    _live_trial(engine, uid=5)
    api = FastAPI()
    api.dependency_overrides[get_current_user] = lambda: {
        "sub": "9", "email": "admin@x.io", "auth_provider": "local"}
    api.include_router(admin_router)
    return TestClient(api), trial_end


def test_admin_stats_show_the_trial_plan(admin):
    client, trial_end = admin

    users = {u["id"]: u for u in client.get("/api/admin/stats").json()["users"]}

    assert (users[2]["plan"], users[2]["plan_name"]) == (TIER_2, "Tier 2")
    assert users[2]["trial_ends_at"] == pytest.approx(trial_end)
    assert users[2]["subscription_status"] == "none"
    assert users[2]["is_comped"] is False
    # Not from the trial: no "Trial until" on these.
    assert (users[3]["plan"], users[3]["trial_ends_at"]) == (TIER_3, 0.0)
    assert (users[4]["plan"], users[4]["trial_ends_at"]) == (FREE, 0.0)
    assert (users[5]["plan"], users[5]["trial_ends_at"]) == (TIER_1, 0.0)
    assert users[5]["is_comped"] is True
    assert (users[1]["plan"], users[1]["trial_ends_at"]) == (FREE, 0.0)


def test_admin_search_shows_the_trial_plan(admin):
    client, trial_end = admin

    [row] = client.get("/api/admin/users/search?q=trial@").json()

    assert row["id"] == 2
    assert row["plan"] == TIER_2
    assert row["trial_ends_at"] == pytest.approx(trial_end)


def test_admin_stats_read_grants_in_one_query(admin, engine):
    """More accounts with grants cost no extra query: one for the page."""
    client, _ = admin

    def count() -> tuple[int, int]:
        """Queries on ``plan_grant``, and every query, of one stats call."""
        statements: list[str] = []
        listener = lambda *a: statements.append(a[2])  # noqa: E731
        event.listen(engine, "before_cursor_execute", listener)
        try:
            assert client.get("/api/admin/stats").status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return sum("plan_grant" in s for s in statements), len(statements)

    grant_queries, before = count()
    with Session(engine) as sess:
        for uid in (6, 7, 8):
            _user(sess, uid, f"more{uid}@x.io", f"More {uid}")
        sess.commit()
    for uid in (6, 7, 8):
        _live_trial(engine, uid=uid)
    _, after = count()

    assert grant_queries == 1
    assert after == before
