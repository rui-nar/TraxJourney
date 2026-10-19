"""Provider webhook events → subscription state (issue #121).

Two layers, both without a network:

  * :func:`subscription_update_from_event` is pure — fed the payload shapes
    Stripe actually sends, including the 2025 change that moved
    ``current_period_end`` onto subscription items.
  * :func:`apply_update` is fed those results against a real (in-memory) DB, to
    pin down the at-least-once, out-of-order delivery guarantees.
"""
from __future__ import annotations

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from models.billing import StoreSubscription, Subscription
from models.user import UserInfo
from src.billing.entitlements import governing_row, store_rows
from src.billing.plans import FREE, TIER_1, TIER_2, TIER_3, price_lookup_key
from src.billing.subscriptions import (
    apply_schedule,
    apply_update,
    get_store_row,
    get_subscription,
    is_orphaned,
    set_admin_override,
)
from src.billing.webhook_events import (
    ScheduleUpdate,
    SubscriptionUpdate,
    plan_for_price,
    plan_for_price_object,
    schedule_update_from_event,
    subscription_update_from_event,
)


@pytest.fixture(autouse=True)
def _configured_prices(monkeypatch):
    """One Stripe price per paid tier, as a configured deployment has."""
    monkeypatch.setenv("STRIPE_PRICE_TIER_1", "price_t1")
    monkeypatch.setenv("STRIPE_PRICE_TIER_2", "price_t2")
    monkeypatch.setenv("STRIPE_PRICE_TIER_3", "price_t3")
    yield


# ── Payload builders (shaped like real Stripe events) ─────────────────────────

def _subscription_event(etype: str, *, event_id="evt_1", created=1000,
                        status="active", period_end=5000, cancel=False,
                        customer="cus_1", sub_id="sub_1", price="price_t2",
                        user_info_id=None, items_period=False) -> dict:
    item: dict = {"price": {"id": price}}
    if items_period:
        # Stripe 2025 API versions carry the period on the item, not the sub.
        item["current_period_end"] = period_end
    obj = {
        "id": sub_id,
        "customer": customer,
        "status": status,
        "cancel_at_period_end": cancel,
        "items": {"data": [item]},
    }
    if not items_period:
        obj["current_period_end"] = period_end
    if user_info_id is not None:
        obj["metadata"] = {"user_info_id": str(user_info_id)}
    return {"id": event_id, "type": etype, "created": created,
            "data": {"object": obj}}


def _checkout_event(*, event_id="evt_co", created=900, customer="cus_1",
                    sub_id="sub_1", user_info_id=1, mode="subscription",
                    plan=TIER_2) -> dict:
    metadata = {"user_info_id": str(user_info_id)}
    if plan is not None:
        metadata["plan"] = plan
    return {
        "id": event_id,
        "type": "checkout.session.completed",
        "created": created,
        "data": {"object": {
            "id": "cs_1",
            "mode": mode,
            "customer": customer,
            "subscription": sub_id,
            "client_reference_id": str(user_info_id),
            "metadata": metadata,
        }},
    }


# ── Pure mapping ──────────────────────────────────────────────────────────────

class TestEventMapping:
    def test_checkout_completed_grants_the_tier_that_was_bought(self):
        update = subscription_update_from_event(_checkout_event(user_info_id=42))
        assert update.plan == TIER_2
        assert update.status == "active"
        assert update.user_info_id == 42
        assert update.customer_id == "cus_1"
        assert update.subscription_id == "sub_1"

    def test_checkout_without_a_recorded_tier_falls_back_to_the_entry_one(self):
        """A session created before tiers existed, or by an older client: the
        subscription event that follows carries the real price and corrects it."""
        update = subscription_update_from_event(_checkout_event(plan=None))
        assert update.plan == TIER_1

    def test_checkout_with_an_unknown_tier_falls_back_to_the_entry_one(self):
        update = subscription_update_from_event(_checkout_event(plan="tier_9"))
        assert update.plan == TIER_1

    def test_one_off_payment_is_not_a_subscription(self):
        """A ``payment`` mode session would grant a plan that never renews."""
        assert subscription_update_from_event(_checkout_event(mode="payment")) is None

    def test_subscription_updated_carries_status_and_period(self):
        update = subscription_update_from_event(
            _subscription_event("customer.subscription.updated",
                                status="active", period_end=7777)
        )
        assert update.plan == TIER_2
        assert update.status == "active"
        assert update.current_period_end == 7777

    def test_period_end_read_from_items_when_absent_on_the_subscription(self):
        """Stripe moved this field onto items; both shapes must work."""
        update = subscription_update_from_event(
            _subscription_event("customer.subscription.updated",
                                period_end=8888, items_period=True)
        )
        assert update.current_period_end == 8888

    def test_deleted_drops_to_free(self):
        update = subscription_update_from_event(
            _subscription_event("customer.subscription.deleted", status="canceled")
        )
        assert update.plan == FREE
        assert update.status == "canceled"

    def test_cancel_at_period_end_is_carried_through(self):
        update = subscription_update_from_event(
            _subscription_event("customer.subscription.updated", cancel=True)
        )
        assert update.cancel_at_period_end is True

    def test_payment_failed_changes_nothing(self):
        """The subscription event that follows carries the real state; acting on
        the invoice alone would cut access off mid-retry-window."""
        event = {"id": "evt_f", "type": "invoice.payment_failed", "created": 1,
                 "data": {"object": {"customer": "cus_1", "subscription": "sub_1"}}}
        assert subscription_update_from_event(event) is None

    def test_unhandled_event_type_is_ignored(self):
        event = {"id": "evt_x", "type": "customer.created", "created": 1,
                 "data": {"object": {"id": "cus_1"}}}
        assert subscription_update_from_event(event) is None

    def test_expanded_customer_object_is_accepted(self):
        event = _subscription_event("customer.subscription.updated")
        event["data"]["object"]["customer"] = {"id": "cus_expanded"}
        assert subscription_update_from_event(event).customer_id == "cus_expanded"

    def test_empty_payload_does_not_raise(self):
        assert subscription_update_from_event({}) is None

    def test_subscription_without_price_is_free(self):
        event = _subscription_event("customer.subscription.updated")
        event["data"]["object"]["items"] = {"data": []}
        assert subscription_update_from_event(event).plan == FREE

    def test_legacy_plan_id_counts_as_a_price(self):
        """Old payloads carry the price under "plan"; it is still a paid line
        item, so it must not read as free."""
        event = _subscription_event("customer.subscription.updated")
        event["data"]["object"]["items"] = {"data": [{"plan": {"id": "price_t2"}}]}
        assert subscription_update_from_event(event).plan == TIER_2


