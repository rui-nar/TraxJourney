"""Billing REST endpoints — plans, entitlements and Stripe checkout (issue #121).

Routes:
    GET  /api/billing/plans       — public plan catalogue (what the pricing UI renders)
    GET  /api/billing/me          — the caller's plan, limits and current usage
    POST /api/billing/checkout    — start a subscription purchase → provider URL
    POST /api/billing/change-plan — move a live subscription to another tier → URL
    POST /api/billing/portal      — open the provider's billing portal → URL
    GET  /api/billing/withdraw    — what withdrawing now would refund (#441)
    POST /api/billing/withdraw    — cancel now + pro-rata refund, inside 14 days
    POST /api/billing/webhook     — provider callbacks (signature-verified, no auth)

A deployment that has not configured a payment provider does not sell anything:
``/plans`` and ``/me`` still answer (reporting ``billing_enabled: false`` and no
limits) so the client can render "self-hosted, everything unlocked" without a
special case, and the payment routes 404. That is the self-hosting promise on
the landing page, enforced in code.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from api.deps import get_current_user
from models.billing import StoreSubscription, Subscription, SubscriptionRefund
from models.db import get_session
from models.user import UserInfo
from src.billing import play_store
from src.billing import subscriptions as subs
from src.billing.app_store import get_app_store
from src.billing.entitlements import (
    billing_enabled,
    brand_mark_removable,
    duplicate,
    governing_row,
    limits_for_user,
    pending_to_show,
    plan_display_name,
    plan_from_subscription,
    plan_state,
    project_count,
    quotas_enforced,
    storage_used,
    store_rows,
    subscription_is_live,
)
from src.billing.gateway import GatewayError, get_gateway
from src.billing.grants import trial_row
from src.billing.over_plan import reasons as over_plan_reasons
from src.billing.plans import (
    APP_STORE,
    FREE,
    PAID_PLANS,
    PLAY,
    STRIPE,
    catalogue,
    store_product_id,
)
from src.billing.refunds import (
    withdrawal_window_closes_at,
    withdrawal_window_open,
)
from src.billing.webhook_events import (
    schedule_update_from_event,
    subscription_update_from_event,
)
from src.billing.withdrawal import (
    APPLIED,
    FINAL,
    PENDING,
    RECORDED,
    AccountGone,
    NotEligible,
    RefundInProgress,
    finish_pending,
    ledger_state,
    pending_refunds,
    record_refund_failure,
    refund_quote,
    request_withdrawal,
    settle,
)
from src.utils.logging import get_logger

_log = get_logger(__name__)

router = APIRouter(prefix="/api/billing", tags=["billing"])

# Where the provider sends the browser back to. Same var as the Strava OAuth
# callbacks and the invite links (api/strava.py, api/members.py).
_FRONTEND_ORIGIN = os.environ.get("FRONTEND_ORIGIN", "http://localhost:5500")

# Bounds the webhook body, read before its signature is checked (U4R2-1). The
# events this server acts on carry one subscription or one checkout session,
# a few KiB each; the cap leaves room for anything else Stripe sends.
_WEBHOOK_BODY_MAX = 256 * 1024


# ── Response schemas ──────────────────────────────────────────────────────────

class PlanOut(BaseModel):
    id: str = Field(description='Plan id — "free", "tier_1", "tier_2", "tier_3"')
    name: str
    price_label: str = Field(description="Human-readable price, e.g. '€5 / month'")
    limits: dict = Field(
        description="max_projects / max_storage_bytes / max_trip_days; "
                    "null = unlimited"
    )
    features: list[str]
    purchasable: bool = Field(
        default=False,
        description="True when this deployment sells this plan right now: a paid "
                    "plan on a deployment with billing on. The landing page only "
                    "quotes a price from a plan that is purchasable",
    )
    store_products: dict = Field(
        default_factory=dict,
        description='Its product id in each app store, {"app_store": id, '
                    '"play": id}; empty for the free plan',
    )


class UsageOut(BaseModel):
    projects: int = Field(description="Trips the user owns")
    storage_bytes: int = Field(description="Bytes stored, as last accounted")


class SubscriptionOut(BaseModel):
    """One subscription of the account, in any store (#482)."""

    store: str = Field(description='"stripe", "app_store" or "play"')
    plan: str
    plan_name: str
    status: str = Field(description="Status in Stripe's vocabulary")
    current_period_end: float = Field(description="Unix seconds")
    cancel_at_period_end: bool
    pending_plan: str = Field(description="Tier it switches to later, or empty")
    pending_plan_at: float = Field(description="When; unix seconds, 0 if none")
    product_id: str = Field(description="Stripe lookup key, or the store's product id")


class TrialOut(BaseModel):
    """The account's trial while it runs (#718)."""

    plan: str
    plan_name: str
    ends_at: float = Field(description="When it ends; unix seconds")


class BillingMeOut(BaseModel):
    billing_enabled: bool = Field(
        description="False on self-hosted instances — the client hides all "
                    "billing UI and never shows a paywall"
    )
    quotas_enforced: bool = Field(
        description="False while limits are measured but not enforced"
    )
    plan: str
    plan_name: str = Field(description="Display name of the plan in force")
    status: str = Field(description="Provider status, or 'none'")
    cancel_at_period_end: bool
    current_period_end: float = Field(description="Unix seconds; 0 when not subscribed")
    admin_override: bool = Field(description="Plan was granted by an operator")
    pending_plan: str = Field(
        default="",
        description="Tier this subscription switches to at the end of the paid "
                    "period; empty when nothing is scheduled",
    )
    pending_plan_name: str = Field(
        default="", description="Display name of `pending_plan`, or empty"
    )
    pending_plan_at: float = Field(
        default=0.0, description="When the pending change applies; unix seconds"
    )
    withdrawal_open: bool = Field(
        default=False,
        description="True while withdrawing refunds the unused part of the "
                    "current period — until the end of the 14th day (UTC) "
                    "after the current subscription started, or later for a "
                    "withdrawal asked for in time — and it has not been "
                    "withdrawn from yet",
    )
    withdrawal_closes_at: float = Field(
        default=0.0,
        description="The first instant the window is closed (midnight UTC), "
                    "unix seconds; 0 when no subscription start is on record",
    )
    limits: dict
    usage: UsageOut
    store: str = Field(
        default="",
        description='Store of the subscription that decides the plan: "stripe", '
                    '"app_store", "play", or empty when there is none',
    )
    subscriptions: list[SubscriptionOut] = Field(
        default_factory=list,
        description="Every subscription that is in force (live, unpaid or "
                    "paused) or still grants a plan, the one deciding the "
                    "plan first",
    )
    duplicate: bool = Field(
        default=False,
        description="True when more than one subscription will renew: the user "
                    "is paying twice, and each is managed where it was bought",
    )
    purchase_channels: list[str] = Field(
        default_factory=list,
        description='Stores this server can sell through right now, among '
                    '"stripe", "app_store" and "play"',
    )
    store_account_token: str = Field(
        default="",
        description="Ties an in-app purchase to this account; empty when "
                    "billing is off",
    )
    portal_available: bool = Field(
        default=False,
        description="True when the billing portal has something to show: a "
                    "Stripe customer and at least one Stripe subscription, live "
                    "or ended",
    )
    trial: TrialOut | None = Field(
        default=None,
        description="The account's trial while it runs; null when there is "
                    "none, it has ended, or billing is off",
    )
    trial_grants_plan: bool = Field(
        default=False,
        description="True when the plan in force comes from the trial, not "
                    "from a subscription or an operator's grant",
    )
    trial_ended_at: float = Field(
        default=0.0,
        description="When the account's trial ended, unix seconds; 0 when it "
                    "has none or it is still running",
    )
    over_plan: bool = Field(
        default=False,
        description="True when `over_plan_reasons` is not empty: the account "
                    "holds more than its plan covers",
    )
    over_plan_reasons: list[str] = Field(
        default_factory=list,
        description='Limits of the plan in force the account holds more than, '
                    'in order, among "projects", "storage" and "trip_days" '
                    '(at least one owned trip is longer than the plan allows). '
                    '"projects" and "storage" pause every add; "trip_days" '
                    'pauses adding to the trips that are too long. '
                    'Empty while quotas are not enforced',
    )
    subscribed_plan: str = Field(
        default=FREE,
        description="The plan a subscription grants right now, \"free\" when "
                    "none does. During a trial it can be weaker than `plan`; "
                    "it is the plan the account pays for",
    )
    brand_mark_removable: bool = Field(
        default=False,
        description="True when the account may export posters, videos and "
                    "share images without the TraxJourney mark: a paid plan "
                    "of its own (a trial alone does not count), or billing off",
    )


class CheckoutOut(BaseModel):
    url: str = Field(description="Provider-hosted page to redirect the browser to")


class WebhookAck(BaseModel):
    received: bool
    applied: bool


# ── Helpers ───────────────────────────────────────────────────────────────────

def _require_gateway():
    gateway = get_gateway()
    if gateway is None:
        # 404, not 403: on a self-hosted instance this endpoint genuinely does
        # not exist, and saying so leaks nothing.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Billing is not enabled"
        )
    return gateway


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/plans", response_model=list[PlanOut], summary="List plans")
def list_plans():
    """Public plan catalogue — no authentication, so the landing page can use it.

    A self-hosted deployment still answers with the default catalogue, so
    ``purchasable`` is what tells a client whether any of these prices is real
    here (issue #432: the landing page must not quote a price nobody charges).
    """
    selling = billing_enabled()
    return [
        {**entry, "purchasable": selling and entry["id"] in PAID_PLANS,
         "store_products": _store_products(entry["id"])}
        for entry in catalogue()
    ]


