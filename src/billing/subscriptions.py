"""Applying provider events to stored subscription state (issues #121, #482).

Webhooks are at-least-once and unordered: Stripe retries a delivery it did not
get a 2xx for, and a ``checkout.session.completed`` can land after the
``customer.subscription.updated`` it logically precedes. Two guards make that
harmless — the same event id is never applied twice, and an event older than
the one already applied is dropped rather than overwriting newer state.

Both guards are per subscription (#482, D3): each subscription has its own
``StoreSubscription`` row, and an event is compared only with the row of its
own subscription. One subscription's events never touch another's row, so a
second subscription ending cannot take the plan away while the first still
bills. :func:`apply_store_state` is the only writer of those rows.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from sqlalchemy import update
from sqlmodel import select

from models.billing import StoreSubscription, Subscription
from models.user import UserInfo
from src.billing.plans import STRIPE, store_product_id
from src.billing.webhook_events import ScheduleUpdate, SubscriptionUpdate
from src.utils.logging import get_logger

_log = get_logger(__name__)


def get_subscription(sess, user_info_id: int) -> Subscription | None:
    """The account's own billing row (customer, comp, contract), or None."""
    return sess.exec(
        select(Subscription).where(Subscription.user_info_id == user_info_id)
    ).first()


def get_or_create(sess, user_info_id: int) -> Subscription:
    row = get_subscription(sess, user_info_id)
    if row is None:
        row = Subscription(user_info_id=user_info_id)
        sess.add(row)
        sess.commit()
        sess.refresh(row)
    return row


def get_store_row(sess, store: str, external_id: str) -> StoreSubscription | None:
    """The row of one subscription in one store, or None."""
    if not external_id:
        return None
    return sess.exec(
        select(StoreSubscription).where(
            StoreSubscription.store == store,
            StoreSubscription.external_id == external_id,
        )
    ).first()


def stripe_rows(sess, user_info_id: int) -> list[StoreSubscription]:
    """The account's Stripe subscription rows."""
    return list(sess.exec(
        select(StoreSubscription).where(
            StoreSubscription.user_info_id == user_info_id,
            StoreSubscription.store == STRIPE,
        )
    ).all())


def _by_customer(sess, customer_id: str) -> Subscription | None:
    """The account row of whoever holds a Stripe customer.

    Searched on the account row, then on the Stripe rows: an account that
    bought under an older customer (before every checkout reused one, D8) has
    that customer only on the subscription it bought. The account row is
    returned unsaved when the account has none yet.
    """
    if not customer_id:
        return None
    row = sess.exec(
        select(Subscription).where(Subscription.provider_customer_id == customer_id)
    ).first()
    if row is not None:
        return row
    owner = sess.exec(
        select(StoreSubscription.user_info_id).where(
            StoreSubscription.store == STRIPE,
            StoreSubscription.customer_id == customer_id,
        )
    ).first()
    if owner is None:
        return None
    return get_subscription(sess, owner) or Subscription(user_info_id=owner)


def lock_account(sess, user_info_id: int) -> None:
    """Take the write lock that serialises an account's billing and deletion.

    Account deletion and a webhook naming that account each call this before
    reading what they act on (issue #429). Without it, a start event landing
    between the deletion's read of the subscription row and its deletes saw
    the account still there, recorded the new customer on the row — and the
    deletion then removed the row without cancelling anything.

    A no-op UPDATE of the account row, the same idiom as
    ``repo_core.bump_lock_version``: a write is what takes the lock.
    - SQLite: pysqlite issues ``BEGIN`` only before the first write, so this
      must be the first write *and* come before the reads it protects. It
      takes the database write lock, waiting out ``busy_timeout`` while
      another writer holds it, and every read after it sees the latest
      committed state.
    - Postgres: it takes a row lock that conflicts with the deletion's
      ``DELETE`` of the same row (equivalent to ``SELECT … FOR UPDATE``), and
      READ COMMITTED reads after it see what the other side committed.

    A deleted account matches no row; the statement still waits for the
    deletion that removed it, which is the point.
    """
    sess.execute(
        update(UserInfo)
        .where(UserInfo.id == user_info_id)
        .values(created_at=UserInfo.created_at)
    )


