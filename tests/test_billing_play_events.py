"""Google Play data → stored subscription state (#581, D4).

Pure: fixtures in, ``PlayPurchase`` / ``PlayNotification`` out. One test per
row of D4's Play column, plus the linked token of an upgrade, a license
tester's purchase, and another app's notification.
"""
from __future__ import annotations

import base64
import json
import logging
from pathlib import Path

import pytest

from src.billing.play_events import (
    notification_from_push,
    purchase_from_resource,
)
from src.billing.plans import TIER_1, TIER_2, TIER_3

FIXTURES = Path(__file__).parent / "fixtures" / "play"
NOW = 1_800_000_000.0          # 2027-01-15T08:00:00Z
FUTURE = 1_802_678_400.123     # 2027-02-15T08:00:00.123Z
PAST = 1_799_568_000.0         # 2027-01-10T08:00:00Z
PACKAGE = "com.traxjourney.app"
TOKEN = "purchase-token-abcdefgh"


def _resource(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def _state(name: str, revoked_at: float = 0.0):
    return purchase_from_resource(_resource(name), TOKEN, NOW, revoked_at)


def _push(name: str) -> dict:
    data = (FIXTURES / f"rtdn_{name}.json").read_bytes()
    return {"message": {"data": base64.b64encode(data).decode(),
                        "messageId": "136969346945"},
            "subscription": "projects/p/subscriptions/play-rtdn"}


# ── D4, Play column ───────────────────────────────────────────────────────────

def test_active():
    p = _state("active")
    s = p.state
    assert (s.store, s.external_id) == ("play", TOKEN)
    assert (s.plan, s.status, s.cancel_at_period_end) == (TIER_2, "active", False)
    assert s.current_period_end == pytest.approx(FUTURE)
    assert s.product_id == "traxjourney.tier_2"
    assert s.environment == "production"
    assert s.customer_id == ""
    assert s.event_at == NOW and s.event_id == ""
    assert p.account_token == "6f1c2b9e-4d3a-4c55-9e1f-0a2b3c4d5e6f"
    assert p.ack_pending is False
    assert p.linked is None


def test_canceled_with_expiry_in_the_future_is_active_until_then():
    s = _state("canceled_future").state
    assert (s.status, s.cancel_at_period_end) == ("active", True)
    assert s.current_period_end == pytest.approx(FUTURE)


def test_in_grace_period_is_past_due_until_expiry():
    s = _state("in_grace_period").state
    assert s.status == "past_due"
    assert s.current_period_end == pytest.approx(FUTURE)


def test_on_hold_is_unpaid_and_grants_no_longer():
    s = _state("on_hold").state
    assert s.status == "unpaid"
    assert s.current_period_end <= NOW


def test_paused_grants_no_longer():
    s = _state("paused").state
    assert s.status == "paused"
    assert s.current_period_end <= NOW


def test_expired_is_canceled_with_the_period_past():
    s = _state("expired").state
    assert s.status == "canceled"
    assert s.current_period_end == PAST


def test_canceled_with_expiry_past_is_canceled():
    s = _state("canceled_past").state
    assert s.status == "canceled"
    assert s.current_period_end == PAST


def test_revoked_ends_at_the_revocation():
    # Expired after SUBSCRIPTION_REVOKED: the expiry still reads a month away,
    # and the plan must end at the revocation, not then.
    revoked_at = NOW - 3600
    s = _state("revoked", revoked_at=revoked_at).state
    assert s.status == "canceled"
    assert s.current_period_end == revoked_at


def test_expired_with_expiry_in_the_future_grants_nothing_from_the_read():
    s = _state("revoked").state  # no notification to say when
    assert s.status == "canceled"
    assert s.current_period_end == NOW


def test_pending_is_incomplete_and_grants_nothing():
    p = _state("pending")
    assert p.state.status == "incomplete"
    assert p.state.current_period_end <= NOW
    assert p.ack_pending is True


def test_pending_purchase_canceled_is_incomplete_expired():
    s = _state("pending_purchase_canceled").state
    assert s.status == "incomplete_expired"
    assert s.current_period_end <= NOW


def test_unknown_state_is_logged_and_not_applied(caplog):
    with caplog.at_level(logging.WARNING):
        p = _state("unknown_state")
    assert p.state is None
    assert "SUBSCRIPTION_STATE_SOMETHING_NEW" in caplog.text
    assert TOKEN not in caplog.text  # only its last 8 characters


# ── Linked token, test purchase, deferred change ─────────────────────────────

def test_linked_token_marks_the_replaced_purchase_canceled_keeping_its_period():
    p = _state("upgrade_linked")
    assert p.state.plan == TIER_3
    assert p.linked is not None
    assert (p.linked.store, p.linked.external_id) == ("play", "old-token-tier-1-aaaaaaaa")
    assert p.linked.status == "canceled"
    assert p.linked.current_period_end is None   # kept as stored
    assert p.linked.plan is None
    assert p.linked.event_at == NOW


def test_a_pending_replacement_does_not_end_the_purchase_it_replaces():
    resource = _resource("upgrade_linked")
    resource["subscriptionState"] = "SUBSCRIPTION_STATE_PENDING"
    assert purchase_from_resource(resource, TOKEN, NOW).linked is None


def test_license_tester_purchase_is_sandbox():
    assert _state("test_purchase").state.environment == "sandbox"


def test_deferred_downgrade_is_the_pending_plan_at_expiry():
    s = _state("deferred_downgrade").state
    assert s.plan == TIER_2
    assert s.pending_plan == TIER_1
    assert s.pending_plan_at == pytest.approx(FUTURE)


def test_no_deferred_change_clears_the_pending_plan():
    s = _state("active").state
    assert (s.pending_plan, s.pending_plan_at) == ("", 0.0)


def test_purchase_without_account_token():
    assert _state("no_account_token").account_token == ""


def test_unknown_product_grants_entry_tier(caplog):
    resource = _resource("active")
    resource["lineItems"][0]["productId"] = "traxjourney.mystery"
    with caplog.at_level(logging.WARNING):
        s = purchase_from_resource(resource, TOKEN, NOW).state
    assert s.plan == TIER_1
    assert "traxjourney.mystery" in caplog.text


# ── Notifications ─────────────────────────────────────────────────────────────

def test_subscription_notification():
    n = notification_from_push(_push("subscription_renewed"), PACKAGE)
    assert n.kind == "subscription"
    assert n.token == "token-renewed-12345678"
    assert n.product_id == "traxjourney.tier_2"
    assert n.notification_type == 2
    assert n.event_at == NOW
    assert n.revoked_at == 0.0
    assert n.message_id == "136969346945"


def test_revocation_notification_carries_its_time():
    n = notification_from_push(_push("subscription_revoked"), PACKAGE)
    assert n.revoked_at == 1_799_990_000.0


def test_test_notification():
    assert notification_from_push(_push("test"), PACKAGE).kind == "test"


def test_foreign_package_is_ignored(caplog):
    with caplog.at_level(logging.WARNING):
        assert notification_from_push(_push("foreign_package"), PACKAGE) is None
    assert "com.example.other" in caplog.text


def test_voided_subscription_payment_reads_the_purchase_again():
    n = notification_from_push(_push("voided_subscription"), PACKAGE)
    assert (n.kind, n.token) == ("subscription", "token-voided-12345678")


def test_one_time_product_notification_is_ignored():
    assert notification_from_push(_push("one_time_product"), PACKAGE) is None


@pytest.mark.parametrize("envelope", [
    {}, {"message": "x"}, {"message": {"data": "!!not base64!!"}},
    {"message": {"data": base64.b64encode(b"not json").decode()}},
    {"message": {"data": base64.b64encode(b"[1, 2]").decode()}},
])
def test_malformed_push_is_ignored(envelope):
    assert notification_from_push(envelope, PACKAGE) is None
