"""App Store status → stored subscription state (#581, D4).

Pure: decoded fixtures in ``tests/fixtures/app_store/`` (Apple's documented
``JWSTransaction`` and ``JWSRenewalInfo`` shapes), a ``StoreState`` out. One
test per row of D4's App Store column, plus the pending tier change and the
revocation.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from src.billing.app_store_events import signed_at, state_from_status
from src.billing.entitlements import plan_from_subscription
from src.billing.plans import APP_STORE, FREE, TIER_1, TIER_2, TIER_3

FIXTURES = Path(__file__).parent / "fixtures" / "app_store"
SIGNED = 1_800_000_000.0
OTID = "2000000123456789"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _state(name: str, **kw):
    case = _fixture(name)
    return state_from_status(case["status"], case["transaction"],
                             case.get("renewal"), **kw)


def _grants(state, now=SIGNED) -> str:
    return plan_from_subscription(state.plan, state.status,
                                  state.current_period_end, now)


def test_active_renewing():
    """1 Active → active, renews."""
    state = _state("status_active")
    assert state.store == APP_STORE
    assert state.external_id == OTID
    assert (state.plan, state.status) == (TIER_2, "active")
    assert state.cancel_at_period_end is False
    assert state.current_period_end == _fixture("status_active")[
        "transaction"]["expiresDate"] / 1000
    assert state.product_id == "traxjourney.tier_2.monthly"
    assert state.environment == "production"
    assert state.customer_id == ""
    assert state.event_at == SIGNED
    assert (state.pending_plan, state.pending_plan_at) == ("", 0.0)
    assert _grants(state) == TIER_2


def test_active_with_auto_renew_off_ends_at_period_end():
    """1 Active, auto-renew off → active + cancel_at_period_end, granting
    until expiresDate."""
    state = _state("status_active_auto_renew_off")
    assert (state.status, state.cancel_at_period_end) == ("active", True)
    assert _grants(state) == TIER_2


def test_billing_grace_period_is_past_due_until_grace_end():
    """4 Billing grace period → past_due, period end = grace end."""
    case = _fixture("status_grace_period")
    state = _state("status_grace_period")
    assert state.status == "past_due"
    assert state.current_period_end == case["renewal"]["gracePeriodExpiresDate"] / 1000
    assert state.cancel_at_period_end is False
    assert _grants(state) == TIER_2


def test_billing_retry_is_unpaid_and_grants_nothing():
    """3 Billing retry → unpaid; the period has already ended."""
    state = _state("status_billing_retry")
    assert state.status == "unpaid"
    assert state.current_period_end < SIGNED
    assert _grants(state) == FREE


def test_expired_is_canceled_and_grants_nothing():
    """2 Expired → canceled, current_period_end already past."""
    state = _state("status_expired")
    assert (state.status, state.cancel_at_period_end) == ("canceled", False)
    assert state.current_period_end < SIGNED
    assert _grants(state) == FREE


def test_revoked_ends_the_plan_at_revocation():
    """5 Revoked (refund, Family Sharing loss) → canceled, period end = the
    revocation, though the period paid for runs on (D4, D11)."""
    case = _fixture("status_revoked")
    state = _state("status_revoked")
    assert state.status == "canceled"
    revoked_at = case["transaction"]["revocationDate"] / 1000
    assert state.current_period_end == revoked_at
    assert revoked_at < case["transaction"]["expiresDate"] / 1000
    assert _grants(state, now=revoked_at + 1) == FREE
    assert (state.pending_plan, state.cancel_at_period_end) == ("", False)


def test_downgrade_in_the_group_is_pending_until_renewal():
    """Auto-renewing into a lower tier: Apple applies it at renewal, so the
    row keeps its tier and shows the change for expiresDate."""
    case = _fixture("status_downgrade_pending")
    state = _state("status_downgrade_pending")
    assert state.plan == TIER_3
    assert state.pending_plan == TIER_1
    assert state.pending_plan_at == case["transaction"]["expiresDate"] / 1000


def test_no_pending_change_when_it_will_not_renew():
    case = _fixture("status_downgrade_pending")
    case["renewal"]["autoRenewStatus"] = 0
    state = state_from_status(case["status"], case["transaction"], case["renewal"])
    assert (state.pending_plan, state.pending_plan_at) == ("", 0.0)
    assert state.cancel_at_period_end is True


def test_unmapped_status_is_logged_and_not_applied(caplog):
    case = _fixture("status_active")
    with caplog.at_level(logging.WARNING):
        assert state_from_status(9, case["transaction"], case["renewal"]) is None
    assert any("not mapped" in r.getMessage() for r in caplog.records)


def test_a_non_subscription_transaction_is_not_applied():
    case = _fixture("status_active")
    case["transaction"]["type"] = "Consumable"
    assert state_from_status(1, case["transaction"], case["renewal"]) is None


def test_unknown_product_grants_the_entry_tier(caplog):
    """D5: the rule an unknown Stripe price follows."""
    case = _fixture("status_active")
    case["transaction"]["productId"] = "traxjourney.something_else"
    with caplog.at_level(logging.WARNING):
        state = state_from_status(1, case["transaction"], case["renewal"])
    assert state.plan == TIER_1
    assert any("Unknown app_store product" in r.getMessage() for r in caplog.records)


def test_sandbox_is_recorded():
    case = _fixture("status_active")
    case["transaction"]["environment"] = "Sandbox"
    assert state_from_status(1, case["transaction"], case["renewal"]).environment == "sandbox"


@pytest.mark.parametrize("tx_ms, renewal_ms, expected", [
    (1_800_000_000_000, 1_800_000_005_000, 1_800_000_005.0),
    (1_800_000_009_000, 1_800_000_005_000, 1_800_000_009.0),
])
def test_ordering_time_is_the_newest_signed_date(tx_ms, renewal_ms, expected):
    """D3: an App Store row orders by the signedDate of what it applied."""
    assert signed_at({"signedDate": tx_ms}, {"signedDate": renewal_ms}) == expected
    assert signed_at({"signedDate": tx_ms}, None) == tx_ms / 1000
