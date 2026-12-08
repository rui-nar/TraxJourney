"""Expiring plan grants, the plan in force, and over-plan reasons (#718, U1).

A grant (the trial) only ever raises the plan: the plan in force is the
stronger of what the account pays for and its grants in force, an admin
override still wins outright, and billing off is still the top plan.
"""
from __future__ import annotations

import itertools

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import api.memories as mem_mod
import models.db as db_module
from api.deps import get_current_user
from api.router import app
from models.billing import PlanGrant, StoreSubscription, Subscription, UserUsage
from models.project_db import DBProject
from models.user import UserInfo
from src.billing import over_plan
from src.billing.entitlements import plan_for, plan_state, resolve_plan
from src.billing.grants import TRIAL, live_grants, stronger, trial_config, trial_row
from src.billing.over_plan import Reason
from src.billing.plans import FREE, TIER_1, TIER_2, TIER_3, TOP_PLAN

_MB = 1024 * 1024
#: The trial's window in these tests, unix seconds.
_START = 1_000_000.0
_END = _START + 14 * 86400
_IN = _START + 3600


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "TRIAL_PLAN", "TRIAL_DAYS",
                "FREE_MAX_PROJECTS", "FREE_MAX_STORAGE_MB", "FREE_MAX_TRIP_DAYS",
                "TIER_1_MAX_PROJECTS", "TIER_2_MAX_PROJECTS"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def engine(monkeypatch):
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", test_engine)
    SQLModel.metadata.create_all(test_engine)
    with Session(test_engine) as sess:
        sess.add(UserInfo(id=1, email="owner@example.com", display_name="Owner"))
        sess.commit()
    return test_engine


@pytest.fixture
def billing(monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "1")


def _trial(engine, plan=TIER_2, start=_START, end=_END, user_id=1):
    with Session(engine) as sess:
        sess.add(PlanGrant(user_info_id=user_id, plan=plan, source=TRIAL,
                           starts_at=start, ends_at=end))
        sess.commit()


def _subscribe(engine, plan, status="active", period_end=9e9, user_id=1):
    with Session(engine) as sess:
        sess.add(StoreSubscription(user_info_id=user_id, store="stripe",
                                   external_id=f"sub_{plan}_{status}", plan=plan,
                                   status=status, current_period_end=period_end))
        sess.commit()


def _override(engine, plan, user_id=1):
    with Session(engine) as sess:
        sess.add(Subscription(user_info_id=user_id, admin_override_plan=plan))
        sess.commit()


def _state(engine, now=_IN, user_id=1):
    with Session(engine) as sess:
        return plan_state(sess, user_id, now)


# ── No grant: nothing changes ────────────────────────────────────────────────

class TestNoGrant:
    def test_no_rows_is_free(self, engine, billing):
        state = _state(engine)
        assert (state.plan, state.from_trial, state.subscribed_plan,
                state.subscribed) == (FREE, False, FREE, False)

    def test_active_subscription(self, engine, billing):
        _subscribe(engine, TIER_1)
        state = _state(engine)
        assert (state.plan, state.from_trial, state.subscribed_plan,
                state.subscribed) == (TIER_1, False, TIER_1, True)

    def test_canceled_inside_its_paid_period(self, engine, billing):
        _subscribe(engine, TIER_1, status="canceled", period_end=_IN + 10)
        state = _state(engine)
        assert (state.plan, state.subscribed_plan, state.subscribed) == (
            TIER_1, TIER_1, False)

    def test_canceled_past_its_paid_period(self, engine, billing):
        _subscribe(engine, TIER_1, status="canceled", period_end=_IN - 10)
        state = _state(engine)
        assert (state.plan, state.subscribed_plan, state.subscribed) == (
            FREE, FREE, False)

    def test_override(self, engine, billing):
        _override(engine, TIER_3)
        assert _state(engine).plan == TIER_3

    def test_billing_off(self, engine):
        assert _state(engine).plan == TOP_PLAN

    def test_plan_for_is_the_state_plan(self, engine, billing):
        _subscribe(engine, TIER_1)
        with Session(engine) as sess:
            assert plan_for(sess, 1, _IN) == TIER_1