def _store_products(plan: str) -> dict:
    """A paid plan's fixed product id in each app store (D5); {} for free."""
    if plan not in PAID_PLANS:
        return {}
    return {APP_STORE: store_product_id(APP_STORE, plan),
            PLAY: store_product_id(PLAY, plan)}


@router.get("/me", response_model=BillingMeOut, summary="Current plan and usage")
def billing_me(current_user: Annotated[dict, Depends(get_current_user)]):
    user_info_id = int(current_user["sub"])
    now = time.time()
    selling = billing_enabled()
    if selling:
        _ensure_account_row(user_info_id)
    with get_session() as sess:
        row = subs.get_subscription(sess, user_info_id)
        rows = store_rows(sess, user_info_id)
        governing = governing_row(rows, now)
        state = plan_state(sess, user_info_id, now)
        plan = state.plan
        limits = limits_for_user(sess, user_info_id, now)
        removable = brand_mark_removable(sess, user_info_id, now)
        usage = UsageOut(
            projects=project_count(sess, user_info_id),
            storage_bytes=storage_used(sess, user_info_id),
        )
        ledger = ledger_state(sess, row.contract_subscription_id if row else "")
        # With billing off nothing about a trial is shown (Decision 10), and
        # the over-plan reasons only while they refuse something (Decision 7).
        trial = trial_row(sess, user_info_id) if selling else None
        over = ([r.resource for r in over_plan_reasons(sess, user_info_id,
                                                       plan=plan, now=now)]
                if quotas_enforced() else [])
    # Every field that described "the" subscription now describes the one
    # deciding the plan (#482, D2). A scheduled change to the plan already in
    # force says nothing worth showing — it would read as "switching to the
    # tier you are on".
    pending, pending_at = pending_to_show(governing, now)
    if pending == plan:
        pending, pending_at = "", 0.0
    return BillingMeOut(
        billing_enabled=selling,
        quotas_enforced=quotas_enforced(),
        plan=plan,
        plan_name=plan_display_name(plan),
        status=(governing.status if governing else "none"),
        cancel_at_period_end=bool(governing.cancel_at_period_end) if governing else False,
        current_period_end=(governing.current_period_end if governing else 0.0),
        admin_override=bool(row.admin_override_plan) if row else False,
        pending_plan=pending,
        pending_plan_name=plan_display_name(pending) if pending else "",
        pending_plan_at=pending_at,
        withdrawal_open=_withdrawal_offered(row, ledger, now),
        withdrawal_closes_at=(
            withdrawal_window_closes_at(row.contract_started_at) if row else 0.0
        ),
        limits=limits.as_dict(),
        usage=usage,
        store=(governing.store if governing else ""),
        subscriptions=_subscriptions_out(rows, governing, now),
        duplicate=duplicate(rows),
        purchase_channels=_purchase_channels(selling),
        store_account_token=(row.store_account_token if selling and row else ""),
        # A customer alone is not enough: one is created before the first
        # checkout (D8), and an abandoned checkout leaves nothing behind it.
        portal_available=bool(
            selling and row is not None and row.provider_customer_id
            and any(r.store == STRIPE for r in rows)),
        trial=(TrialOut(plan=trial.plan, plan_name=plan_display_name(trial.plan),
                        ends_at=trial.ends_at)
               if trial is not None and trial.starts_at <= now < trial.ends_at
               else None),
        trial_grants_plan=state.from_trial,
        trial_ended_at=(trial.ends_at
                        if trial is not None and trial.ends_at <= now else 0.0),
        over_plan=bool(over),
        over_plan_reasons=over,
        subscribed_plan=state.subscribed_plan,
        brand_mark_removable=removable,
    )


