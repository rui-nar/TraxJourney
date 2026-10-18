"""One row per subscription (issue #482).

An account can hold two live Stripe subscriptions — two checkout tabs, or one
made in the dashboard. With one row per account, each event took that row
over, an ending one dropped the account to Free while the other still billed,
and the ordering guard compared events across subscriptions. These pin the
replacement: a ``store_subscription`` row per subscription, an ordering guard
per row, the plan read from the governing row, and a checkout that cannot
start a second subscription by accident.

Drives the real ``api.router.app`` against a file database (one connection
per session, as in production); the payment provider is a fake gateway.
"""
from __future__ import annotations

import logging
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

import models.db as db_module
import src.admin.storage as storage_mod
from api.deps import get_current_user
from api.router import app
from models.billing import StoreSubscription, Subscription
from models.user import LocalUser, UserInfo
from src.auth.account_deletion import delete_user_and_data
from src.billing.entitlements import duplicate, governing_row
from src.billing.gateway import set_gateway
from src.billing.plans import FREE, TIER_1, TIER_2, TIER_3
from src.billing.subscriptions import apply_schedule, apply_update, get_store_row
from src.billing.webhook_events import ScheduleUpdate, SubscriptionUpdate

NOW = 1_800_000_000.0
FUTURE = NOW + 30 * 86_400


class FakeGateway:
    """Records every call in order; hands out a new customer per creation."""

    def __init__(self):
        self.log: list[tuple] = []
        self.on_ensure_customer = None
        self._customers = iter(["cus_a", "cus_b", "cus_c"])

    def ensure_customer(self, user_info_id, email):
        self.log.append(("ensure_customer", user_info_id, email))
        if self.on_ensure_customer is not None:
            hook, self.on_ensure_customer = self.on_ensure_customer, None
            hook()
        return next(self._customers)

    def expire_open_checkouts(self, customer_id):
        self.log.append(("expire_open_checkouts", customer_id))
        return []

    def create_checkout_session(self, **kwargs):
        self.log.append(("create_checkout_session", kwargs["customer_id"]))
        return {"url": "https://pay.test/session",
                "customer_id": kwargs["customer_id"], "session_id": "cs_1"}

    def expire_checkout_session(self, session_id):
        self.log.append(("expire_checkout_session", session_id))

    def create_plan_change_session(self, **kwargs):
        self.log.append(("create_plan_change_session", kwargs["subscription_id"]))
        return {"url": "https://pay.test/change"}

    def cancel_all_for_customer(self, customer_id):
        self.log.append(("cancel_all_for_customer", customer_id))
        return []

    def cancel_subscription(self, subscription_id, customer_id=""):
        self.log.append(("cancel_subscription", subscription_id))

    def latest_subscription(self, customer_id):
        return None

    def calls(self, name):
        return [c[1:] for c in self.log if c[0] == name]


@pytest.fixture
def engine(monkeypatch, tmp_path):
    test_engine = db_module._make_engine(
        f"sqlite:///{(tmp_path / 'multi.db').as_posix()}")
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
        sess.commit()
    yield test_engine
    app.dependency_overrides.clear()
    set_gateway(None)
    test_engine.dispose()


@pytest.fixture
def gateway():
    gw = FakeGateway()
    set_gateway(gw)
    yield gw
    set_gateway(None)


def _client(uid=1) -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": str(uid), "email": "a@x.io", "auth_provider": "local"}
    return TestClient(app)


def _update(**kw) -> SubscriptionUpdate:
    defaults = dict(
        event_id="evt_1", event_at=1000.0, customer_id="cus_1",
        subscription_id="sub_a", plan=TIER_2, status="active",
        current_period_end=FUTURE, cancel_at_period_end=False, user_info_id=1,
    )
    defaults.update(kw)
    return SubscriptionUpdate(**defaults)


def _apply(engine, **kw) -> bool:
    with Session(engine) as sess:
        return apply_update(sess, _update(**kw))


def _row(engine, sub_id, store="stripe") -> StoreSubscription | None:
    with Session(engine) as sess:
        return get_store_row(sess, store, sub_id)


def _seed(engine, *, customer="", rows=()) -> None:
    """The account row with ``customer``, and one subscription row per dict."""
    with Session(engine) as sess:
        sess.add(Subscription(user_info_id=1, provider_customer_id=customer))
        for row in rows:
            sess.add(StoreSubscription(user_info_id=1, **{
                "store": "stripe", "customer_id": customer, **row}))
        sess.commit()


