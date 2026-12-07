"""Billing models — subscription state and per-user storage usage (issue #121).

Two tables, deliberately separate:

* ``Subscription`` holds what belongs to the account (the Stripe customer, an
  operator's comp, the #441 contract), and ``StoreSubscription`` one row per
  subscription in any store: a *cache* of provider state, rewritten by
  webhooks; the provider remains the source of truth (#482).
* ``PlanGrant`` holds a plan given for a limited time without payment, such
  as a new account's trial (#718).
* ``UserUsage`` is a running counter of bytes on disk, incremented/decremented
  on upload and delete. Quota checks read this instead of walking the
  filesystem — ``src.admin.storage.dir_size`` takes seconds on a photo-heavy
  account, which is fine for a dashboard and far too slow for an upload path.
  A nightly job reconciles the counter against the real tree.
"""
from __future__ import annotations

import time
import uuid

import sqlalchemy
import sqlmodel


class Subscription(sqlmodel.SQLModel, table=True):
    """What belongs to the account, whatever store sold its plan (#482).

    The state of each subscription lives in :class:`StoreSubscription`, one row
    per subscription; the plan in force is read from those rows
    (``entitlements.governing_row``). This row keeps the Stripe customer, the
    operator's comp, the #441 contract and consent, and the account's token
    for in-app purchases.
    """

    id: int | None = sqlmodel.Field(default=None, primary_key=True)
    user_info_id: int = sqlmodel.Field(
        foreign_key="userinfo.id", unique=True, index=True
    )
    # The account's Stripe customer. Indexed because webhooks arrive keyed by
    # customer, not by our user id. Every checkout reuses it (#482, D8).
    provider_customer_id: str = sqlmodel.Field(default="", index=True)
    # Operator-granted plan, independent of any payment ("" = no override).
    admin_override_plan: str = sqlmodel.Field(default="")
    # The current contract (issue #441): the subscription that started while
    # no other subscription of the account was running, and when it started
    # being paid for, unix seconds. The withdrawal window runs from its day.
    # Renewals and plan changes keep the same subscription, so they never move
    # it; a new subscription after the previous one ended starts a new one.
    # 0 = none on record, which means no window. Subscriptions already running
    # when this shipped were given 1.0 by the migration (window closed).
    contract_started_at: float = sqlmodel.Field(default=0.0)
    contract_subscription_id: str = sqlmodel.Field(default="")
    # The subscription whose first paid event was last judged for a contract
    # (#441): each subscription is judged once, on that event, so one bought
    # while another ran can never become the contract later.
    contract_checked_subscription_id: str = sqlmodel.Field(default="")
    # Proof of the express consent collected at checkout (issue #441): when
    # the buyer ticked the terms box, and which wording of the withdrawal
    # terms (refunds.WITHDRAWAL_TERMS_VERSION) that box stood for. The latest
    # purchase's; Stripe keeps every session's own record too.
    terms_accepted_at: float = sqlmodel.Field(default=0.0)
    terms_version: str = sqlmodel.Field(default="")
    # Ties an in-app purchase to the account that made it (#581, D7): a random
    # UUID with hyphens (StoreKit requires that form), never derived from the
    # account id. The client passes it as the purchase's account token.
    store_account_token: str = sqlmodel.Field(
        default_factory=lambda: str(uuid.uuid4()), unique=True, index=True
    )
    updated_at: float = sqlmodel.Field(default_factory=time.time)