def _purchase_channels(selling: bool) -> list[str]:
    """The stores whose purchase route answers here (#581, D10): Stripe while
    billing is on, each app store once its configuration is complete too."""
    if not selling:
        return []
    channels = [STRIPE]
    if get_app_store() is not None:
        channels.append(APP_STORE)
    if play_store.configured():
        channels.append(PLAY)
    return channels


def _subscriptions_out(rows: list[StoreSubscription], governing, now: float
                       ) -> list[SubscriptionOut]:
    """The subscriptions worth showing: in force, or still granting a plan.

    In force is wider than live: an ``unpaid`` or ``paused`` subscription
    grants nothing, but the store still holds it and would refuse a second
    purchase, so the client must offer to manage it rather than to buy (I1-3).
    Readers that need "live" filter by status themselves.

    The one deciding the plan first, then the most recently updated.
    """
    shown = [r for r in rows
             if (r.status or "") in subs.IN_FORCE_STATUSES
             or plan_from_subscription(r.plan, r.status, r.current_period_end,
                                       now) != FREE]
    shown.sort(key=lambda r: (r is not governing, -(r.updated_at or 0.0)))
    out = []
    for r in shown:
        pending, pending_at = pending_to_show(r, now)
        out.append(SubscriptionOut(
            store=r.store, plan=r.plan, plan_name=plan_display_name(r.plan),
            status=r.status, current_period_end=r.current_period_end,
            cancel_at_period_end=bool(r.cancel_at_period_end),
            pending_plan=pending, pending_plan_at=pending_at,
            product_id=r.product_id,
        ))
    return out


def _ensure_account_row(user_info_id: int) -> None:
    """Give the account its billing row, and so its store token, now (D10).

    Every account then has a token before its first in-app purchase. Under the
    account's lock: an account deleted meanwhile gets no row — that would be
    billing state for an account that no longer exists (#429).
    """
    with get_session() as sess:
        if subs.get_subscription(sess, user_info_id) is not None:
            return
    with get_session() as sess:
        subs.lock_account(sess, user_info_id)
        if sess.get(UserInfo, user_info_id) is None:
            sess.rollback()
            _log.warning("Billing: account %s is gone — no billing row created",
                         user_info_id)
            return
        if subs.get_subscription(sess, user_info_id) is None:
            sess.add(Subscription(user_info_id=user_info_id))
            sess.commit()
        else:
            sess.rollback()


class CheckoutBody(BaseModel):
    plan: Optional[str] = Field(
        default=None,
        description="Paid plan to buy — 'tier_1', 'tier_2' or 'tier_3'. "
                    "Defaults to the entry tier.",
    )
    return_path: Optional[str] = Field(
        default=None,
        description="Client route to come back to, e.g. '/settings'. Relative "
                    "paths only — anything else falls back to the default.",
    )


class PortalBody(BaseModel):
    return_path: Optional[str] = Field(
        default=None,
        description="Client route to come back to, e.g. '/settings'. Relative "
                    "paths only — anything else falls back to the default.",
    )


def _return_url(return_path: Optional[str], suffix: str) -> str:
    """Build an absolute return URL, refusing anything that isn't a local path.

    The path comes from the client and is handed to the payment provider as a
    redirect target, so an absolute URL here would be an open redirect.
    """
    path = return_path or "/settings"
    if not path.startswith("/") or path.startswith("//"):
        path = "/settings"
    return f"{_FRONTEND_ORIGIN}{path}{suffix}"


#: Told to the client when a subscription bought in another store is live: it
#: is changed where it was bought (#581, D8).
SUBSCRIBED_ELSEWHERE = "subscribed_elsewhere"