class TestPlanForPrice:
    def test_each_configured_price_maps_to_its_tier(self):
        assert plan_for_price("price_t1") == TIER_1
        assert plan_for_price("price_t2") == TIER_2
        assert plan_for_price("price_t3") == TIER_3

    def test_no_price_is_free(self):
        assert plan_for_price("") == FREE

    def test_an_unrecognised_price_grants_the_entry_tier(self):
        """They are paying for something, so free is wrong; the top tier would
        turn a config typo into an invisible revenue leak."""
        assert plan_for_price("price_rotated_last_week") == TIER_1

    def test_an_unconfigured_deployment_grants_the_entry_tier(self, monkeypatch):
        for tier in ("TIER_1", "TIER_2", "TIER_3"):
            monkeypatch.delenv(f"STRIPE_PRICE_{tier}", raising=False)
        assert plan_for_price("price_t2") == TIER_1


class TestPlanForPriceObject:
    """Resolution prefers the handles we control over the account-scoped id.

    Order: lookup_key → metadata.plan → configured id → loud TIER_1 (issue #154).
    """

    def test_the_lookup_key_decides(self):
        price = {"id": "price_from_some_other_account",
                 "lookup_key": price_lookup_key(TIER_3)}
        assert plan_for_price_object(price) == TIER_3

    def test_a_price_id_from_another_account_still_resolves(self, monkeypatch):
        """The failure this change exists to remove: a sandbox key paired with
        another account's configured ids. Unwritable before, because the id was
        the only handle."""
        for tier in ("TIER_1", "TIER_2", "TIER_3"):
            monkeypatch.delenv(f"STRIPE_PRICE_{tier}", raising=False)
        price = {"id": "price_unknown_here", "lookup_key": price_lookup_key(TIER_2)}
        assert plan_for_price_object(price) == TIER_2

    def test_metadata_covers_a_renamed_lookup_key(self):
        price = {"id": "price_x", "lookup_key": "renamed_by_hand",
                 "metadata": {"plan": TIER_3}}
        assert plan_for_price_object(price) == TIER_3

    def test_falls_back_to_the_configured_id(self):
        """Prices that predate scripts/stripe_catalog.py carry neither handle."""
        assert plan_for_price_object({"id": "price_t2"}) == TIER_2

    def test_unknown_everything_grants_the_entry_tier(self):
        assert plan_for_price_object({"id": "price_mystery"}) == TIER_1

    def test_no_price_object_is_free(self):
        assert plan_for_price_object({}) == FREE

    def test_a_foreign_lookup_key_does_not_win(self):
        """Someone else's key must not silently map to one of our tiers."""
        price = {"id": "price_t3", "lookup_key": "acme_gold_monthly_usd"}
        assert plan_for_price_object(price) == TIER_3  # falls through to the id

    def test_metadata_naming_a_plan_we_do_not_sell_is_ignored(self):
        price = {"id": "price_t1", "metadata": {"plan": "tier_99"}}
        assert plan_for_price_object(price) == TIER_1