def _account_exists(sess, user_info_id: int) -> bool:
    """True when ``user_info_id`` still names an account.

    The id in the metadata was stamped at checkout and outlives the account
    (issue #429): deleting it cancels the subscription, and the provider's
    ``customer.subscription.deleted`` arrives afterwards. Account ids are never
    reused (``userinfo`` is AUTOINCREMENT), so existing is enough to trust it.
    """
    return sess.get(UserInfo, user_info_id) is not None


def resolve_row(sess, update: SubscriptionUpdate) -> Subscription | None:
    """Find the account row an event belongs to (unsaved when new).

    Prefers our own user id (carried in checkout metadata) and falls back to the
    provider customer id, which is all most subscription events contain. An id
    whose account has been deleted is not trusted — creating a row for it would
    leave an orphan — and only the customer id is left to go on.
    """
    if update.user_info_id:
        if _account_exists(sess, update.user_info_id):
            row = get_subscription(sess, update.user_info_id)
            if row is None:
                row = Subscription(user_info_id=update.user_info_id)
            return row
        _log.info(
            "Webhook %s: account %s no longer exists — matching by customer only",
            update.event_id, update.user_info_id,
        )
    return _by_customer(sess, update.customer_id)


def is_orphaned(sess, update: SubscriptionUpdate) -> bool:
    """True when the event's subscription belongs to no account at all.

    That is: it names an account (metadata) that has been deleted, and its
    customer matches no remaining one. The case this exists for is a checkout
    page opened before the account was deleted and paid afterwards — nothing
    would ever cancel what it started (issue #429).
    """
    if not update.user_info_id or _account_exists(sess, update.user_info_id):
        return False
    return _by_customer(sess, update.customer_id) is None


#: Statuses of a subscription still in force: it may renew or bill. Matches
#: migration 3828d92db32c and ``stripe_gateway.IN_FORCE_STATUSES``.
IN_FORCE_STATUSES = frozenset({"active", "trialing", "past_due", "unpaid", "paused"})


@dataclass(frozen=True)
class StoreState:
    """What one store event — or our own record of one — says about one
    subscription (#482).

    ``None`` leaves a field as stored. ``pending_plan`` of ``None`` also means
    the usual rule: a move of ``plan`` clears whatever was pending.

    ``event_id`` / ``event_at`` are the ordering guard (D3). A state with
    neither — a schedule, or the cancellation a withdrawal just made — is
    applied whatever the row's last event, and does not move the guard:
    schedule events and subscription events are two streams, and sharing the
    guard would make each look like a stale redelivery of the other.
    """

    store: str
    external_id: str
    plan: str | None = None
    status: str | None = None
    current_period_end: float | None = None
    cancel_at_period_end: bool | None = None
    pending_plan: str | None = None
    pending_plan_at: float | None = None
    pending_schedule_id: str | None = None
    customer_id: str | None = None
    product_id: str | None = None
    environment: str | None = None
    event_id: str = ""
    event_at: float = 0.0


def _is_stale(row: StoreSubscription | None, event_id: str, event_at: float) -> bool:
    """True when the event is a redelivery, or older than the row's last one.

    An event exactly as old as the last one applied is applied: the same
    state twice is harmless, and Stripe stamps several events in one second.
    """
    if row is None:
        return False
    if event_id and row.last_event_id == event_id:
        return True
    return bool(event_at and row.last_event_at and event_at < row.last_event_at)