@router.post("/checkout", response_model=CheckoutOut, summary="Start a subscription")
def create_checkout(
    body: CheckoutBody,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Open a Stripe checkout page (#121; #482, D8).

    1. Refuse while any subscription of the account is live, in any store.
    2. Make sure the account has its Stripe customer: created at Stripe if not,
       then stored under the account's lock, keeping one stored meanwhile.
    3. Expire that customer's open checkout pages, so a second tab dies
       instead of becoming a second subscription.
    4. Open the session for that customer.

    Stripe is never called while the lock is held (issue #429).
    """
    gateway = _require_gateway()
    user_info_id = int(current_user["sub"])
    # Default to the entry tier so a client that predates multiple plans (or an
    # upgrade prompt with nothing better to suggest) still buys something valid.
    plan = (body.plan or PAID_PLANS[0]).strip()
    if plan not in PAID_PLANS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"'{plan}' is not a plan that can be bought",
        )
    with get_session() as sess:
        user = sess.get(UserInfo, user_info_id)
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")
        email = user.email
        row = subs.get_subscription(sess, user_info_id)
        customer_id = row.provider_customer_id if row else ""
        # Checkout in subscription mode always creates a *new* subscription — it
        # never replaces one. Without this a subscriber tapping a different tier
        # in the plan picker ends up paying for two (issue #163). Changing tier
        # is the billing portal's job; see docs/BILLING.md.
        #
        # Only a live subscription blocks: one that is cancelled but still inside
        # its paid period is someone choosing their next plan, not double-buying,
        # and refusing them would mean waiting for the period to end. Every
        # subscription counts, not just the one deciding the plan (#482).
        live = sorted({r.store for r in store_rows(sess, user_info_id)
                       if subscription_is_live(r.status or "")})

    if STRIPE in live:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You already have an active subscription — change your plan "
                   "from the billing portal.",
        )
    if live:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": "You already have an active subscription, bought in "
                          "the app. Change or cancel it where you bought it.",
                "code": SUBSCRIBED_ELSEWHERE,
                "store": live[0],
            },
        )

    try:
        if not customer_id:
            customer_id = _store_customer(
                user_info_id, gateway.ensure_customer(user_info_id, email))
        gateway.expire_open_checkouts(customer_id)
        result = gateway.create_checkout_session(
            user_info_id=user_info_id,
            plan=plan,
            email=email,
            customer_id=customer_id,
            success_url=_return_url(body.return_path, "?checkout=success"),
            cancel_url=_return_url(body.return_path, "?checkout=cancelled"),
            terms_url=f"{_FRONTEND_ORIGIN}/terms",
        )
    except GatewayError as exc:
        _log.warning("Checkout failed for user %s: %s", user_info_id, exc)
        raise HTTPException(status_code=502, detail="Could not start checkout")

    # The page is handed out only if the account survived the Stripe calls
    # (issue #429): a deletion can commit meanwhile, and a page left payable
    # for it starts a subscription nobody can cancel from the app. Under the
    # account's lock, so a deletion still committing is waited for.
    with get_session() as sess:
        subs.lock_account(sess, user_info_id)
        still_there = sess.get(UserInfo, user_info_id) is not None
        sess.rollback()
    if not still_there:
        _abandon_checkout(gateway, result.get("session_id") or "", user_info_id)
        raise HTTPException(status_code=404, detail="User not found")

    return CheckoutOut(url=result.get("url") or "")


def _store_customer(user_info_id: int, created: str) -> str:
    """Record the customer just created at Stripe; return the account's one.

    Under the account's lock, and only if the account survived the Stripe call
    (issue #429): writing the row of a deleted account re-creates billing
    state, which the webhook safety net would then take for a live account's
    purchase. A customer stored meanwhile (another tab) is kept: by the
    idempotency key it is the same one.
    """
    with get_session() as sess:
        subs.lock_account(sess, user_info_id)
        if sess.get(UserInfo, user_info_id) is None:
            sess.rollback()
            raise HTTPException(status_code=404, detail="User not found")
        # Not get_or_create: it commits a new row on its own, which would let
        # go of the lock before the customer is written.
        row = (subs.get_subscription(sess, user_info_id)
               or Subscription(user_info_id=user_info_id))
        if row.provider_customer_id:
            kept = row.provider_customer_id
            sess.rollback()
            return kept
        row.provider_customer_id = created
        sess.add(row)
        sess.commit()
    return created


def _abandon_checkout(gateway, session_id: str, user_info_id: int) -> None:
    """Expire a checkout opened for an account deleted before it was handed out.

    Best effort: if it cannot be expired and is paid anyway, the purchase
    names a deleted account and a customer nobody holds, which the webhook
    cancels on arrival (see :func:`_cancel_orphan`).
    """
    _log.warning("Checkout %s outlived account %s — expiring it",
                 session_id or "(no id)", user_info_id)
    try:
        gateway.expire_checkout_session(session_id)
    except GatewayError as exc:
        _log.warning("Could not expire checkout %s: %s — the webhook cancels "
                     "it if it is ever paid", session_id, exc)


class ChangePlanBody(BaseModel):
    plan: str = Field(
        description="Plan to move to — 'tier_1'..'tier_3', or 'free' to cancel."
    )
    return_path: Optional[str] = Field(
        default=None,
        description="Client route to come back to, e.g. '/settings/plan'. "
                    "Relative paths only — anything else falls back to the default.",
    )


#: Told to the client in the 409 body so it can retry on ``/checkout`` rather
#: than showing a dead end. There is nothing to *change* when nothing is running.
NOT_SUBSCRIBED = "not_subscribed"

#: The running subscription was bought in an app store, where it is changed.
MANAGED_IN_STORE = "managed_in_store"


@router.post("/change-plan", response_model=CheckoutOut,
             summary="Move an existing subscription to another plan")
def change_plan(
    body: ChangePlanBody,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Switch tier without buying a second subscription (issue #153).

    ``/checkout`` cannot do this — in subscription mode it always creates a new
    subscription, which is why it refuses a live subscriber (issue #163). This
    route hands the change to the provider's hosted flow, so the prorated
    amount, tax and any re-authentication are shown and handled where they are
    already correct. Nothing is written here: the change comes back as a
    ``customer.subscription.updated`` webhook like every other state change.
    """
    gateway = _require_gateway()
    user_info_id = int(current_user["sub"])
    plan = (body.plan or "").strip()
    if plan != FREE and plan not in PAID_PLANS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"'{plan}' is not a plan that can be switched to",
        )

    with get_session() as sess:
        row = subs.get_subscription(sess, user_info_id)
        # The subscription to move: the one deciding the plan among those
        # still running (#482). A cancelled one still inside its period may
        # rank higher, but there is nothing left in it to change.
        target = governing_row([r for r in store_rows(sess, user_info_id)
                                if subscription_is_live(r.status or "")])
        store = target.store if target else ""
        customer_id = ((target.customer_id if target else "")
                       or (row.provider_customer_id if row else ""))
        subscription_id = target.external_id if target else ""
        live = target is not None
        # Compared with the subscription being changed, not the plan in force
        # (U1R1-2): an unpaid higher tier still in its period, or an admin
        # comp, can decide the plan while this one is a different tier.
        current_plan = target.plan if target else ""

    # A plan bought in an app store is changed in that store (#581, D9).
    if store and store != STRIPE:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": "Your plan was bought in the app. Change it where "
                          "you bought it.",
                "code": MANAGED_IN_STORE,
                "store": store,
            },
        )

    # Only a *live* subscription can be moved. Someone who cancelled but is still
    # inside their paid period has nothing running to change; buying again is the
    # right path for them, and the client retries on /checkout when it sees this.
    #
    # Flat bodies with a top-level ``code``, like the 402 quota refusal in
    # api/router.py — HTTPException would nest them under ``detail``, and the
    # client already knows how to read this shape.
    if not (live and customer_id and subscription_id):
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": "No running subscription to change — subscribe first.",
                "code": NOT_SUBSCRIBED,
            },
        )
    if plan == current_plan:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": "You are already on that plan.",
                "code": "already_on_plan",
            },
        )

    try:
        result = gateway.create_plan_change_session(
            customer_id=customer_id,
            subscription_id=subscription_id,
            plan=plan,
            return_url=_return_url(body.return_path, ""),
        )
    except GatewayError as exc:
        _log.warning("Plan change failed for user %s: %s", user_info_id, exc)
        raise HTTPException(status_code=502, detail="Could not start the plan change")

    return CheckoutOut(url=result.get("url") or "")