class TestEventUsesTheLookupKey:
    def test_a_subscription_event_resolves_by_lookup_key(self, monkeypatch):
        for tier in ("TIER_1", "TIER_2", "TIER_3"):
            monkeypatch.delenv(f"STRIPE_PRICE_{tier}", raising=False)
        event = _subscription_event("customer.subscription.updated")
        event["data"]["object"]["items"] = {"data": [{
            "price": {"id": "price_from_elsewhere",
                      "lookup_key": price_lookup_key(TIER_3)},
        }]}
        assert subscription_update_from_event(event).plan == TIER_3

    def test_the_legacy_plan_shape_still_works(self):
        """Pre-2018 payloads put the same fields under `plan`."""
        event = _subscription_event("customer.subscription.updated")
        event["data"]["object"]["items"] = {"data": [{
            "plan": {"id": "price_x", "lookup_key": price_lookup_key(TIER_2)},
        }]}
        assert subscription_update_from_event(event).plan == TIER_2


# ── Applying updates to stored state ──────────────────────────────────────────

@pytest.fixture
def sess():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(UserInfo(id=1, email="a@example.com", display_name="A"))
        session.commit()
        yield session


def _sub(sess, subscription_id="sub_1") -> StoreSubscription:
    """The Stripe row of one subscription, as committed (#482)."""
    sess.expire_all()
    return get_store_row(sess, "stripe", subscription_id)


def _update(**kw) -> SubscriptionUpdate:
    defaults = dict(
        event_id="evt_1", event_at=1000.0, customer_id="cus_1",
        subscription_id="sub_1", plan=TIER_2, status="active",
        current_period_end=5000.0, cancel_at_period_end=False, user_info_id=1,
    )
    defaults.update(kw)
    return SubscriptionUpdate(**defaults)


class TestApplyUpdate:
    def test_creates_the_row_on_first_event(self, sess):
        assert apply_update(sess, _update()) is True
        row = _sub(sess)
        assert row.plan == TIER_2
        assert row.status == "active"
        assert get_subscription(sess, 1).provider_customer_id == "cus_1"

    def test_replaying_the_same_event_is_a_no_op(self, sess):
        apply_update(sess, _update())
        assert apply_update(sess, _update()) is False

    def test_an_older_event_cannot_undo_a_newer_one(self, sess):
        """Stripe redelivers out of order; a stale 'canceled' must not land on
        top of an already-applied renewal."""
        apply_update(sess, _update(event_id="evt_new", event_at=2000.0))
        applied = apply_update(sess, _update(
            event_id="evt_old", event_at=1000.0, plan=FREE, status="canceled",
        ))
        assert applied is False
        assert _sub(sess).plan == TIER_2

    def test_a_newer_event_updates_the_row(self, sess):
        apply_update(sess, _update(event_id="evt_1", event_at=1000.0))
        apply_update(sess, _update(
            event_id="evt_2", event_at=2000.0, plan=FREE, status="canceled",
        ))
        assert _sub(sess).plan == FREE

    def test_events_are_matched_by_customer_id_when_our_id_is_absent(self, sess):
        apply_update(sess, _update())  # checkout event carries user_info_id
        applied = apply_update(sess, _update(
            event_id="evt_2", event_at=2000.0, user_info_id=None,
            status="past_due",
        ))
        assert applied is True
        assert _sub(sess).status == "past_due"

    def test_an_unattributable_event_is_ignored_not_an_error(self, sess):
        """A 2xx is still owed, or the provider retries forever."""
        assert apply_update(sess, _update(
            user_info_id=None, customer_id="cus_unknown"
        )) is False

    def test_checkout_without_a_period_keeps_the_known_period(self, sess):
        apply_update(sess, _update(event_id="evt_sub", event_at=1000.0,
                                   current_period_end=9999.0))
        apply_update(sess, _update(event_id="evt_co", event_at=1500.0,
                                   current_period_end=0.0))
        assert _sub(sess).current_period_end == 9999.0

    def test_a_webhook_does_not_clear_an_admin_comp(self, sess):
        set_admin_override(sess, 1, TIER_2)
        apply_update(sess, _update(plan=FREE, status="canceled"))
        assert get_subscription(sess, 1).admin_override_plan == TIER_2
        assert _sub(sess).plan == FREE  # provider state is still recorded faithfully


class TestDeletedAccounts:
    """The metadata id can outlive the account it names (issue #429).

    Deleting an account cancels its subscription, so Stripe's
    ``customer.subscription.deleted`` arrives after the account is gone. Ids
    are never reused, so "the account exists" is the whole test.
    """

    def test_an_event_for_a_deleted_account_creates_no_row(self, sess):
        assert apply_update(sess, _update(
            user_info_id=99, plan=FREE, status="canceled",
        )) is False
        assert sess.exec(select(Subscription)).all() == []

    def test_the_buyer_is_matched_whatever_the_clocks_say(self, sess):
        """No comparison with the account's creation time any more: a server
        clock running ahead of Stripe's must not disown a real first purchase."""
        user = sess.get(UserInfo, 1)
        event = _subscription_event("customer.subscription.created",
                                    created=int(user.created_at), user_info_id=1)
        # Stripe's clock an hour behind ours: the subscription looks older
        # than the account that bought it.
        event["data"]["object"]["created"] = int(user.created_at) - 3600
        assert apply_update(sess, subscription_update_from_event(event)) is True
        assert get_subscription(sess, 1).provider_customer_id == "cus_1"