def apply_store_state(sess, user_info_id: int, state: StoreState) -> bool:
    """Write one subscription's state to its own row. True when it was written.

    The only writer of ``store_subscription``. Applies the per-row ordering
    guard (D3) and never looks at another subscription's row. Creates the row
    on the first state that names both a plan and a status.

    Refuses — logs, and returns False — a state for a row that belongs to
    another account: a subscription is bound to one account for good.

    Adds to the session; the caller commits, usually with the account row in
    the same transaction, under the account's lock.
    """
    row = get_store_row(sess, state.store, state.external_id)
    if row is not None and row.user_info_id != user_info_id:
        _log.warning(
            "%s subscription %s belongs to account %s, not %s — not applied "
            "(event %s)", state.store, state.external_id[-8:], row.user_info_id,
            user_info_id, state.event_id,
        )
        return False
    if _is_stale(row, state.event_id, state.event_at):
        return False
    if row is None:
        if state.plan is None or state.status is None:
            return False  # nothing to say about a subscription never seen
        row = StoreSubscription(user_info_id=user_info_id, store=state.store,
                                external_id=state.external_id)

    if state.pending_plan is not None:
        row.pending_plan = state.pending_plan
        row.pending_plan_at = state.pending_plan_at or 0.0
        row.pending_schedule_id = state.pending_schedule_id or ""
    elif state.plan is not None and state.plan != row.plan:
        # A pending change that has now happened is no longer pending. Clearing
        # it on *any* plan move, not just the one that was scheduled, is
        # deliberate: buying a different tier outright supersedes whatever was
        # queued, and a promise the account can no longer keep is worse than
        # none.
        row.pending_plan = ""
        row.pending_plan_at = 0.0
        row.pending_schedule_id = ""
    if state.plan is not None:
        row.plan = state.plan
    if state.status is not None:
        row.status = state.status
    if state.current_period_end:
        row.current_period_end = state.current_period_end
    if state.cancel_at_period_end is not None:
        row.cancel_at_period_end = state.cancel_at_period_end
    if state.customer_id:
        row.customer_id = state.customer_id
    if state.product_id:
        row.product_id = state.product_id
    if state.environment is not None:
        row.environment = state.environment
    if state.event_id or state.event_at:
        row.last_event_id = state.event_id
        row.last_event_at = state.event_at
    row.updated_at = time.time()
    sess.add(row)
    return True


def _others_in_force_on_record(sess, user_info_id: int, subscription_id: str) -> bool:
    """Whether another Stripe subscription of the account is in force, as far
    as its rows know: the fallback when the provider was not asked (#441)."""
    return any(r.external_id != subscription_id
               and (r.status or "") in IN_FORCE_STATUSES
               for r in stripe_rows(sess, user_info_id))


def _starts_a_contract(row: Subscription, update: SubscriptionUpdate,
                       others_in_force: bool) -> bool:
    """True when this paid event opens a new contract — a withdrawal window.

    Only a subscription that became paid while no *other* subscription of the
    account was in force (#441, owner decision 2026-09-26). Its renewals and
    plan changes keep the same id, so they never move it. ``others_in_force``
    is the provider's answer (``api.billing._others_in_force``) or, when it
    was not asked, what the account's Stripe rows say.
    """
    if not update.paid_since or not update.subscription_id:
        return False
    if update.subscription_id == row.contract_subscription_id:
        return False  # a renewal or a plan change of the contract in force
    if update.subscription_id == row.contract_checked_subscription_id:
        # Judged already, on its first paid event, and not made the contract
        # then: a later event — after the other subscription ended, say —
        # never makes it one (a contract cannot start late).
        return False
    return not others_in_force


def _record_consent(row: Subscription, update: SubscriptionUpdate) -> bool:
    """Keep the latest checkout consent. True when it changed.

    Recorded whatever order the events arrive in: the checkout event carrying
    it routinely lands after the subscription event that makes it look stale,
    and an older consent arriving late never replaces a newer one.
    """
    if update.terms_accepted_at and update.terms_accepted_at > (row.terms_accepted_at or 0):
        row.terms_accepted_at = update.terms_accepted_at
        row.terms_version = update.terms_version
        return True
    return False


