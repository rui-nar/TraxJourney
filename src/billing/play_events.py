"""Pure translation of Google Play subscription data into stored state (#581).

No HTTP, no database — dicts in, :class:`PlayPurchase` / :class:`PlayNotification`
out, so every rule is tested from recorded fixtures, as
:mod:`src.billing.webhook_events` is for Stripe.

Two inputs:

* the ``purchases.subscriptionsv2`` resource, which is the only thing trusted
  about a purchase: a client-sent token and a notification are both only the
  signal to read it from Google (D6);
* the Pub/Sub push carrying a Real-time Developer Notification, which names the
  purchase token to read. Its package name must be ours.

Play's ``subscriptionState`` is mapped onto Stripe's status vocabulary (D4), so
``plan_from_subscription`` and ``subscription_is_live`` work unchanged on Play
rows. A state not in that mapping is logged at WARNING and not applied.
"""
from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from datetime import datetime

from src.billing.plans import FREE, PLAY, plan_for_store_product
from src.billing.subscriptions import StoreState
from src.utils.logging import get_logger

_log = get_logger(__name__)

#: ``acknowledgementState`` of a purchase nobody has acknowledged yet. Google
#: refunds and revokes it three days after the purchase (R1-4).
ACK_PENDING = "ACKNOWLEDGEMENT_STATE_PENDING"

#: ``subscriptionNotification.notificationType`` of a revocation (a refund, or
#: a chargeback): the plan ends at that moment (D4, D11).
SUBSCRIPTION_REVOKED = 12

#: ``voidedPurchaseNotification.productType`` of a subscription.
_VOIDED_SUBSCRIPTION = 1

#: Play states that grant the plan until ``expiryTime``; every other state
#: grants nothing from the moment it was read (D4's "grants until" column).
_GRANTING = frozenset({
    "SUBSCRIPTION_STATE_ACTIVE",
    "SUBSCRIPTION_STATE_IN_GRACE_PERIOD",
    "SUBSCRIPTION_STATE_CANCELED",
})

#: A new purchase in these states has not been paid: it replaces nothing yet.
_UNPAID = frozenset({
    "SUBSCRIPTION_STATE_PENDING",
    "SUBSCRIPTION_STATE_PENDING_PURCHASE_CANCELED",
})

#: D4, Play column → Stripe's status. ``CANCELED`` is decided by its expiry.
_STATUS = {
    "SUBSCRIPTION_STATE_ACTIVE": "active",
    "SUBSCRIPTION_STATE_IN_GRACE_PERIOD": "past_due",
    "SUBSCRIPTION_STATE_ON_HOLD": "unpaid",
    "SUBSCRIPTION_STATE_PAUSED": "paused",
    "SUBSCRIPTION_STATE_EXPIRED": "canceled",
    "SUBSCRIPTION_STATE_PENDING": "incomplete",
    "SUBSCRIPTION_STATE_PENDING_PURCHASE_CANCELED": "incomplete_expired",
}


@dataclass(frozen=True)
class PlayPurchase:
    """What one ``subscriptionsv2`` read says about one purchase token."""

    token: str
    #: The Play subscription (product) id of the line item that decides it.
    product_id: str
    #: ``obfuscatedExternalAccountId``: the buyer's ``store_account_token``
    #: (D7), or "" for a purchase made without one.
    account_token: str
    #: True while nobody has acknowledged it (R1-4).
    ack_pending: bool
    #: The state to store, or None when Play reported a state D4 does not map.
    state: StoreState | None
    #: The purchase this one replaced (an upgrade or a downgrade), to be marked
    #: canceled with its period end kept; None when there is none to mark.
    linked: StoreState | None = None


@dataclass(frozen=True)
class PlayNotification:
    """One Real-time Developer Notification, as far as we act on it."""

    message_id: str
    #: "subscription" (read the token again), or "test" (nothing to do).
    kind: str
    token: str = ""
    #: Play subscription id named by the notification; "" when it names none.
    product_id: str = ""
    notification_type: int = 0
    #: ``eventTimeMillis``, in seconds.
    event_at: float = 0.0

    @property
    def revoked_at(self) -> float:
        """When the purchase was revoked, or 0 when this is no revocation."""
        return self.event_at if self.notification_type == SUBSCRIPTION_REVOKED else 0.0


def _seconds(value) -> float:
    """An RFC 3339 time (``2026-11-20T10:00:00.123Z``) as unix seconds; 0 if unreadable."""
    if not value or not isinstance(value, str):
        return 0.0
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return 0.0


def _line_item(resource: dict) -> dict:
    """The line item that decides the purchase: the one expiring last.

    Our subscriptions have one line item each (D5); taking the latest keeps a
    multi-item purchase, should one ever appear, from granting less than paid.
    """
    items = [i for i in (resource.get("lineItems") or []) if isinstance(i, dict)]
    if not items:
        return {}
    return max(items, key=lambda i: _seconds(i.get("expiryTime")))