class TestOneRowPerSubscription:
    """Each subscription has its own row (issue #429 review round 4; #482)."""

    def test_another_subscription_ending_leaves_a_live_one_alone(self, sess):
        """A paying user must not lose their plan because some other
        subscription of theirs ended. The ending is recorded on its own row."""
        apply_update(sess, _update(subscription_id="sub_a", status="active",
                                   plan=TIER_2))
        applied = apply_update(sess, _update(
            event_id="evt_2", event_at=2000.0, subscription_id="sub_b",
            status="canceled", plan=FREE,
        ))
        assert applied is True
        row = _sub(sess, "sub_a")
        assert (row.external_id, row.status, row.plan) == ("sub_a", "active", TIER_2)
        assert _sub(sess, "sub_b").status == "canceled"
        assert governing_row(store_rows(sess, 1)).external_id == "sub_a"

    def test_the_tracked_subscription_ending_is_recorded(self, sess):
        apply_update(sess, _update(subscription_id="sub_a", status="active"))
        assert apply_update(sess, _update(
            event_id="evt_2", event_at=2000.0, subscription_id="sub_a",
            status="canceled", plan=FREE,
        )) is True
        assert _sub(sess, "sub_a").status == "canceled"

    def test_a_new_live_subscription_takes_over(self, sess):
        """Buying again after cancelling, or a second subscription started
        from the dashboard: the live one is what decides the plan now."""
        apply_update(sess, _update(subscription_id="sub_a", status="canceled",
                                   plan=FREE))
        assert apply_update(sess, _update(
            event_id="evt_2", event_at=2000.0, subscription_id="sub_b",
            status="active", plan=TIER_3,
        )) is True
        row = governing_row(store_rows(sess, 1))
        assert (row.external_id, row.status, row.plan) == ("sub_b", "active", TIER_3)


class TestIsOrphaned:
    """A subscription that belongs to no account at all (issue #429)."""

    def test_a_deleted_account_whose_customer_no_one_holds(self, sess):
        assert is_orphaned(sess, _update(user_info_id=99, customer_id="cus_x"))

    def test_a_live_account_is_not(self, sess):
        assert not is_orphaned(sess, _update(user_info_id=1))

    def test_a_customer_another_account_holds_is_not(self, sess):
        apply_update(sess, _update(customer_id="cus_held"))
        assert not is_orphaned(sess, _update(user_info_id=99, customer_id="cus_held"))

    def test_an_event_naming_no_account_is_not(self, sess):
        """Without metadata there is nothing to say whose it was."""
        assert not is_orphaned(sess, _update(user_info_id=None, customer_id="cus_x"))


# ── Scheduled changes (issue #153) ────────────────────────────────────────────

def _schedule_event(etype="subscription_schedule.updated", *, event_id="evt_s",
                    created=1000, customer="cus_1", sub_id="sub_1",
                    phases=None) -> dict:
    """A schedule payload shaped like the one the portal's downgrade creates."""
    if phases is None:
        phases = [
            # Running now on the old price…
            {"start_date": 1000, "end_date": 5000,
             "items": [{"price": "price_t3"}]},
            # …switching to the new one when the paid period ends.
            {"start_date": 5000, "items": [{"price": "price_t1"}]},
        ]
    return {
        "id": event_id, "type": etype, "created": created,
        "data": {"object": {
            "id": "sub_sched_1", "customer": customer,
            "subscription": sub_id, "phases": phases,
        }},
    }


class TestScheduleMapping:
    def test_reads_the_tier_the_account_is_moving_to(self):
        update = schedule_update_from_event(_schedule_event(), now=2000)
        assert update.plan == TIER_1
        assert update.effective_at == 5000
        assert update.customer_id == "cus_1"
        assert update.subscription_id == "sub_1"

    def test_ignores_the_phase_already_running(self):
        """Reading the first phase would announce the tier they already have as
        the one that is coming."""
        update = schedule_update_from_event(_schedule_event(), now=2000)
        assert update.plan != TIER_3

    def test_a_schedule_whose_phases_have_all_started_is_not_pending(self):
        update = schedule_update_from_event(_schedule_event(), now=9000)
        assert update.plan == ""
        assert update.effective_at == 0.0

    def test_the_nearest_future_phase_wins(self):
        update = schedule_update_from_event(_schedule_event(phases=[
            {"start_date": 8000, "items": [{"price": "price_t3"}]},
            {"start_date": 5000, "items": [{"price": "price_t1"}]},
        ]), now=2000)
        assert update.plan == TIER_1

    def test_an_expanded_price_object_resolves_by_lookup_key(self):
        """Same rule as the subscription events: our handles beat account-scoped
        ids, so a payload from an unconfigured account still maps (#154)."""
        update = schedule_update_from_event(_schedule_event(phases=[
            {"start_date": 5000, "items": [
                {"price": {"id": "price_unknown",
                           "lookup_key": price_lookup_key(TIER_2)}}]},
        ]), now=2000)
        assert update.plan == TIER_2

    @pytest.mark.parametrize("etype", [
        "subscription_schedule.released",
        "subscription_schedule.canceled",
        "subscription_schedule.completed",
    ])
    def test_a_schedule_that_will_not_run_clears_the_pending_change(self, etype):
        update = schedule_update_from_event(_schedule_event(etype), now=2000)
        assert update.plan == ""

    def test_other_events_are_not_schedules(self):
        assert schedule_update_from_event(
            _subscription_event("customer.subscription.updated")) is None
        assert schedule_update_from_event(_checkout_event()) is None