# ── A grant in force ─────────────────────────────────────────────────────────

class TestTrial:
    def test_trial_alone_grants_its_plan(self, engine, billing):
        _trial(engine)
        state = _state(engine)
        assert (state.plan, state.from_trial, state.subscribed_plan,
                state.subscribed) == (TIER_2, True, FREE, False)
        with Session(engine) as sess:
            assert plan_for(sess, 1, _IN) == TIER_2

    def test_trial_weaker_than_the_paid_plan(self, engine, billing):
        _trial(engine, plan=TIER_2)
        _subscribe(engine, TIER_3)
        state = _state(engine)
        assert (state.plan, state.from_trial, state.subscribed) == (
            TIER_3, False, True)

    def test_trial_equal_to_the_paid_plan_is_not_from_the_trial(self, engine, billing):
        _trial(engine, plan=TIER_2)
        _subscribe(engine, TIER_2)
        state = _state(engine)
        assert (state.plan, state.from_trial) == (TIER_2, False)

    @pytest.mark.parametrize("now, plan, from_trial", [
        (_START - 1, TIER_1, False),   # before it starts
        (_START, TIER_2, True),        # its first instant
        (_END - 1, TIER_2, True),      # its last second
        (_END, TIER_1, False),         # ends_at itself is past it
        (_END + 86400, TIER_1, False),
    ])
    def test_trial_stronger_than_the_paid_plan_until_it_ends(
            self, engine, billing, now, plan, from_trial):
        _trial(engine, plan=TIER_2)
        _subscribe(engine, TIER_1)
        state = _state(engine, now=now)
        assert (state.plan, state.from_trial, state.subscribed_plan,
                state.subscribed) == (plan, from_trial, TIER_1, True)

    def test_ended_trial_alone_is_free(self, engine, billing):
        _trial(engine)
        state = _state(engine, now=_END)
        assert (state.plan, state.from_trial) == (FREE, False)

    def test_override_wins_over_a_stronger_trial(self, engine, billing):
        _trial(engine, plan=TIER_3)
        _override(engine, TIER_1)
        state = _state(engine)
        assert (state.plan, state.from_trial) == (TIER_1, False)

    def test_override_with_a_trial_and_a_subscription(self, engine, billing):
        _trial(engine, plan=TIER_2)
        _subscribe(engine, TIER_1)
        _override(engine, TIER_3)
        state = _state(engine)
        assert (state.plan, state.from_trial, state.subscribed_plan,
                state.subscribed) == (TIER_3, False, TIER_1, True)

    def test_billing_off_is_the_top_plan_with_a_grant(self, engine):
        _trial(engine, plan=TIER_1)
        state = _state(engine)
        assert (state.plan, state.from_trial) == (TOP_PLAN, False)
        with Session(engine) as sess:
            assert plan_for(sess, 1, _IN) == TOP_PLAN

    def test_another_accounts_trial_does_not_count(self, engine, billing):
        with Session(engine) as sess:
            sess.add(UserInfo(id=2, email="b@example.com", display_name="B"))
            sess.commit()
        _trial(engine, user_id=2)
        assert _state(engine).plan == FREE

    def test_a_grant_of_free_or_an_unknown_plan_grants_nothing(self, engine, billing):
        _trial(engine, plan="platinum")
        _subscribe(engine, TIER_1)
        assert _state(engine).plan == TIER_1


class TestGrantRows:
    def test_live_grants_and_trial_row(self, engine):
        _trial(engine)
        with Session(engine) as sess:
            assert [g.plan for g in live_grants(sess, 1, _IN)] == [TIER_2]
            assert live_grants(sess, 1, _END) == []
            assert live_grants(sess, 1, _START - 1) == []
            assert trial_row(sess, 1).ends_at == _END
            assert trial_row(sess, 2) is None

    def test_a_second_trial_for_the_same_account_is_refused(self, engine):
        _trial(engine)
        with pytest.raises(IntegrityError):
            _trial(engine, plan=TIER_1, start=_END, end=_END + 86400)

    def test_another_source_is_allowed_beside_the_trial(self, engine):
        _trial(engine)
        with Session(engine) as sess:
            sess.add(PlanGrant(user_info_id=1, plan=TIER_1, source="referral",
                               starts_at=_START, ends_at=_END))
            sess.commit()