@router.post("/portal", response_model=CheckoutOut, summary="Open the billing portal")
def create_portal(
    body: PortalBody,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    gateway = _require_gateway()
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = subs.get_subscription(sess, user_info_id)
        customer_id = row.provider_customer_id if row else ""
    if not customer_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No billing account yet — subscribe first",
        )
    try:
        result = gateway.create_portal_session(
            customer_id=customer_id,
            return_url=_return_url(body.return_path, ""),
        )
    except GatewayError as exc:
        _log.warning("Portal failed for user %s: %s", user_info_id, exc)
        raise HTTPException(status_code=502, detail="Could not open the billing portal")
    return CheckoutOut(url=result.get("url") or "")


# ── Withdrawal (issue #441) ───────────────────────────────────────────────────

#: Codes, in a flat body like ``not_subscribed`` above.
WITHDRAWAL_WINDOW_CLOSED = "withdrawal_window_closed"
REFUND_FAILED = "refund_failed"
REFUND_IN_PROGRESS = "refund_in_progress"


class WithdrawalQuoteOut(BaseModel):
    amount_cents: int = Field(description="Estimated refund to the card, "
                                          "smallest currency unit")
    owed_cents: int = Field(default=0, description="Estimated part that cannot "
                            "go back to the card (paid from the Stripe balance, "
                            "say) and would be refunded by hand")
    currency: str = Field(description="ISO currency code, lower case, e.g. 'eur'")
    closes_at: float = Field(description="When the window closes, unix seconds")


class WithdrawalOut(BaseModel):
    refunded_cents: int = Field(description="Refunded, smallest currency unit")
    currency: str
    owed_cents: int = Field(
        default=0,
        description="Owed but not refundable automatically; recorded, and "
                    "refunded by hand",
    )


def _withdrawal_offered(row: Subscription | None, ledger: str, now: float) -> bool:
    """Whether the app offers "Withdraw and get a refund" right now.

    While the contract's window is open, or — after it — while a refund whose
    cancellation already landed is still pending, so a failed refund can be
    retried. Never once the contract's refund is done, owed or settled, whoever
    made it: that includes a refund made by an account deletion that was then
    refused.
    """
    if row is None or not billing_enabled() or not row.contract_subscription_id:
        return False
    if ledger in FINAL:
        return False
    return ledger == PENDING or withdrawal_window_open(row.contract_started_at, now)


def _no_subscription() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": "There is no subscription to withdraw from.",
                 "code": NOT_SUBSCRIBED},
    )


def _window_closed() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={
            "detail": "The 14-day withdrawal period for this subscription has "
                      "ended, so there is no refund. You can still cancel from "
                      "the billing portal: your plan then stays until the end "
                      "of the period you paid for, and is not renewed.",
            "code": WITHDRAWAL_WINDOW_CLOSED,
        },
    )


def _in_progress() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": "Your refund is already being processed. Please "
                           "check again in a few minutes.",
                 "code": REFUND_IN_PROGRESS},
    )