def _schedule(**kw) -> ScheduleUpdate:
    defaults = dict(
        event_id="evt_s", event_at=1000.0, customer_id="cus_1",
        subscription_id="sub_1", plan=TIER_1, effective_at=5000.0,
    )
    defaults.update(kw)
    return ScheduleUpdate(**defaults)


class TestApplySchedule:
    def test_records_the_pending_change_without_touching_the_plan(self, sess):
        apply_update(sess, _update(plan=TIER_3))
        assert apply_schedule(sess, _schedule()) is True
        row = _sub(sess)
        assert row.pending_plan == TIER_1
        assert row.pending_plan_at == 5000.0
        # The point of "at the end of the period": they keep what they paid for.
        assert row.plan == TIER_3

    def test_an_unattributable_schedule_is_ignored_not_an_error(self, sess):
        assert apply_schedule(sess, _schedule(customer_id="cus_unknown")) is False

    def test_a_redelivery_changes_nothing(self, sess):
        apply_update(sess, _update(plan=TIER_3))
        apply_schedule(sess, _schedule())
        assert apply_schedule(sess, _schedule(event_id="evt_s2")) is False

    def test_a_schedule_for_another_subscription_is_ignored(self, sess):
        apply_update(sess, _update(plan=TIER_3, subscription_id="sub_1"))
        assert apply_schedule(sess, _schedule(subscription_id="sub_other")) is False
        assert _sub(sess).pending_plan == ""

    def test_cancelling_the_schedule_clears_what_was_pending(self, sess):
        apply_update(sess, _update(plan=TIER_3))
        apply_schedule(sess, _schedule())
        assert apply_schedule(sess, _schedule(plan="", effective_at=0.0)) is True
        row = _sub(sess)
        assert row.pending_plan == ""
        assert row.pending_plan_at == 0.0

    def test_the_change_landing_clears_the_promise(self, sess):
        """The scheduled phase runs and Stripe sends a subscription.updated with
        the new price — nothing is pending any more."""
        apply_update(sess, _update(plan=TIER_3))
        apply_schedule(sess, _schedule())
        apply_update(sess, _update(event_id="evt_2", event_at=6000.0, plan=TIER_1))
        row = _sub(sess)
        assert row.plan == TIER_1
        assert row.pending_plan == ""

    def test_buying_a_different_tier_supersedes_the_promise(self, sess):
        """A queued downgrade the account can no longer keep is worse than none."""
        apply_update(sess, _update(plan=TIER_3))
        apply_schedule(sess, _schedule())
        apply_update(sess, _update(event_id="evt_2", event_at=6000.0, plan=TIER_2))
        assert _sub(sess).pending_plan == ""

    def test_an_unrelated_update_leaves_the_promise_alone(self, sess):
        """A card retry does not cancel a scheduled downgrade."""
        apply_update(sess, _update(plan=TIER_3))
        apply_schedule(sess, _schedule())
        apply_update(sess, _update(event_id="evt_2", event_at=6000.0,
                                   plan=TIER_3, status="past_due"))
        assert _sub(sess).pending_plan == TIER_1


class TestAdminOverride:
    def test_set_and_clear(self, sess):
        set_admin_override(sess, 1, TIER_2)
        assert get_subscription(sess, 1).admin_override_plan == TIER_2
        set_admin_override(sess, 1, "")
        assert get_subscription(sess, 1).admin_override_plan == ""

    def test_creates_a_row_for_a_user_who_never_paid(self, sess):
        assert get_subscription(sess, 1) is None
        set_admin_override(sess, 1, TIER_2)
        assert isinstance(get_subscription(sess, 1), Subscription)


# ── The initial purchase and the checkout consent (issue #441) ───────────────

def _committed(sess) -> Subscription:
    """The row as committed. The webhook handler rolls its session back after
    ``apply_update``, so a change left uncommitted never happened."""
    sess.rollback()
    return get_subscription(sess, 1)


def _with(event: dict, **fields) -> dict:
    event["data"]["object"].update(fields)
    return event