def purchase_from_resource(resource: dict, token: str, fetched_at: float,
                           revoked_at: float = 0.0) -> PlayPurchase:
    """Translate a ``subscriptionsv2`` resource read at ``fetched_at`` (D3, D4).

    ``fetched_at`` is when the read *started*: it is the ordering guard, and
    the instant from which a state that grants nothing stops granting.
    ``revoked_at`` is the time of a ``SUBSCRIPTION_REVOKED`` notification that
    caused this read; the plan ends there at the latest.
    """
    item = _line_item(resource)
    product_id = str(item.get("productId") or "")
    identifiers = resource.get("externalAccountIdentifiers") or {}
    account_token = str(identifiers.get("obfuscatedExternalAccountId") or "")
    ack_pending = resource.get("acknowledgementState") == ACK_PENDING
    raw_state = str(resource.get("subscriptionState") or "")
    expiry = _seconds(item.get("expiryTime"))

    if raw_state == "SUBSCRIPTION_STATE_CANCELED":
        # Auto-renew off: still paid for until it expires, then over.
        status = "active" if expiry > fetched_at else "canceled"
    else:
        status = _STATUS.get(raw_state, "")
    if not status:
        _log.warning("Play purchase %s: unknown state %r — not applied",
                     token[-8:], raw_state)
        return PlayPurchase(token=token, product_id=product_id,
                            account_token=account_token, ack_pending=ack_pending,
                            state=None)

    if raw_state in _GRANTING and status != "canceled":
        period_end = expiry
    else:
        # Grants nothing from now on, whatever the expiry says: an expired,
        # held, paused or unpaid purchase stored as "canceled until the
        # future" would still grant the plan (plan_from_subscription).
        period_end = min(expiry or fetched_at, fetched_at)
    if revoked_at:
        period_end = min(period_end or revoked_at, revoked_at)

    # A deferred tier change (a downgrade at renewal, D5) is Play's own word
    # on what comes next; its absence clears one recorded earlier.
    deferred = str((item.get("deferredItemReplacement") or {}).get("productId") or "")
    pending = plan_for_store_product(PLAY, deferred) if deferred else ""

    state = StoreState(
        store=PLAY,
        external_id=token,
        plan=plan_for_store_product(PLAY, product_id) if product_id else FREE,
        status=status,
        current_period_end=period_end,
        cancel_at_period_end=raw_state == "SUBSCRIPTION_STATE_CANCELED",
        pending_plan=pending,
        pending_plan_at=expiry if pending else 0.0,
        customer_id="",
        product_id=product_id,
        environment="sandbox" if "testPurchase" in resource else "production",
        event_id="",
        event_at=fetched_at,
    )

    linked_token = str(resource.get("linkedPurchaseToken") or "")
    linked = None
    if linked_token and linked_token != token and raw_state not in _UNPAID:
        # This purchase replaced that one. It ends, keeping the period it was
        # paid for: canceled grants until its stored period end.
        linked = StoreState(store=PLAY, external_id=linked_token,
                            status="canceled", event_at=fetched_at)
    return PlayPurchase(token=token, product_id=product_id,
                        account_token=account_token, ack_pending=ack_pending,
                        state=state, linked=linked)


def notification_from_push(envelope: dict, package_name: str) -> PlayNotification | None:
    """Decode a Pub/Sub push envelope into the notification it carries.

    None — logged — for anything not to act on: a malformed message, another
    app's package, or a notification about something other than a
    subscription (a one-time product, a voided non-subscription purchase).
    """
    message = envelope.get("message") if isinstance(envelope, dict) else None
    if not isinstance(message, dict):
        _log.warning("Play push: no message in the envelope — ignored")
        return None
    message_id = str(message.get("messageId") or message.get("message_id") or "")
    try:
        data = json.loads(base64.b64decode(message.get("data") or "", validate=True))
    except (binascii.Error, ValueError, TypeError):
        _log.warning("Play push %s: data is not base64 JSON — ignored", message_id)
        return None
    if not isinstance(data, dict):
        _log.warning("Play push %s: data is not an object — ignored", message_id)
        return None

    package = str(data.get("packageName") or "")
    if package != package_name:
        _log.warning("Play push %s: package %r is not ours — ignored",
                     message_id, package)
        return None
    try:
        event_at = int(data.get("eventTimeMillis") or 0) / 1000.0
    except (TypeError, ValueError):
        event_at = 0.0

    if "testNotification" in data:
        return PlayNotification(message_id=message_id, kind="test", event_at=event_at)

    sub = data.get("subscriptionNotification")
    if isinstance(sub, dict) and sub.get("purchaseToken"):
        try:
            notification_type = int(sub.get("notificationType") or 0)
        except (TypeError, ValueError):
            notification_type = 0
        return PlayNotification(
            message_id=message_id, kind="subscription",
            token=str(sub["purchaseToken"]),
            product_id=str(sub.get("subscriptionId") or ""),
            notification_type=notification_type, event_at=event_at)

    voided = data.get("voidedPurchaseNotification")
    if (isinstance(voided, dict) and voided.get("purchaseToken")
            and voided.get("productType") == _VOIDED_SUBSCRIPTION):
        # A refund of a subscription payment: read the purchase again, which
        # shows whether it was also revoked.
        return PlayNotification(message_id=message_id, kind="subscription",
                                token=str(voided["purchaseToken"]),
                                event_at=event_at)

    _log.info("Play push %s: nothing about a subscription — ignored", message_id)
    return None