@dataclass(frozen=True)
class _Target:
    customer_id: str
    #: The current contract's subscription, when it may be withdrawn from now:
    #: its window is open, or its refund is already in the ledger.
    subscription_id: str
    contract_start: float
    closes_at: float
    #: Its ledger state ("" = none yet).
    ledger: str
    #: Pending refunds of earlier contracts, to finish too.
    others: int


def _withdrawal_target(user_info_id: int, now: float):
    """What a withdrawal would act on, or the 409 refusing it. Writes nothing.

    The current contract's subscription while its window is open (or its
    refund is in the ledger); and every pending refund of an earlier contract
    of the customer — a cancellation that landed in time is owed its refund
    whatever was bought since.
    """
    with get_session() as sess:
        row = subs.get_subscription(sess, user_info_id)
        if row is None or not (row.contract_subscription_id
                               or subs.stripe_rows(sess, user_info_id)):
            return _no_subscription()
        subscription_id = row.contract_subscription_id
        ledger = ledger_state(sess, subscription_id)
        current = bool(subscription_id) and (
            ledger != "" or withdrawal_window_open(row.contract_started_at, now))
        others = sum(1 for r in pending_refunds(sess, row.provider_customer_id)
                     if r.subscription_id != subscription_id)
        if not current and not others:
            return _window_closed()
        return _Target(row.provider_customer_id, subscription_id if current else "",
                       row.contract_started_at,
                       withdrawal_window_closes_at(row.contract_started_at),
                       ledger, others)


@router.get("/withdraw", response_model=WithdrawalQuoteOut,
            summary="What withdrawing now would refund")
def withdrawal_quote(current_user: Annotated[dict, Depends(get_current_user)]):
    """Estimate for the confirmation dialog, from the invoice at the provider."""
    gateway = _require_gateway()
    now = time.time()
    target = _withdrawal_target(int(current_user["sub"]), now)
    if isinstance(target, JSONResponse):
        return target
    if not target.subscription_id:
        return _window_closed()
    frozen = {}
    if target.ledger == PENDING:
        # Asked for already: quote on what was frozen with the request.
        with get_session() as sess:
            row = sess.get(SubscriptionRefund, target.subscription_id)
            if row is not None:
                frozen = dict(invoice_id=row.invoice_id, requested_at=row.requested_at)
    try:
        quote = refund_quote(gateway, target.subscription_id, now, **frozen)
    except GatewayError as exc:
        _log.warning("Withdrawal quote failed for %s: %s", target.subscription_id, exc)
        raise HTTPException(status_code=502, detail="Could not reach the billing service")
    return WithdrawalQuoteOut(amount_cents=quote.to_card_cents,
                              owed_cents=quote.owed_cents,
                              currency=quote.currency, closes_at=target.closes_at)


@router.post("/withdraw", response_model=WithdrawalOut,
             summary="Withdraw: cancel now and refund the unused period")
def withdraw(current_user: Annotated[dict, Depends(get_current_user)]):
    """Cancel immediately and refund the unused part, inside the window (#441).

    1. Finish every pending refund of an earlier contract of the customer.
    2. Record the request — ``requested_at`` and the contract's invoice,
       frozen — (:func:`src.billing.withdrawal.request_withdrawal`), then
       cancel the current contract's subscription at Stripe. Unless its
       refund is already final, every retry cancels again: a cancel that
       failed or timed out near the deadline is completed later, as the
       same withdrawal.
    3. Refund through the ledger (:func:`src.billing.withdrawal.settle`).
    4. Record the ended subscription on its own row, under the account's lock.

    Stripe is never called while the lock is held (issue #429's discipline).
    """
    gateway = _require_gateway()
    user_info_id = int(current_user["sub"])
    now = time.time()
    target = _withdrawal_target(user_info_id, now)
    if isinstance(target, JSONResponse):
        return target

    refunds = []
    try:
        if target.others:
            refunds += finish_pending(gateway, user_info_id=user_info_id,
                                      customer_id=target.customer_id, now=now,
                                      skip=target.subscription_id)
        if target.subscription_id:
            if target.ledger not in FINAL:
                # The request is the withdrawal: record it — frozen — before
                # anything is cancelled, then cancel. Every retry cancels
                # again (idempotent: an ended subscription counts as done).
                try:
                    request_withdrawal(
                        gateway, user_info_id=user_info_id,
                        customer_id=target.customer_id,
                        subscription_id=target.subscription_id,
                        contract_start=target.contract_start, requested_at=now)
                except (RefundInProgress, AccountGone):
                    raise
                except GatewayError as exc:
                    _log.warning("Withdrawal: recording %s failed: %s",
                                 target.subscription_id, exc)
                    raise HTTPException(
                        status_code=502,
                        detail="The billing service could not be reached, so "
                               "nothing was cancelled or refunded. Please try "
                               "again in a few minutes.",
                    )
                try:
                    gateway.cancel_subscription(target.subscription_id, target.customer_id)
                except GatewayError as exc:
                    _log.warning("Withdrawal: cancelling %s failed: %s",
                                 target.subscription_id, exc)
                    raise HTTPException(
                        status_code=502,
                        detail="Your withdrawal is recorded, but your subscription "
                               "could not be cancelled yet, so nothing was "
                               "refunded. Please try again in a few minutes — it "
                               "still counts after the 14 days.",
                    )
            refunds.append(settle(
                gateway, user_info_id=user_info_id, customer_id=target.customer_id,
                subscription_id=target.subscription_id,
                contract_start=target.contract_start, requested_at=now, now=now))
    except RefundInProgress:
        return _in_progress()
    except AccountGone:
        raise HTTPException(status_code=404, detail="User not found")
    except NotEligible:
        return _window_closed()
    except GatewayError as exc:
        _log.error("Withdrawal: a refund of account %s failed after its "
                   "cancellation: %s — the user can retry, also after the "
                   "deadline", user_info_id, exc)
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={
                "detail": "Your subscription was cancelled, but the refund "
                          "could not be issued yet. Please try again later — "
                          "it will still be refunded after the 14 days, and "
                          "never twice.",
                "code": REFUND_FAILED,
            },
        )

    if target.subscription_id:
        with get_session() as sess:
            subs.lock_account(sess, user_info_id)
            # What customer.subscription.deleted will say, recorded now on the
            # contract's own row: the cancellation has landed. Waiting for the
            # webhook would show the paid plan on the page the app reloads
            # straight away. No event: it leaves the ordering guard alone.
            if sess.get(UserInfo, user_info_id) is not None and subs.get_store_row(
                    sess, STRIPE, target.subscription_id) is not None and subs.apply_store_state(
                    sess, user_info_id, subs.StoreState(
                        store=STRIPE, external_id=target.subscription_id,
                        plan=FREE, status="canceled", cancel_at_period_end=False,
                        pending_plan="", pending_plan_at=0.0)):
                sess.commit()
            else:
                sess.rollback()  # deleted meanwhile, or no row for it
    refunded = sum(r.amount_cents for r in refunds)
    owed = sum(r.owed_cents for r in refunds)
    currency = next((r.currency for r in refunds if r.currency), "")
    _log.info("Withdrawal: account %s refunded %s %s, owed %s",
              user_info_id, refunded, currency, owed)
    return WithdrawalOut(refunded_cents=refunded, currency=currency, owed_cents=owed)