def apply_update(sess, update: SubscriptionUpdate, *,
                 others_in_force: bool | None = None) -> bool:
    """Apply one Stripe event. Returns True when anything changed.

    The account is resolved as :func:`resolve_row` says. The consent, the
    contract and the customer go on the account row; the subscription's own
    state on its own row, through :func:`apply_store_state`.

    Returns False — without an error — when the event is a duplicate, is older
    than what its subscription's row already applied, or cannot be attributed
    to any account. All are normal and must still be acknowledged with a 2xx,
    or Stripe will retry them forever. Such an event still records the consent
    it carries, and returns True if it did; it never starts a contract.
    """
    account = resolve_row(sess, update)
    if account is None:
        _log.info(
            "Webhook %s: no account for customer %s — ignoring",
            update.event_id, update.customer_id,
        )
        return False

    # The consent is recorded before the ordering guard (see _record_consent);
    # the contract only after it, so a stale event can never move it.
    facts = _record_consent(account, update)

    row = get_store_row(sess, STRIPE, update.subscription_id)
    skip = not update.subscription_id or _is_stale(
        row, update.event_id, update.event_at)
    if row is not None and row.user_info_id != account.user_info_id:
        _log.warning("Webhook %s: subscription %s belongs to account %s, not %s "
                     "— ignoring", update.event_id, update.subscription_id,
                     row.user_info_id, account.user_info_id)
        skip = True
    if skip:
        if facts:
            account.updated_at = time.time()
            sess.add(account)
            sess.commit()
        return facts

    if others_in_force is None:
        others_in_force = _others_in_force_on_record(
            sess, account.user_info_id, update.subscription_id)
    if _starts_a_contract(account, update, others_in_force):
        account.contract_started_at = update.paid_since
        account.contract_subscription_id = update.subscription_id
    if update.paid_since:
        account.contract_checked_subscription_id = update.subscription_id

    # The account's customer: the first one it is given, then the one of the
    # latest subscription in force, as the single row used to follow. An older
    # subscription ending does not move it back.
    if update.customer_id and (
            not account.provider_customer_id
            or (update.status or "") in IN_FORCE_STATUSES):
        account.provider_customer_id = update.customer_id
    account.updated_at = time.time()
    sess.add(account)

    apply_store_state(sess, account.user_info_id, StoreState(
        store=STRIPE,
        external_id=update.subscription_id,
        plan=update.plan,
        status=update.status,
        # A checkout-completed event carries no period; keep whatever the
        # subscription event gave us rather than zeroing the paid-until date.
        current_period_end=update.current_period_end or None,
        cancel_at_period_end=update.cancel_at_period_end,
        customer_id=update.customer_id,
        # A deleted subscription reports "free": keep the product it was.
        product_id=store_product_id(STRIPE, update.plan) or None,
        environment="",
        event_id=update.event_id,
        event_at=update.event_at,
    ))
    sess.commit()
    return True


def apply_schedule(sess, update: ScheduleUpdate) -> bool:
    """Record a tier change agreed now and applied later. True when it changed.

    Written to the row of the schedule's own subscription; a schedule of a
    subscription with no row is ignored. Deliberately *not* folded into
    :func:`apply_update`. Schedule events and subscription events are two
    streams about the same subscription, arriving independently: sharing
    ``last_event_id`` / ``last_event_at`` would make each look like an
    out-of-order redelivery of the other and drop it. This one has no ordering
    guard of its own — a schedule event always carries the schedule's whole
    current shape, so the latest one to arrive is the right answer and a
    redelivery is a no-op by construction.
    """
    row = get_store_row(sess, STRIPE, update.subscription_id)
    if row is None:
        _log.info(
            "Schedule webhook %s: no subscription %s on record (customer %s) "
            "— ignoring", update.event_id, update.subscription_id or "(none)",
            update.customer_id,
        )
        return False

    # Only the schedule that set the pending change may change or clear it
    # (U1R2-1): Stripe delivers late and retries, and a released or updated
    # event of an older schedule must not undo the newer one's. A row with
    # nothing pending, or no schedule on record, takes any schedule's.
    if (row.pending_plan and row.pending_schedule_id
            and update.schedule_id != row.pending_schedule_id):
        _log.info(
            "Schedule webhook %s: schedule %s is not %s, which set the pending "
            "change of %s — ignoring", update.event_id, update.schedule_id or "(none)",
            row.pending_schedule_id, update.subscription_id,
        )
        return False

    schedule_id = update.schedule_id if update.plan else ""
    if (row.pending_plan == update.plan and row.pending_plan_at == update.effective_at
            and row.pending_schedule_id == schedule_id):
        return False

    changed = apply_store_state(sess, row.user_info_id, StoreState(
        store=STRIPE, external_id=update.subscription_id,
        pending_plan=update.plan,
        pending_plan_at=update.effective_at if update.plan else 0.0,
        pending_schedule_id=schedule_id,
    ))
    sess.commit()
    return changed


def set_admin_override(sess, user_info_id: int, plan: str) -> Subscription:
    """Grant or clear an operator-granted plan (``""`` clears it)."""
    row = get_or_create(sess, user_info_id)
    row.admin_override_plan = plan
    row.updated_at = time.time()
    sess.add(row)
    sess.commit()
    sess.refresh(row)
    return row