def _sub(**kw) -> StoreSubscription:
    """An unsaved row for the pure functions."""
    defaults = dict(user_info_id=1, store="stripe", external_id="sub_x",
                    plan=TIER_1, status="active", current_period_end=FUTURE,
                    updated_at=NOW)
    defaults.update(kw)
    return StoreSubscription(**defaults)


# ── Two subscriptions at once ────────────────────────────────────────────────

def test_cancelling_one_of_two_live_keeps_the_plan(engine):
    """Support refunds the duplicate: the account keeps the plan the other
    one still pays for."""
    _apply(engine, event_id="evt_a", subscription_id="sub_a")
    _apply(engine, event_id="evt_b", event_at=1100.0, subscription_id="sub_b")

    assert _apply(engine, event_id="evt_end", event_at=1200.0,
                  subscription_id="sub_b", plan=FREE, status="canceled")

    me = _client().get("/api/billing/me").json()
    assert me["plan"] == TIER_2
    assert me["status"] == "active"
    assert _row(engine, "sub_a").status == "active"
    assert _row(engine, "sub_b").status == "canceled"


def test_out_of_order_events_of_two_subscriptions_both_apply(engine):
    """The guard compares an event with its own subscription's row only: an
    older event of sub_b is not stale because sub_a spoke later."""
    assert _apply(engine, event_id="evt_a", event_at=2000.0, subscription_id="sub_a")
    assert _apply(engine, event_id="evt_b", event_at=1000.0, subscription_id="sub_b",
                  plan=TIER_3)

    assert (_row(engine, "sub_a").plan, _row(engine, "sub_b").plan) == (TIER_2, TIER_3)
    # Its own row's guard still holds: an older event of sub_a is dropped.
    assert not _apply(engine, event_id="evt_old", event_at=1500.0,
                      subscription_id="sub_a", status="canceled")
    assert _row(engine, "sub_a").status == "active"


def test_ending_event_of_other_subscription_changes_nothing_else(engine):
    _apply(engine, event_id="evt_a", subscription_id="sub_a", plan=TIER_3)
    with Session(engine) as sess:
        apply_schedule(sess, ScheduleUpdate(
            event_id="evt_s", event_at=1001.0, customer_id="cus_1",
            subscription_id="sub_a", plan=TIER_1, effective_at=FUTURE))
    before = _row(engine, "sub_a").model_dump()

    _apply(engine, event_id="evt_b", event_at=3000.0, subscription_id="sub_b",
           plan=FREE, status="canceled")

    assert _row(engine, "sub_a").model_dump() == before
    with Session(engine) as sess:
        assert sess.get(Subscription, 1).provider_customer_id == "cus_1"


# ── Checkout ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("store, code", [("stripe", None),
                                         ("app_store", "subscribed_elsewhere"),
                                         ("play", "subscribed_elsewhere")])
def test_checkout_refused_while_any_subscription_live(engine, gateway, store, code):
    """A live subscription in any store blocks a new one — not only the one
    deciding the plan: here a cancelled Tier 3 still in its period governs."""
    _seed(engine, customer="cus_1", rows=[
        dict(external_id="sub_old", plan=TIER_3, status="canceled",
             current_period_end=FUTURE * 2),
        dict(external_id="live_1", store=store, plan=TIER_1, status="active",
             customer_id="cus_1" if store == "stripe" else ""),
    ])

    res = _client().post("/api/billing/checkout", json={"plan": TIER_2})

    assert res.status_code == 409
    if code:
        assert (res.json()["code"], res.json()["store"]) == (code, store)
    else:
        assert "portal" in res.json()["detail"].lower()
    assert gateway.log == []


def test_checkout_expires_open_sessions_first(engine, gateway):
    _seed(engine, customer="cus_1")

    assert _client().post("/api/billing/checkout", json={}).status_code == 200

    assert gateway.log == [("expire_open_checkouts", "cus_1"),
                           ("create_checkout_session", "cus_1")]


def test_first_checkout_creates_customer_before_session(engine, gateway):
    assert _client().post("/api/billing/checkout", json={}).status_code == 200

    assert gateway.log == [("ensure_customer", 1, "a@x.io"),
                           ("expire_open_checkouts", "cus_a"),
                           ("create_checkout_session", "cus_a")]
    with Session(engine) as sess:
        assert sess.get(Subscription, 1).provider_customer_id == "cus_a"