#: Events announcing a subscription that has just started. One that belongs to
#: no account is cancelled on arrival (see :func:`_cancel_orphan`).
_SUBSCRIPTION_START_TYPES = frozenset({
    "checkout.session.completed",
    "customer.subscription.created",
})


def _cancel_orphan(gateway, update) -> None:
    """Cancel a subscription that started after its account was deleted (#429).

    Deletion expires the customer's open checkouts, but a first purchase has
    no customer until it is paid, so its page cannot be found then. Paying it
    afterwards starts a subscription nobody can cancel from the app. Cancelling
    is idempotent, so the two start events arriving for the same purchase is
    harmless. A provider failure answers 502 so Stripe redelivers the event
    and this is tried again, rather than acknowledging a subscription that
    keeps billing.
    """
    _log.warning(
        "Billing: subscription %s (customer %s) started for deleted account %s "
        "— cancelling it (event %s)",
        update.subscription_id, update.customer_id, update.user_info_id,
        update.event_id,
    )
    try:
        if update.customer_id:
            gateway.cancel_all_for_customer(update.customer_id)
        elif update.subscription_id:
            gateway.cancel_subscription(update.subscription_id)
    except GatewayError as exc:
        _log.warning("Billing: could not cancel orphaned subscription %s: %s",
                     update.subscription_id, exc)
        raise HTTPException(status_code=502, detail="Could not cancel the subscription")


@router.post("/webhook", response_model=WebhookAck, summary="Provider webhook")
async def webhook(request: Request):
    """Apply a provider event.

    Verification is on the raw body — re-serialising the JSON would change the
    bytes the signature was computed over. Anything we do not act on is still
    answered 2xx: a non-2xx makes the provider retry an event forever.

    Only the body is read here, on the event loop, and no further than
    :data:`_WEBHOOK_BODY_MAX` (413 beyond it), since nobody is authenticated
    yet (U4R2-1). Everything after it runs in the threadpool: it can wait up
    to ``busy_timeout`` for an account's write lock and call Stripe, and doing
    either on the loop would stall every other async endpoint meanwhile
    (issue #429).
    """
    gateway = _require_gateway()
    payload = await _read_capped(request)
    signature = request.headers.get("stripe-signature", "")
    return await run_in_threadpool(_handle_webhook, gateway, payload, signature)


async def _read_capped(request: Request) -> bytes:
    """The body, or 413 as soon as it passes :data:`_WEBHOOK_BODY_MAX`.

    A declared length over the cap is refused before anything is read; an
    undeclared one is read as a stream and refused once past it, as
    ``api.auth.apple_callback`` does. Logged: Stripe retries a refused event,
    and one of its own over the cap would otherwise go unnoticed.
    """
    declared = request.headers.get("content-length", "")
    too_large = declared.isdigit() and int(declared) > _WEBHOOK_BODY_MAX
    raw = bytearray()
    if not too_large:
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > _WEBHOOK_BODY_MAX:
                too_large = True
                break
    if too_large:
        _log.warning("Webhook refused: body over %d bytes", _WEBHOOK_BODY_MAX)
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                            detail="Request too large")
    return bytes(raw)


def _others_in_force(gateway, update) -> bool | None:
    """Whether another subscription of the customer is in force at Stripe (#441).

    Decides whether a paid subscription starts a new contract — a withdrawal
    window — which it does only when nothing else of the account is running.
    Our row tracks one subscription and can be moved by the next event, so the
    provider is asked instead. Only for an event that could start a contract,
    and before the account's lock is taken: never hold it across Stripe.
    Returns None when there is nothing to decide. A provider failure answers
    502, so Stripe delivers the event again.
    """
    if not update.paid_since or not update.subscription_id or not update.customer_id:
        return None
    with get_session() as sess:
        row = subs.resolve_row(sess, update)
        if row is not None and update.subscription_id in (
            row.contract_subscription_id, row.contract_checked_subscription_id
        ):
            return None  # already judged, on its first paid event
    try:
        running = gateway.subscriptions_in_force(update.customer_id)
    except GatewayError as exc:
        _log.warning("Webhook %s: could not list subscriptions of %s: %s",
                     update.event_id, update.customer_id, exc)
        raise HTTPException(status_code=502, detail="Could not reach the billing service")
    return any(sid != update.subscription_id for sid in running)