class TestPurchaseFactsMapping:
    def test_an_active_subscription_reports_its_start_date(self):
        update = subscription_update_from_event(_with(
            _subscription_event("customer.subscription.created", created=1000),
            start_date=950))
        assert update.paid_since == 950

    def test_the_start_never_comes_from_the_event_time(self):
        """F6: an event's timestamp depends on which event arrives when; the
        window's day must not."""
        update = subscription_update_from_event(
            _subscription_event("customer.subscription.created", created=1000))
        assert update.paid_since == 0

    @pytest.mark.parametrize("status", ["trialing", "incomplete", "past_due",
                                        "canceled", "unpaid"])
    def test_a_subscription_not_paid_for_reports_nothing(self, status):
        update = subscription_update_from_event(_with(
            _subscription_event("customer.subscription.updated", status=status),
            start_date=950))
        assert update.paid_since == 0

    def test_a_deleted_subscription_reports_nothing(self):
        update = subscription_update_from_event(_with(
            _subscription_event("customer.subscription.deleted"), start_date=950))
        assert update.paid_since == 0

    @pytest.mark.parametrize("payment_status", ["paid", "no_payment_required", "unpaid"])
    def test_a_checkout_starts_nothing(self, payment_status):
        """F6: it carries no start date; its subscription's own event does."""
        update = subscription_update_from_event(_with(
            _checkout_event(created=900), payment_status=payment_status))
        assert update.paid_since == 0

    def test_the_consent_and_its_wording_are_read_off_the_checkout(self):
        event = _with(_checkout_event(created=900),
                      consent={"terms_of_service": "accepted", "promotions": None})
        event["data"]["object"]["metadata"]["terms_version"] = "2026-09-26"
        update = subscription_update_from_event(event)
        assert update.terms_accepted_at == 900
        assert update.terms_version == "2026-09-26"

    @pytest.mark.parametrize("consent", [None, {}, {"terms_of_service": None}])
    def test_no_consent_recorded_without_one(self, consent):
        update = subscription_update_from_event(_with(
            _checkout_event(created=900), consent=consent))
        assert update.terms_accepted_at == 0 and update.terms_version == ""


class TestContractStart:
    """The window runs from the start of the current contract (owner decision
    2026-09-26): a subscription that became paid while no other was in force.
    Renewals and plan changes keep the contract; a new subscription after the
    previous one ended starts a new one."""

    def test_the_first_paid_event_starts_a_contract(self, sess):
        apply_update(sess, _update(paid_since=950.0))
        row = _committed(sess)
        assert (row.contract_started_at, row.contract_subscription_id) == (950.0, "sub_1")

    def test_a_renewal_does_not_move_it(self, sess):
        apply_update(sess, _update(paid_since=950.0))
        apply_update(sess, _update(event_id="evt_2", event_at=3_000_000.0,
                                   current_period_end=6_000_000.0,
                                   paid_since=950.0 + 2_592_000))
        assert _committed(sess).contract_started_at == 950.0

    def test_a_plan_change_does_not_move_it(self, sess):
        apply_update(sess, _update(paid_since=950.0))
        apply_update(sess, _update(event_id="evt_2", event_at=2000.0,
                                   plan=TIER_3, paid_since=1900.0))
        row = _committed(sess)
        assert _sub(sess).plan == TIER_3
        assert row.contract_started_at == 950.0

    def test_a_new_subscription_after_the_last_ended_starts_a_new_contract(self, sess):
        apply_update(sess, _update(paid_since=950.0))
        apply_update(sess, _update(event_id="evt_2", event_at=2000.0,
                                   status="canceled", plan=FREE))
        apply_update(sess, _update(event_id="evt_3", event_at=9_000_000.0,
                                   subscription_id="sub_2",
                                   paid_since=9_000_000.0))
        row = _committed(sess)
        assert (row.contract_started_at, row.contract_subscription_id) == (
            9_000_000.0, "sub_2")

    def test_a_second_subscription_while_one_is_live_does_not(self, sess):
        apply_update(sess, _update(paid_since=950.0))
        apply_update(sess, _update(event_id="evt_2", event_at=2000.0,
                                   subscription_id="sub_2", paid_since=2000.0))
        row = _committed(sess)
        assert (row.contract_started_at, row.contract_subscription_id) == (950.0, "sub_1")

    @pytest.mark.parametrize("status", ["unpaid", "paused"])
    def test_an_unpaid_or_paused_one_counts_as_in_force(self, sess, status):
        """F5: aligned with the migration — they may still renew or bill."""
        apply_update(sess, _update(paid_since=950.0))
        apply_update(sess, _update(event_id="evt_2", event_at=2000.0, status=status))
        apply_update(sess, _update(event_id="evt_3", event_at=3000.0,
                                   subscription_id="sub_2", paid_since=3000.0))
        assert _committed(sess).contract_subscription_id == "sub_1"

    def test_the_provider_decides_when_it_is_asked(self, sess):
        """F5: two checkouts at once. sub_2 took the row over, so the row alone
        would let sub_2's next event start a contract; Stripe says sub_1 is
        still in force."""
        apply_update(sess, _update(paid_since=950.0))
        apply_update(sess, _update(event_id="evt_2", event_at=2000.0,
                                   subscription_id="sub_2", paid_since=2000.0),
                     others_in_force=True)
        apply_update(sess, _update(event_id="evt_3", event_at=3000.0,
                                   subscription_id="sub_2", paid_since=2000.0),
                     others_in_force=True)
        assert _committed(sess).contract_subscription_id == "sub_1"

    def test_a_subscription_is_judged_once_on_its_first_paid_event(self, sess):
        """F-G: sub_2 was bought while sub_1 ran, so it was not made the
        contract. When sub_1 ends and sub_2 renews, it still is not: a contract
        cannot start late."""
        apply_update(sess, _update(paid_since=950.0))
        apply_update(sess, _update(event_id="evt_2", event_at=2000.0,
                                   subscription_id="sub_2", paid_since=2000.0),
                     others_in_force=True)
        assert _committed(sess).contract_checked_subscription_id == "sub_2"
        apply_update(sess, _update(event_id="evt_4", event_at=4000.0,
                                   subscription_id="sub_2", paid_since=2000.0),
                     others_in_force=False)
        row = _committed(sess)
        assert (row.contract_subscription_id, row.contract_started_at) == ("sub_1", 950.0)

    def test_the_providers_all_clear_starts_one(self, sess):
        apply_update(sess, _update(paid_since=950.0))
        apply_update(sess, _update(event_id="evt_2", event_at=2000.0,
                                   subscription_id="sub_2", paid_since=2000.0),
                     others_in_force=False)
        assert _committed(sess).contract_subscription_id == "sub_2"

    def test_an_event_that_is_not_paid_starts_nothing(self, sess):
        apply_update(sess, _update(status="trialing"))
        assert _committed(sess).contract_started_at == 0

    def test_a_backfilled_contract_is_never_reopened_by_its_renewals(self, sess):
        sess.add(Subscription(user_info_id=1,
                              contract_subscription_id="sub_1",
                              contract_started_at=1.0))
        sess.add(StoreSubscription(user_info_id=1, store="stripe",
                                   external_id="sub_1", status="active"))
        sess.commit()
        apply_update(sess, _update(paid_since=1_780_000_000.0))
        assert _committed(sess).contract_started_at == 1.0

    def test_a_stale_event_does_not_start_a_contract(self, sess):
        """F5: the contract is recorded after the ordering guards."""
        apply_update(sess, _update(event_id="evt_2", event_at=2000.0,
                                   status="past_due"))
        apply_update(sess, _update(event_id="evt_1", event_at=1000.0,
                                   paid_since=950.0))
        row = _committed(sess)
        assert row.contract_started_at == 0
        assert _sub(sess).status == "past_due"