def test_two_first_checkouts_share_one_customer(engine, gateway):
    """A second tab's checkout stores its customer (cus_a) while the first
    tab's is being created. The first tab gets another one back (cus_b — the
    fake ignores the idempotency key Stripe honours) and keeps the stored one:
    both pages name the same customer, and each expired that customer's open
    pages first."""
    second = {}

    def second_tab():
        second["res"] = _client().post("/api/billing/checkout", json={})

    gateway.on_ensure_customer = second_tab

    first = _client().post("/api/billing/checkout", json={})

    assert first.status_code == 200 and second["res"].status_code == 200
    assert gateway.calls("create_checkout_session") == [("cus_a",), ("cus_a",)]
    assert gateway.calls("expire_open_checkouts") == [("cus_a",), ("cus_a",)]
    with Session(engine) as sess:
        assert sess.get(Subscription, 1).provider_customer_id == "cus_a"


# ── /me ──────────────────────────────────────────────────────────────────────

def test_me_creates_account_row_and_token(engine, monkeypatch):
    first = _client().get("/api/billing/me").json()

    token = first["store_account_token"]
    assert str(uuid.UUID(token)) == token  # a UUID, with hyphens
    assert _client().get("/api/billing/me").json()["store_account_token"] == token
    with Session(engine) as sess:
        assert sess.get(Subscription, 1).store_account_token == token
    assert first["purchase_channels"] == ["stripe"]

    monkeypatch.setenv("BILLING_ENABLED", "0")
    off = _client().get("/api/billing/me").json()
    assert (off["store_account_token"], off["purchase_channels"]) == ("", [])


def test_me_portal_available_needs_customer_and_stripe_row(engine):
    _seed(engine, customer="cus_1")
    # A customer alone: an abandoned first checkout leaves one behind.
    assert _client().get("/api/billing/me").json()["portal_available"] is False

    with Session(engine) as sess:
        sess.add(StoreSubscription(user_info_id=1, store="stripe",
                                   external_id="sub_old", customer_id="cus_1",
                                   plan=FREE, status="canceled"))
        sess.commit()
    # An ended Stripe subscription still has invoices to show.
    assert _client().get("/api/billing/me").json()["portal_available"] is True

    with Session(engine) as sess:
        row = sess.get(Subscription, 1)
        row.provider_customer_id = ""
        sess.add(row)
        sess.commit()
    assert _client().get("/api/billing/me").json()["portal_available"] is False


def test_me_does_not_create_row_for_deleted_account(engine, caplog):
    with caplog.at_level(logging.WARNING):
        res = _client(uid=99).get("/api/billing/me")

    assert res.status_code == 200
    assert res.json()["store_account_token"] == ""
    with Session(engine) as sess:
        assert sess.exec(select(Subscription)).all() == []
    assert any("99" in r.getMessage() and "no billing row" in r.getMessage()
               for r in caplog.records)


def test_me_keeps_existing_fields_from_governing_row(engine):
    _seed(engine, customer="cus_1", rows=[
        dict(external_id="sub_low", plan=TIER_1, status="active",
             current_period_end=FUTURE + 1),
        dict(external_id="sub_high", plan=TIER_3, status="active",
             current_period_end=FUTURE, cancel_at_period_end=True,
             pending_plan=TIER_2, pending_plan_at=FUTURE - 10),
        dict(external_id="sub_gone", plan=TIER_2, status="canceled",
             current_period_end=1.0),
    ])

    me = _client().get("/api/billing/me").json()

    assert (me["plan"], me["status"], me["current_period_end"]) == (
        TIER_3, "active", FUTURE)
    assert me["cancel_at_period_end"] is True
    assert (me["pending_plan"], me["pending_plan_at"]) == (TIER_2, FUTURE - 10)
    assert me["store"] == "stripe"
    # Live or still granting, the governing one first; the ended one is not.
    assert [(s["plan"], s["status"]) for s in me["subscriptions"]] == [
        (TIER_3, "active"), (TIER_1, "active")]
    assert me["subscriptions"][0]["product_id"] == ""
    # sub_high will not renew, so only one subscription keeps charging.
    assert me["duplicate"] is False


def test_plans_carry_the_store_products(engine):
    plans = {p["id"]: p for p in TestClient(app).get("/api/billing/plans").json()}
    assert plans[FREE]["store_products"] == {}
    assert plans[TIER_2]["store_products"] == {
        "app_store": "traxjourney.tier_2.monthly", "play": "traxjourney.tier_2"}


def test_change_plan_is_refused_for_a_plan_sold_by_an_app_store(engine, gateway):
    _seed(engine, customer="cus_1", rows=[
        dict(external_id="txn_1", store="app_store", plan=TIER_2,
             status="active", customer_id="")])

    res = _client().post("/api/billing/change-plan", json={"plan": TIER_3})

    assert res.status_code == 409
    assert (res.json()["code"], res.json()["store"]) == ("managed_in_store", "app_store")
    assert gateway.log == []


