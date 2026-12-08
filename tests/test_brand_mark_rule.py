"""Who may export without the TraxJourney mark (#713, U1, Decision 2).

``brand_mark_removable`` is true with billing off, or when the account has a
paid plan of its own whatever a trial adds. A trial alone does not count, and
an administrator's override to Free beats a live subscription. ``/me`` carries
the answer for every case.
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel

import models.db as db_module
import src.admin.storage as storage_mod
from api.deps import get_current_user
from api.router import app
from models.billing import PlanGrant, StoreSubscription, Subscription
from models.user import LocalUser, UserInfo
from src.billing.entitlements import brand_mark_removable
from src.billing.grants import TRIAL
from src.billing.plans import FREE, TIER_1, TIER_2, TIER_3

_DAY = 86_400.0


@pytest.fixture
def engine(monkeypatch, tmp_path):
    test_engine = db_module._make_engine(
        f"sqlite:///{(tmp_path / 'brand_mark.db').as_posix()}")
    db_module._configure_sqlite(test_engine)
    monkeypatch.setattr(db_module, "engine", test_engine)
    monkeypatch.setattr(storage_mod, "_DATA_DIR", str(tmp_path))
    storage_mod.refresh_storage_cache()
    SQLModel.metadata.create_all(test_engine)
    for var in ("BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY", "TRIAL_PLAN",
                "TRIAL_DAYS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("BILLING_ENABLED", "1")
    with Session(test_engine) as sess:
        local = LocalUser(username="a@x.io")
        sess.add(local)
        sess.commit()
        sess.refresh(local)
        sess.add(UserInfo(id=1, local_auth_id=local.id, email="a@x.io",
                          display_name="A"))
        sess.commit()
    yield test_engine
    app.dependency_overrides.clear()
    storage_mod.refresh_storage_cache()
    test_engine.dispose()


def _rule(engine) -> bool:
    with Session(engine) as sess:
        return brand_mark_removable(sess, 1)


def _me() -> dict:
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": "1", "email": "a@x.io", "auth_provider": "local"}
    res = TestClient(app).get("/api/billing/me")
    assert res.status_code == 200
    return res.json()


def _check(engine, expected: bool) -> None:
    """The rule and ``/me`` agree, and both say *expected*."""
    assert _rule(engine) is expected
    assert _me()["brand_mark_removable"] is expected


def _trial(engine, plan=TIER_2):
    now = time.time()
    with Session(engine) as sess:
        sess.add(PlanGrant(user_info_id=1, plan=plan, source=TRIAL,
                           starts_at=now - 4 * _DAY, ends_at=now + 10 * _DAY))
        sess.commit()


def _subscribe(engine, plan):
    with Session(engine) as sess:
        sess.add(StoreSubscription(
            user_info_id=1, store="stripe", external_id=f"sub_{plan}",
            customer_id="cus_1", plan=plan, status="active",
            current_period_end=time.time() + 30 * _DAY))
        sess.commit()


def _override(engine, plan):
    with Session(engine) as sess:
        sess.add(Subscription(user_info_id=1, admin_override_plan=plan))
        sess.commit()


def test_billing_off_may_remove_it(engine, monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "0")

    _check(engine, True)


@pytest.mark.parametrize("enforce", ["0", "1"])
def test_free_may_not_with_or_without_quota_enforcement(engine, monkeypatch, enforce):
    monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", enforce)

    _check(engine, False)


@pytest.mark.parametrize("plan", [TIER_1, TIER_2, TIER_3])
def test_each_paid_plan_may(engine, plan):
    _subscribe(engine, plan)

    _check(engine, True)


@pytest.mark.parametrize("plan", [TIER_1, TIER_2, TIER_3])
def test_an_admin_override_to_a_paid_plan_may(engine, plan):
    _override(engine, plan)

    _check(engine, True)


def test_a_live_trial_alone_may_not(engine):
    _trial(engine)

    _check(engine, False)


def test_tier_1_bought_during_a_tier_2_trial_may(engine):
    _trial(engine, TIER_2)
    _subscribe(engine, TIER_1)

    _check(engine, True)


@pytest.mark.parametrize("bought, trial", [(TIER_2, TIER_2), (TIER_3, TIER_2)])
def test_a_subscription_equal_to_or_above_the_trial_may(engine, bought, trial):
    _trial(engine, trial)
    _subscribe(engine, bought)

    _check(engine, True)


def test_an_override_to_free_over_a_live_subscription_may_not(engine):
    _subscribe(engine, TIER_2)
    _override(engine, FREE)

    _check(engine, False)