# ── Pure rules ───────────────────────────────────────────────────────────────

class TestStronger:
    @pytest.mark.parametrize("a, b, expected", [
        (FREE, TIER_1, TIER_1),
        (TIER_2, TIER_1, TIER_2),
        (TIER_3, TIER_3, TIER_3),
        ("unknown", TIER_1, TIER_1),
        (TIER_1, "unknown", TIER_1),
        (FREE, "unknown", FREE),     # a tie keeps the first
    ])
    def test_stronger(self, a, b, expected):
        assert stronger(a, b) == expected


class _G:
    def __init__(self, plan, source=TRIAL):
        self.plan, self.source = plan, source


class TestResolvePlan:
    def test_override_wins(self):
        assert resolve_plan(TIER_1, TIER_2, [_G(TIER_3)]) == (TIER_1, False)

    def test_no_grant(self):
        assert resolve_plan("", TIER_1, []) == (TIER_1, False)

    def test_stronger_trial(self):
        assert resolve_plan("", FREE, [_G(TIER_2)]) == (TIER_2, True)

    def test_stronger_grant_of_another_source_is_not_the_trial(self):
        assert resolve_plan("", FREE, [_G(TIER_2, "referral")]) == (TIER_2, False)

    def test_the_strongest_grant_decides(self):
        assert resolve_plan("", FREE, [_G(TIER_2), _G(TIER_1, "referral")]) == (
            TIER_2, True)
        assert resolve_plan("", FREE, [_G(TIER_1), _G(TIER_3, "referral")]) == (
            TIER_3, False)


class TestTrialConfig:
    def test_unset_is_tier_2_for_14_days(self):
        assert trial_config() == (TIER_2, 14)

    def test_configured(self, monkeypatch):
        monkeypatch.setenv("TRIAL_PLAN", TIER_1)
        monkeypatch.setenv("TRIAL_DAYS", "30")
        assert trial_config() == (TIER_1, 30)

    @pytest.mark.parametrize("days", ["0", "-3", "abc", "1.5"])
    def test_days_that_turn_trials_off(self, monkeypatch, days):
        monkeypatch.setenv("TRIAL_DAYS", days)
        assert trial_config() is None

    @pytest.mark.parametrize("plan", [FREE, "platinum"])
    def test_plans_that_turn_trials_off(self, monkeypatch, plan):
        monkeypatch.setenv("TRIAL_PLAN", plan)
        assert trial_config() is None


# ── The 402 says whether the account is subscribed ───────────────────────────

@pytest.fixture
def client(engine, monkeypatch, tmp_path):
    monkeypatch.setattr(mem_mod, "_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BILLING_ENABLED", "1")
    monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": "1", "email": "owner@example.com"
    }
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


_names = itertools.count(1)


def _projects(engine, n, first=None, last=None, user_id=1):
    ids = []
    with Session(engine) as sess:
        for _ in range(n):
            row = DBProject(user_info_id=user_id, name=f"Trip {next(_names)}",
                            trip_start=first, trip_end=last)
            sess.add(row)
            sess.commit()
            ids.append(row.id)
    return ids


class TestQuotaBody:
    def test_trial_only_account_is_not_subscribed(self, engine, client):
        _trial(engine, start=0.0, end=9e9)
        _projects(engine, 10)  # Tier 2's limit
        res = client.post("/api/projects/", json={"name": "One more"})
        assert res.status_code == 402
        body = res.json()
        assert (body["plan"], body["limit"], body["subscribed"]) == (TIER_2, 10, False)

    def test_tier_1_subscriber_on_a_tier_2_trial_is_subscribed(self, engine, client):
        _trial(engine, start=0.0, end=9e9)
        _subscribe(engine, TIER_1)
        _projects(engine, 10)
        res = client.post("/api/projects/", json={"name": "One more"})
        assert res.status_code == 402
        body = res.json()
        assert (body["plan"], body["limit"], body["subscribed"]) == (TIER_2, 10, True)