class TestContractWebhook:
    """F5 through the real handler: the provider is asked outside the lock."""

    def _post(self, monkeypatch, event, in_force, checked=""):
        from fastapi.testclient import TestClient
        import models.db as db_module
        from api.router import app
        from src.billing.gateway import set_gateway

        engine = create_engine("sqlite:///:memory:",
                               connect_args={"check_same_thread": False},
                               poolclass=StaticPool)
        monkeypatch.setattr(db_module, "engine", engine)
        SQLModel.metadata.create_all(engine)
        with Session(engine) as s:
            s.add(UserInfo(id=1, email="a@example.com", display_name="A"))
            s.add(Subscription(user_info_id=1,
                               provider_customer_id="cus_1",
                               contract_subscription_id="sub_1",
                               contract_started_at=950.0,
                               contract_checked_subscription_id=checked))
            s.add(StoreSubscription(user_info_id=1, store="stripe",
                                    external_id="sub_2", customer_id="cus_1",
                                    status="active"))
            s.commit()
        asked = []

        class Gateway:
            def parse_webhook(self, payload, signature):
                return event

            def subscriptions_in_force(self, customer_id):
                asked.append(customer_id)
                return in_force

        set_gateway(Gateway())
        try:
            res = TestClient(app).post("/api/billing/webhook", content=b"{}",
                                       headers={"stripe-signature": "x"})
        finally:
            set_gateway(None)
        with Session(engine) as s:
            row = s.exec(select(Subscription)).first()
        return res, asked, row

    def test_another_subscription_in_force_at_stripe_blocks_a_new_contract(
        self, monkeypatch
    ):
        event = _with(_subscription_event(
            "customer.subscription.updated", sub_id="sub_2", created=3000), start_date=2000)
        res, asked, row = self._post(monkeypatch, event, ["sub_1", "sub_2"])
        assert res.status_code == 200
        assert asked == ["cus_1"]
        assert row.contract_subscription_id == "sub_1"

    def test_none_other_in_force_starts_one(self, monkeypatch):
        event = _with(_subscription_event(
            "customer.subscription.updated", sub_id="sub_2", created=3000), start_date=2000)
        res, asked, row = self._post(monkeypatch, event, ["sub_2"])
        assert row.contract_subscription_id == "sub_2"
        assert row.contract_started_at == 2000

    def test_a_subscription_already_judged_does_not_ask(self, monkeypatch):
        """F-G: sub_2's first paid event was judged; its later ones are not."""
        event = _with(_subscription_event(
            "customer.subscription.updated", sub_id="sub_2", created=3000), start_date=2000)
        res, asked, row = self._post(monkeypatch, event, [], checked="sub_2")
        assert asked == []
        assert row.contract_subscription_id == "sub_1"

    def test_the_contracts_own_renewal_does_not_ask(self, monkeypatch):
        event = _with(_subscription_event(
            "customer.subscription.updated", sub_id="sub_1", created=3000), start_date=950)
        res, asked, row = self._post(monkeypatch, event, [])
        assert asked == []


