"""`/me` lists in-force subscriptions that grant nothing (I1-3).

An ``unpaid`` (failed payment past grace) or ``paused`` (a Play pause)
subscription grants no plan, but the store still holds it and would refuse a
second purchase. ``/me.subscriptions`` carries it, with its status, so the
client offers to manage it instead of selling again. Nothing else in ``/me``
moves: it is not live, so it neither governs nor counts as a duplicate.

Drives the real ``api.router.app`` against a file database.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel

import models.db as db_module
import src.admin.storage as storage_mod
from api.deps import get_current_user
from api.router import app
from models.billing import StoreSubscription, Subscription
from models.user import LocalUser, UserInfo
from src.billing.plans import TIER_1, TIER_2, TIER_3

FUTURE = 1_800_000_000.0 + 30 * 86_400
PAST = 1_000_000.0


@pytest.fixture
def engine(monkeypatch, tmp_path):
    test_engine = db_module._make_engine(
        f"sqlite:///{(tmp_path / 'in_force.db').as_posix()}")
    db_module._configure_sqlite(test_engine)
    monkeypatch.setattr(db_module, "engine", test_engine)
    monkeypatch.setattr(storage_mod, "_DATA_DIR", str(tmp_path))
    SQLModel.metadata.create_all(test_engine)
    for var in ("BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("BILLING_ENABLED", "1")
    with Session(test_engine) as sess:
        local = LocalUser(username="a@x.io")
        sess.add(local)
        sess.commit()
        sess.refresh(local)
        sess.add(UserInfo(id=1, local_auth_id=local.id, email="a@x.io",
                          display_name="A"))
        sess.add(Subscription(user_info_id=1, provider_customer_id="cus_1"))
        sess.commit()
    yield test_engine
    app.dependency_overrides.clear()
    test_engine.dispose()


def _me() -> dict:
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": "1", "email": "a@x.io", "auth_provider": "local"}
    return TestClient(app).get("/api/billing/me").json()


def _add(engine, **row) -> None:
    with Session(engine) as sess:
        sess.add(StoreSubscription(user_info_id=1, **row))
        sess.commit()


def _stripe_active(engine) -> None:
    _add(engine, store="stripe", external_id="sub_a", customer_id="cus_1",
         plan=TIER_1, status="active", current_period_end=FUTURE,
         updated_at=10.0)


def _play(engine, token, plan, status, updated_at) -> None:
    # Period over: nothing about the row grants a plan any more.
    _add(engine, store="play", external_id=token, product_id=f"prod_{plan}",
         plan=plan, status=status, current_period_end=PAST,
         updated_at=updated_at)


def test_unpaid_and_paused_play_rows_are_listed_with_their_status(engine):
    _stripe_active(engine)
    _play(engine, "tok_unpaid", TIER_2, "unpaid", 20.0)
    _play(engine, "tok_paused", TIER_3, "paused", 30.0)

    subs = _me()["subscriptions"]

    # The governing one first, then the most recently updated.
    assert [(s["store"], s["plan"], s["status"]) for s in subs] == [
        ("stripe", TIER_1, "active"),
        ("play", TIER_3, "paused"),
        ("play", TIER_2, "unpaid"),
    ]
    assert subs[1]["product_id"] == f"prod_{TIER_3}"


def test_in_force_rows_change_nothing_else_in_me(engine):
    _stripe_active(engine)
    before = _me()

    _play(engine, "tok_unpaid", TIER_2, "unpaid", 20.0)
    _play(engine, "tok_paused", TIER_3, "paused", 30.0)
    after = _me()

    assert len(after["subscriptions"]) == 3
    # Neither renews as a live subscription, so the account is not paying twice.
    assert after["duplicate"] is False
    assert (after["plan"], after["status"], after["store"]) == (
        TIER_1, "active", "stripe")
    strip = lambda me: {k: v for k, v in me.items() if k != "subscriptions"}
    assert strip(after) == strip(before)


def test_an_ended_row_is_still_not_listed(engine):
    _stripe_active(engine)
    _play(engine, "tok_gone", TIER_2, "canceled", 20.0)
    _play(engine, "tok_paused", TIER_3, "paused", 30.0)

    subs = _me()["subscriptions"]

    assert [(s["store"], s["status"]) for s in subs] == [
        ("stripe", "active"), ("play", "paused")]