# ── Over-plan reasons ────────────────────────────────────────────────────────

def _usage(engine, used, user_id=1):
    with Session(engine) as sess:
        sess.add(UserUsage(user_info_id=user_id, storage_bytes=used))
        sess.commit()


def _reasons(engine, project_id=None, plan=FREE, now=_IN):
    with Session(engine) as sess:
        return over_plan.reasons(sess, 1, project_id=project_id, plan=plan, now=now)


# Free: 1 trip, 500 MB, 10 days per trip. 2026-01-01..2026-01-10 is 10 days.
_TEN = ("2026-01-01", "2026-01-10")
_ELEVEN = ("2026-01-01", "2026-01-11")
_FIFTEEN = ("2026-02-01", "2026-02-15")


class TestOverPlanReasons:
    def test_inside_the_plan(self, engine):
        _projects(engine, 1, first="2026-01-01", last="2026-01-05")
        _usage(engine, 100 * _MB)
        assert _reasons(engine) == []

    def test_exactly_on_every_limit_is_inside(self, engine):
        [pid] = _projects(engine, 1, *_TEN)
        _usage(engine, 500 * _MB)
        assert _reasons(engine) == []
        assert _reasons(engine, project_id=pid) == []

    def test_no_trip_and_no_usage(self, engine):
        assert _reasons(engine) == []

    def test_over_trips_alone(self, engine):
        _projects(engine, 2)
        assert _reasons(engine) == [Reason("projects", 1, 2)]

    def test_over_storage_alone(self, engine):
        _usage(engine, 500 * _MB + 1)
        assert _reasons(engine) == [Reason("storage", 500 * _MB, 500 * _MB + 1)]

    def test_over_trip_days_alone(self, engine):
        _projects(engine, 1, *_ELEVEN)
        assert _reasons(engine) == [Reason("trip_days", 10, 11)]

    def test_over_all_three_in_order(self, engine):
        _projects(engine, 1, *_ELEVEN)
        _projects(engine, 1, *_TEN)
        _usage(engine, 600 * _MB)
        assert _reasons(engine) == [
            Reason("projects", 1, 2),
            Reason("storage", 500 * _MB, 600 * _MB),
            Reason("trip_days", 10, 11),
        ]

    def test_without_project_id_the_longest_trip_is_reported(self, engine):
        _projects(engine, 1, *_ELEVEN)
        _projects(engine, 1, *_FIFTEEN)
        _projects(engine, 1, *_TEN)
        assert _reasons(engine)[-1] == Reason("trip_days", 10, 15)

    def test_with_project_id_only_that_trip_counts(self, engine):
        [long_id] = _projects(engine, 1, *_ELEVEN)
        [short_id] = _projects(engine, 1, *_TEN)
        assert _reasons(engine, project_id=short_id) == [Reason("projects", 1, 2)]
        assert _reasons(engine, project_id=long_id) == [
            Reason("projects", 1, 2), Reason("trip_days", 10, 11)]

    def test_explicit_plan(self, engine):
        _projects(engine, 2, *_ELEVEN)
        _usage(engine, 600 * _MB)
        assert _reasons(engine, plan=TIER_2) == []
        assert _reasons(engine, plan=TIER_1) == []
        assert [r.resource for r in _reasons(engine, plan=FREE)] == [
            "projects", "storage", "trip_days"]

    def test_unlimited_limits_are_never_over(self, engine):
        _projects(engine, 12, "2020-01-01", "2026-01-01")
        _usage(engine, 10 * _MB)
        assert _reasons(engine, plan=TIER_3) == []

    def test_default_plan_is_the_plan_in_force(self, engine, billing):
        _projects(engine, 2)
        _trial(engine)
        with Session(engine) as sess:
            assert over_plan.reasons(sess, 1, now=_IN) == []
            assert over_plan.reasons(sess, 1, now=_END) == [Reason("projects", 1, 2)]