#: Events that can report a refund failing after it was created (#441). The
#: installed SDK (stripe 15.6.1, API 2026-08-26.dahlia) knows all three;
#: ``refund.failed`` is the dedicated one, the others carry the refund with
#: its new status. Subscribe the webhook endpoint to them (docs/BILLING.md).
REFUND_FAILURE_TYPES = frozenset({
    "refund.failed", "refund.updated", "charge.refund.updated",
})


#: Refund statuses that mean the money did not go back.
REFUND_FAILED_STATUSES = frozenset({"failed", "canceled"})


def _record_refund_failure(event: dict) -> bool:
    """A refund failed (or was canceled) after it was made: owed again.

    One of ours is moved to owed. One matching no row is never dropped
    silently: it is logged at ERROR with everything needed to find it at
    Stripe — its account may be gone, taking its ledger row with it.
    """
    refund = ((event.get("data") or {}).get("object")) or {}
    status_ = str(refund.get("status") or "")
    if status_ not in REFUND_FAILED_STATUSES:
        return False
    refund_id = str(refund.get("id") or "")
    reason = str(refund.get("failure_reason") or status_)
    outcome = record_refund_failure(refund_id, int(refund.get("amount") or 0), reason)
    if outcome == RECORDED:
        _log.info("Billing: refund %s %s — its failure is already recorded as owed "
                  "(event %s)", refund_id, status_, event.get("id"))
        return False
    if outcome != APPLIED:
        _log.error(
            "Billing: refund %s %s (%s) matches no refund of ours: charge %s, "
            "payment intent %s, amount %s %s, event %s. If it was a withdrawal "
            "refund of a deleted account, refund it by hand in Stripe.",
            refund_id, status_, reason, refund.get("charge"),
            refund.get("payment_intent"), refund.get("amount"),
            refund.get("currency"), event.get("id"),
        )
        return False
    _log.error("Billing: refund %s %s after it was made (%s) — recorded as owed "
               "(event %s)", refund_id, status_, reason, event.get("id"))
    return True


def _refresh_pending_change(gateway, schedule) -> WebhookAck:
    """A schedule event: read the subscription's schedule now, and store it.

    The event is only a signal (U1R3). Stripe delivers schedule events late,
    retried and in any order, so what one says can be older than what is
    stored; the subscription's current schedule cannot. The read time is taken
    before Stripe is asked, and an answer read earlier never replaces one read
    later (:func:`src.billing.subscriptions.apply_pending_change`). Stripe is
    asked outside the account's lock; a failure answers 502 so Stripe
    delivers the event again.
    """
    subscription_id = schedule.subscription_id
    with get_session() as sess:
        row = subs.get_store_row(sess, STRIPE, subscription_id)
        owner = row.user_info_id if row is not None else 0
    if not owner:
        _log.info("Schedule webhook %s: no subscription %s on record — ignoring",
                  schedule.event_id, subscription_id or "(none)")
        return WebhookAck(received=True, applied=False)

    checked_at = time.time()
    try:
        change = gateway.pending_change(subscription_id)
    except GatewayError as exc:
        _log.warning("Schedule webhook %s: could not read the schedule of %s: %s",
                     schedule.event_id, subscription_id, exc)
        raise HTTPException(status_code=502, detail="Could not reach the billing service")

    with get_session() as sess:
        subs.lock_account(sess, owner)
        applied = subs.apply_pending_change(sess, subscription_id, change, checked_at)
        sess.rollback()  # release the lock when nothing was written
    if applied:
        _log.info("Billing: %s → pending plan=%s at %s (event %s)",
                  subscription_id, change[0] if change else "none",
                  change[1] if change else 0, schedule.event_id)
    return WebhookAck(received=True, applied=applied)


def _handle_webhook(gateway, payload: bytes, signature: str) -> WebhookAck:
    """The blocking part of :func:`webhook`: verify, then apply."""
    try:
        event = gateway.parse_webhook(payload, signature)
    except GatewayError as exc:
        _log.warning("Rejected webhook: %s", exc)
        raise HTTPException(status_code=400, detail="Invalid signature")

    # A scheduled change is a different statement about the account — "this will
    # be the plan", not "this is" — so it is translated and stored separately
    # (issue #153).
    if (event.get("type") or "") in REFUND_FAILURE_TYPES:
        return WebhookAck(received=True, applied=_record_refund_failure(event))

    schedule = schedule_update_from_event(event)
    if schedule is not None:
        return _refresh_pending_change(gateway, schedule)

    update = subscription_update_from_event(event)
    if update is None:
        return WebhookAck(received=True, applied=False)

    others_in_force = _others_in_force(gateway, update)

    # One session, holding the account's write lock before anything is read
    # (issue #429): an account deletion in flight either commits first — and
    # the account is then seen gone — or starts after this commits, and then
    # sees what this recorded and refuses to go on without cancelling it.
    orphaned = False
    with get_session() as sess:
        if update.user_info_id:
            subs.lock_account(sess, update.user_info_id)
        if (event.get("type") or "") in _SUBSCRIPTION_START_TYPES:
            orphaned = subs.is_orphaned(sess, update)
        if orphaned:
            sess.rollback()
        else:
            applied = subs.apply_update(sess, update, others_in_force=others_in_force)
            sess.rollback()  # release the lock when nothing was written
    if orphaned:
        # After the lock is released: never hold it across a Stripe call. The
        # account is gone for good (ids are never reused), so the verdict
        # cannot go stale.
        _cancel_orphan(gateway, update)
        return WebhookAck(received=True, applied=False)
    if applied:
        _log.info(
            "Billing: %s → plan=%s status=%s (event %s)",
            update.customer_id or update.user_info_id,
            update.plan, update.status, update.event_id,
        )
    return WebhookAck(received=True, applied=applied)
