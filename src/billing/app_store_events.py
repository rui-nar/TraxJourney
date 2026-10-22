"""Pure translation of App Store subscription state into a ``StoreState`` (#581).

No library, no network, no database: decoded JSON in, a
:class:`~src.billing.subscriptions.StoreState` (or ``None``) out, like
:mod:`src.billing.webhook_events` for Stripe. The payloads are the ones Apple
documents — a ``JWSTransaction`` and a ``JWSRenewalInfo``, already verified by
:mod:`src.billing.app_store` — and every rule below is exercised from recorded
fixtures.

What is translated is a subscription's *status*, as the App Store Server API's
"Get All Subscription Statuses" reports it: its ``status``, its latest
transaction and its renewal info. A notification is only the signal to read
that status (``api.billing_app_store``): a refund or a consumption request
names the transaction it is about, which can be an earlier period of a tier
the user has since left, while the status read always carries the latest one.

App Store states map onto Stripe's statuses (D4), so the entitlement rules work
on every row unchanged:

======================  ===================================  =================
App Store ``status``    Stored                               Grants until
======================  ===================================  =================
1 Active                ``active`` (+ ``cancel_at_period_end``  renews, or
                        when auto-renew is off)               ``expiresDate``
4 Billing grace period  ``past_due``                          grace end
3 Billing retry         ``unpaid``                            period already over
2 Expired               ``canceled``                          ``expiresDate``
5 Revoked               ``canceled``                          ``revocationDate``
======================  ===================================  =================

Any other status is logged at WARNING and not applied.
"""
from __future__ import annotations

from src.billing.plans import APP_STORE, FREE, plan_for_store_product
from src.billing.subscriptions import StoreState
from src.utils.logging import get_logger

_log = get_logger(__name__)

ACTIVE = 1
EXPIRED = 2
BILLING_RETRY = 3
BILLING_GRACE_PERIOD = 4
REVOKED = 5

#: D4: the App Store's subscription status → the stored, Stripe-vocabulary one.
STATUS_MAP = {
    ACTIVE: "active",
    BILLING_GRACE_PERIOD: "past_due",
    BILLING_RETRY: "unpaid",
    EXPIRED: "canceled",
    REVOKED: "canceled",
}

#: The ``type`` of a transaction that belongs to a subscription. Nothing else is
#: sold in the app, and nothing else is translated.
AUTO_RENEWABLE = "Auto-Renewable Subscription"

#: ``environment`` as Apple writes it → as the row stores it.
_ENVIRONMENTS = {"Production": "production", "Sandbox": "sandbox"}

_AUTO_RENEW_ON = 1


def _seconds(ms) -> float:
    """Apple's millisecond timestamps as unix seconds; 0 when absent."""
    try:
        return float(ms) / 1000.0 if ms else 0.0
    except (TypeError, ValueError):
        return 0.0


def environment_of(payload: dict) -> str:
    """``production`` / ``sandbox`` for a decoded payload, "" when neither."""
    return _ENVIRONMENTS.get(str(payload.get("environment") or ""), "")


def signed_at(*payloads: dict | None) -> float:
    """When the App Store signed the newest of ``payloads``, unix seconds.

    The ordering guard of an App Store row (D3): a status read later carries
    a later ``signedDate``, and a read that lands after it with an earlier one
    changes nothing.
    """
    return max((_seconds((p or {}).get("signedDate")) for p in payloads),
               default=0.0)


def state_from_status(status: int, transaction: dict, renewal: dict | None, *,
                      event_id: str = "") -> StoreState | None:
    """One subscription's status → its row's state (D4). Pure.

    ``transaction`` is the subscription's latest transaction, ``renewal`` its
    renewal info (absent for a subscription that will never renew again).
    None — logged — for a status outside D4's table or a payload that is not a
    subscription's.
    """
    renewal = renewal or {}
    original_id = str(transaction.get("originalTransactionId") or "")
    if not original_id or transaction.get("type") != AUTO_RENEWABLE:
        _log.warning("App Store: transaction %s is not a subscription's "
                     "(type %s) — not applied", original_id[-8:] or "(none)",
                     transaction.get("type"))
        return None
    stored = STATUS_MAP.get(status)
    if stored is None:
        _log.warning("App Store: subscription %s has status %s, which is not "
                     "mapped — not applied", original_id[-8:], status)
        return None

    product_id = str(transaction.get("productId") or "")
    plan = plan_for_store_product(APP_STORE, product_id)
    expires_at = _seconds(transaction.get("expiresDate"))
    if status == REVOKED:
        # A refund, or the loss of Family Sharing: the plan ends then, not at
        # the end of the period paid for (D4, D11).
        period_end = (_seconds(transaction.get("revocationDate"))
                      or signed_at(transaction, renewal) or expires_at)
    elif status == BILLING_GRACE_PERIOD:
        period_end = _seconds(renewal.get("gracePeriodExpiresDate")) or expires_at
    else:
        period_end = expires_at

    live = status in (ACTIVE, BILLING_GRACE_PERIOD)
    renews = renewal.get("autoRenewStatus") == _AUTO_RENEW_ON
    # A tier change agreed now and applied at renewal: a downgrade in the
    # subscription group (Apple applies an upgrade at once, as a new
    # transaction). Written on every state, "" included, so a change the user
    # took back is cleared — each state is the whole subscription as of its
    # signedDate.
    pending_plan, pending_at = "", 0.0
    next_product = str(renewal.get("autoRenewProductId") or "")
    if live and renews and next_product and next_product != product_id:
        next_plan = plan_for_store_product(APP_STORE, next_product)
        if next_plan not in (plan, FREE):
            pending_plan, pending_at = next_plan, expires_at

    return StoreState(
        store=APP_STORE,
        external_id=original_id,
        plan=plan,
        status=stored,
        current_period_end=period_end,
        cancel_at_period_end=live and not renews,
        pending_plan=pending_plan,
        pending_plan_at=pending_at,
        customer_id="",
        product_id=product_id,
        environment=environment_of(transaction),
        event_id=event_id,
        event_at=signed_at(transaction, renewal),
    )