# ── The governing row, and duplicates (pure) ─────────────────────────────────

def test_governing_row_prefers_highest_tier_then_latest_period():
    low = _sub(external_id="low", plan=TIER_1, current_period_end=FUTURE + 99)
    high = _sub(external_id="high", plan=TIER_3)
    assert governing_row([low, high], NOW) is high

    early = _sub(external_id="early", plan=TIER_2, current_period_end=FUTURE)
    late = _sub(external_id="late", plan=TIER_2, current_period_end=FUTURE + 1)
    assert governing_row([late, early], NOW) is late

    same_a = _sub(external_id="a", plan=TIER_2, updated_at=NOW - 5)
    same_b = _sub(external_id="b", plan=TIER_2, updated_at=NOW)
    assert governing_row([same_b, same_a], NOW) is same_b

    # Cancelled but inside its paid period still grants, and outranks.
    paid_up = _sub(external_id="paid", plan=TIER_3, status="canceled")
    assert governing_row([low, paid_up], NOW) is paid_up

    # Nothing grants: the most recently updated, so "canceled" can be shown.
    ended_old = _sub(external_id="o", status="canceled", current_period_end=1.0,
                     updated_at=NOW - 100)
    ended_new = _sub(external_id="n", status="canceled", current_period_end=1.0,
                     updated_at=NOW - 1)
    assert governing_row([ended_new, ended_old], NOW) is ended_new
    assert governing_row([], NOW) is None


def test_duplicate_counts_only_rows_that_will_renew():
    a = _sub(external_id="a")
    b = _sub(external_id="b", status="past_due")
    assert duplicate([a, b]) is True
    assert duplicate([a]) is False
    assert duplicate([a, _sub(external_id="c", cancel_at_period_end=True)]) is False
    assert duplicate([a, _sub(external_id="d", status="canceled")]) is False


def test_schedule_event_sets_pending_on_its_own_row(engine):
    _apply(engine, event_id="evt_a", subscription_id="sub_a", plan=TIER_3)
    _apply(engine, event_id="evt_b", event_at=1001.0, subscription_id="sub_b",
           plan=TIER_3)

    with Session(engine) as sess:
        assert apply_schedule(sess, ScheduleUpdate(
            event_id="evt_s", event_at=1002.0, customer_id="cus_1",
            subscription_id="sub_b", plan=TIER_1, effective_at=FUTURE))

    assert (_row(engine, "sub_b").pending_plan, _row(engine, "sub_b").plan) == (
        TIER_1, TIER_3)
    assert _row(engine, "sub_a").pending_plan == ""
    # It shares no ordering guard with the subscription's own events.
    assert _row(engine, "sub_b").last_event_id == "evt_b"


# ── Account deletion ─────────────────────────────────────────────────────────

def test_deletion_cancels_every_stripe_customer(engine, gateway):
    """An account that bought under an older customer holds it only on that
    subscription's row: both customers are settled. An App Store row is
    neither cancelled nor a reason to refuse (that is #581's)."""
    _seed(engine, customer="cus_1", rows=[
        dict(external_id="sub_a", plan=TIER_2, status="active"),
        dict(external_id="sub_old", plan=TIER_1, status="active",
             customer_id="cus_old"),
        dict(external_id="txn_1", store="app_store", plan=TIER_3,
             status="active", customer_id=""),
    ])

    with Session(engine) as sess:
        delete_user_and_data(sess, 1)

    assert sorted(gateway.calls("cancel_all_for_customer")) == [("cus_1",), ("cus_old",)]
    assert gateway.calls("cancel_subscription") == []
    with Session(engine) as sess:
        assert sess.get(UserInfo, 1) is None
        assert sess.exec(select(StoreSubscription)).all() == []
        assert sess.exec(select(Subscription)).all() == []


def test_change_plan_compares_with_the_subscription_being_changed(engine, gateway):
    """U1R1-2: an unpaid Tier 3 still inside its period decides the plan, but
    the subscription that can be changed is the live Tier 1. Asking for Tier 3
    moves that one, rather than answering "already on that plan"."""
    _seed(engine, customer="cus_1", rows=[
        dict(external_id="sub_unpaid", plan=TIER_3, status="unpaid",
             current_period_end=FUTURE * 2),
        dict(external_id="sub_live", plan=TIER_1, status="active"),
    ])

    res = _client().post("/api/billing/change-plan", json={"plan": TIER_3})

    assert res.status_code == 200, res.text
    assert gateway.calls("create_plan_change_session") == [("sub_live",)]