class StoreSubscription(sqlmodel.SQLModel, table=True):
    """One subscription, in one store, as that store last reported it (#482).

    A cache of the store's state, written only by
    ``subscriptions.apply_store_state``. An account can hold several rows —
    an ended subscription and its successor, or two bought at once — and the
    plan in force comes from all of them (``entitlements.governing_row``).
    Statuses use Stripe's vocabulary in every store (D4).
    """

    __tablename__ = "store_subscription"
    __table_args__ = (
        sqlalchemy.UniqueConstraint(
            "store", "external_id", name="uq_store_subscription_store_external_id"),
    )

    id: int | None = sqlmodel.Field(default=None, primary_key=True)
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id", index=True)
    # "stripe", "app_store" or "play".
    store: str
    # Stripe subscription id; Apple originalTransactionId; Play purchase token.
    external_id: str
    # Stripe customer id; "" for the app stores. Indexed: webhooks name it.
    customer_id: str = sqlmodel.Field(default="", index=True)
    # Stripe price lookup key, or the store's product id (plans.store_product_id).
    product_id: str = sqlmodel.Field(default="")
    # Plan this subscription grants while ``status`` is live: a plans.py id.
    plan: str = sqlmodel.Field(default="free")
    # Store status in Stripe's vocabulary ("active", "past_due", "canceled", …).
    status: str = sqlmodel.Field(default="none")
    # End of the paid period, unix seconds. Access is granted up to this instant
    # even after a cancellation, which is what "cancel at period end" means.
    current_period_end: float = sqlmodel.Field(default=0.0)
    cancel_at_period_end: bool = sqlmodel.Field(default=False)
    # A tier change agreed now and applied later, for this subscription — a
    # downgrade waits for the paid period to end (issue #153). "" = nothing.
    pending_plan: str = sqlmodel.Field(default="")
    # When the pending change takes effect, unix seconds.
    pending_plan_at: float = sqlmodel.Field(default=0.0)
    # When the pending change was last read from Stripe, unix seconds: taken
    # before the read, so an answer read earlier never replaces one read later
    # (U1R3). Schedule events are only a signal to read it again.
    schedule_checked_at: float = sqlmodel.Field(default=0.0)
    # The last store event applied to this row, and its store timestamp: the
    # ordering guard, per subscription (D3).
    last_event_id: str = sqlmodel.Field(default="")
    last_event_at: float = sqlmodel.Field(default=0.0)
    # "production" / "sandbox" for the app stores, "" for Stripe.
    environment: str = sqlmodel.Field(default="")
    created_at: float = sqlmodel.Field(default_factory=time.time)
    updated_at: float = sqlmodel.Field(default_factory=time.time)


class PlanGrant(sqlmodel.SQLModel, table=True):
    """A plan given for a limited time, with no payment behind it (#718).

    ``source`` says why it was given: ``"trial"`` for the trial a new account
    starts with (``src.billing.grants``). The unique ``(user_info_id, source)``
    is what makes each kind of grant once per account. A grant is in force
    while ``starts_at <= now < ends_at``, and only ever raises the plan
    (``entitlements.plan_state``): it never lowers a paid one.
    """

    __tablename__ = "plan_grant"
    __table_args__ = (
        sqlalchemy.UniqueConstraint(
            "user_info_id", "source", name="uq_plan_grant_user_info_id_source"),
    )

    id: int | None = sqlmodel.Field(default=None, primary_key=True)
    user_info_id: int = sqlmodel.Field(
        foreign_key="userinfo.id", ondelete="CASCADE", index=True
    )
    # The plans.py id granted.
    plan: str
    source: str
    # Unix seconds, server clock. In force from ``starts_at`` up to, not
    # including, ``ends_at``.
    starts_at: float
    ends_at: float
    created_at: float = sqlmodel.Field(default_factory=time.time)
    # When the e-mails about the grant were sent, unix seconds; 0 = not yet.
    reminder_sent_at: float = sqlmodel.Field(default=0.0)
    ended_notice_sent_at: float = sqlmodel.Field(default=0.0)