class TestConsentIsKept:
    def test_recorded_from_the_checkout(self, sess):
        apply_update(sess, _update(terms_accepted_at=900.0, terms_version="v1"))
        row = _committed(sess)
        assert (row.terms_accepted_at, row.terms_version) == (900.0, "v1")

    def test_a_checkout_arriving_after_the_subscription_event_still_records_it(
        self, sess
    ):
        """The usual order: the checkout event lands after the subscription
        event it precedes, and the ordering guard drops it."""
        apply_update(sess, _update(event_id="evt_sub", event_at=1000.0))
        apply_update(sess, _update(event_id="evt_co", event_at=900.0,
                                   terms_accepted_at=900.0, terms_version="v1"))
        row = _committed(sess)
        assert (row.terms_accepted_at, row.terms_version) == (900.0, "v1")

    def test_an_older_consent_does_not_replace_a_newer_one(self, sess):
        apply_update(sess, _update(event_id="evt_a", event_at=5000.0,
                                   terms_accepted_at=5000.0, terms_version="v2"))
        apply_update(sess, _update(event_id="evt_b", event_at=6000.0,
                                   terms_accepted_at=900.0, terms_version="v1"))
        row = _committed(sess)
        assert (row.terms_accepted_at, row.terms_version) == (5000.0, "v2")


class TestReleasedSchedule:
    def test_a_released_schedule_clears_the_pending_change(self, sess):
        """U1R1-1: on ``released`` Stripe moves the id from ``subscription``
        (now null) to ``released_subscription``. Read only the first, the
        event named no subscription and the downgrade stayed promised."""
        apply_update(sess, _update(plan=TIER_3))
        apply_schedule(sess, _schedule())
        event = _schedule_event("subscription_schedule.released", event_id="evt_r")
        event["data"]["object"]["subscription"] = None
        event["data"]["object"]["released_subscription"] = "sub_1"

        update = schedule_update_from_event(event)

        assert update.subscription_id == "sub_1"
        assert apply_schedule(sess, update) is True
        row = _sub(sess)
        assert (row.pending_plan, row.pending_plan_at) == ("", 0.0)


class TestScheduleIdentity:
    """U1R2-1: a schedule event acts only on the pending change of its own
    schedule. Stripe delivers late and retries, so an event of an old
    schedule (A) can arrive after a newer one (B) was applied."""

    def _event(self, etype, schedule_id, *, event_id, phases=None):
        event = _schedule_event(etype, event_id=event_id, phases=phases)
        event["data"]["object"]["id"] = schedule_id
        if etype == "subscription_schedule.released":
            event["data"]["object"]["subscription"] = None
            event["data"]["object"]["released_subscription"] = "sub_1"
        return schedule_update_from_event(event, now=2000)

    def _b_pending(self, sess):
        apply_update(sess, _update(plan=TIER_3))
        assert apply_schedule(sess, self._event(
            "subscription_schedule.updated", "sched_A", event_id="evt_a1"))
        assert apply_schedule(sess, self._event(
            "subscription_schedule.released", "sched_A", event_id="evt_a2"))
        b_phases = [{"start_date": 1000, "end_date": 7000,
                     "items": [{"price": "price_t3"}]},
                    {"start_date": 7000, "items": [{"price": "price_t2"}]}]
        assert apply_schedule(sess, self._event(
            "subscription_schedule.created", "sched_B", event_id="evt_b1",
            phases=b_phases))
        row = _sub(sess)
        assert (row.pending_plan, row.pending_plan_at,
                row.pending_schedule_id) == (TIER_2, 7000.0, "sched_B")

    def test_the_schedule_id_is_read_off_the_event(self):
        assert self._event("subscription_schedule.updated", "sched_A",
                           event_id="e").schedule_id == "sched_A"

    def test_a_late_release_of_an_old_schedule_leaves_the_new_one(self, sess):
        self._b_pending(sess)
        assert apply_schedule(sess, self._event(
            "subscription_schedule.released", "sched_A", event_id="evt_a2")) is False
        assert _sub(sess).pending_plan == TIER_2

    def test_a_late_update_of_an_old_schedule_does_not_overwrite(self, sess):
        self._b_pending(sess)
        assert apply_schedule(sess, self._event(
            "subscription_schedule.updated", "sched_A", event_id="evt_a1")) is False
        row = _sub(sess)
        assert (row.pending_plan, row.pending_plan_at) == (TIER_2, 7000.0)

    def test_releasing_the_current_schedule_clears_it(self, sess):
        self._b_pending(sess)
        assert apply_schedule(sess, self._event(
            "subscription_schedule.released", "sched_B", event_id="evt_b2")) is True
        row = _sub(sess)
        assert (row.pending_plan, row.pending_schedule_id) == ("", "")

    def test_the_plan_moving_forgets_the_schedule(self, sess):
        self._b_pending(sess)
        apply_update(sess, _update(event_id="evt_2", event_at=8000.0, plan=TIER_2))
        row = _sub(sess)
        assert (row.pending_plan, row.pending_schedule_id) == ("", "")