class SubscriptionRefund(sqlmodel.SQLModel, table=True):
    """The refund of one subscription's unused period (issue #441).

    One row per subscription, created only once its cancellation has landed,
    and claimed under the account's lock before Stripe is asked, so a
    withdrawal and a deletion — or two taps — cannot both refund:

    * ``pending`` — being refunded, or a transient failure left it to retry.
      ``lease_until`` in the future means a request holds it (``claim_token``).
    * ``done`` — refunded (``refunded`` may be 0: nothing was left).
    * ``owed`` — ``owed`` cents could not be refunded automatically: Stripe
      refused for good, there was no payment, or part was paid from the
      balance. **Final for the app**: never sent to Stripe again. The owner
      refunds it by hand and marks it settled.
    * ``settled`` — the owner settled an owed refund. Kept, so the
      subscription can never be refunded again.

    Deliberately not keyed to ``userinfo``: an owed refund must survive the
    account's deletion. It holds only Stripe identifiers, amounts, a reason and
    timestamps (docs/BILLING.md, "Owed refunds").
    """

    __tablename__ = "subscription_refund"

    subscription_id: str = sqlmodel.Field(primary_key=True)
    customer_id: str = sqlmodel.Field(default="", index=True)
    state: str = sqlmodel.Field(default="pending")
    # The start of the contract the subscription was, for the window check of
    # a refund completed late.
    contract_started_at: float = sqlmodel.Field(default=0.0)
    # Bumped when the provider saw the key with other parameters, so the next
    # try has a new key; never after a timeout, whose request may yet have
    # succeeded under the old one.
    attempt: int = sqlmodel.Field(default=0)
    # Frozen at the first computation (-1 = not yet): what the unused period
    # is owed, and how it splits — to the card now, and owed by hand.
    amount: int = sqlmodel.Field(default=-1)
    to_refund: int = sqlmodel.Field(default=-1)
    owed: int = sqlmodel.Field(default=0)
    # What the credit note refunded.
    refunded: int = sqlmodel.Field(default=0)
    currency: str = sqlmodel.Field(default="")
    # The invoice refunded — the contract's, frozen with the amount, so a
    # retry can never refund a later invoice.
    invoice_id: str = sqlmodel.Field(default="")
    credit_note_id: str = sqlmodel.Field(default="")
    # The refund the credit note made, so a refund that fails after it was
    # created (``refund.failed``) is matched to this row. Cleared once such a
    # failure is recorded, so a redelivered event changes nothing.
    refund_id: str = sqlmodel.Field(default="", index=True)
    # The refund whose failure was recorded (R6-1): Stripe reports one failure
    # in several events, and the later ones are answered "already recorded"
    # rather than as a refund that is not ours.
    failed_refund_id: str = sqlmodel.Field(default="", index=True)
    reason: str = sqlmodel.Field(default="")
    # When the withdrawal or deletion was asked for — frozen on the row
    # before anything is cancelled — and when the cancellation was last
    # attempted (the late-landing bound runs from there).
    requested_at: float = sqlmodel.Field(default=0.0)
    cancel_attempted_at: float = sqlmodel.Field(default=0.0)
    # Bumped by every write, so an admin settle can fence on "nothing
    # changed since I read it" — a token alone is "" before and after a claim.
    version: int = sqlmodel.Field(default=0)
    # Fencing: only the current claim may write the result.
    claim_token: str = sqlmodel.Field(default="")
    lease_until: float = sqlmodel.Field(default=0.0)
    settled_at: float = sqlmodel.Field(default=0.0)
    created_at: float = sqlmodel.Field(default_factory=time.time)
    updated_at: float = sqlmodel.Field(default_factory=time.time)


class UserUsage(sqlmodel.SQLModel, table=True):
    """Running total of bytes stored under ``data/users/{id}/`` for one user."""

    id: int | None = sqlmodel.Field(default=None, primary_key=True)
    user_info_id: int = sqlmodel.Field(
        foreign_key="userinfo.id", unique=True, index=True
    )
    storage_bytes: int = sqlmodel.Field(default=0)
    # When the counter was last reconciled against the real filesystem tree.
    reconciled_at: float = sqlmodel.Field(default=0.0)
    updated_at: float = sqlmodel.Field(default_factory=time.time)
