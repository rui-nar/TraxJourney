"""Admin dashboard REST endpoints (issue #25).

All routes require an admin caller (``require_admin`` re-reads ``is_admin`` from
the DB). Nothing here ever returns memory/journal *content* — only counts,
sizes, and profile fields — so the dashboard cannot leak private data.

Aggregates are computed with GROUP BY (no N+1). Storage is read from the TTL
cache in ``src.admin.storage`` and the filesystem walk happens OUTSIDE the DB
session so a slow walk never pins a pooled connection.
"""
from __future__ import annotations

import html
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, update
from sqlmodel import select

from api.deps import require_admin
from models.billing import (
    PlanGrant,
    StoreSubscription,
    Subscription,
    SubscriptionRefund,
)
from models.db import get_session
from models.project_db import DBActivity, DBMemory, DBProject
from models.user import LocalUser, UserInfo
from src.admin import funnel as admin_funnel
from src.admin.storage import cached_user_storage, refresh_storage_cache
from src.admin.tiers import user_encryption_tier, user_encryption_tiers
from src.auth import session_epoch
from src.billing.entitlements import (
    governing_row,
    plan_display_name,
    plan_from_subscription,
    resolve_plan,
)
from src.billing.grants import TRIAL
from src.billing.plans import FREE, PLAN_ORDER
from src.billing.subscriptions import lock_account, set_admin_override
from src.billing.gateway import GatewayError, get_gateway
from src.billing.withdrawal import (
    LEASE_SECONDS,
    OWED,
    PENDING,
    SETTLED,
    RefundInProgress,
    owner_account,
    resolve_pending,
)
from src.email.service import EmailMessage, get_email_service
from src.utils.logging import (
    LEVEL_NAMES,
    current_level_info,
    get_logger,
    publish_level_override,
    revert_log_level_override,
)

_log = get_logger(__name__)

router = APIRouter(prefix="/api/admin", tags=["admin"])

# Window for the "recent sign-ups" headline metric.
_RECENT_SIGNUP_WINDOW_SECONDS = 7 * 24 * 3600

# Length (bytes) of the random reset password; hex-encoded → 32 chars.
_RESET_PASSWORD_BYTES = 16

# Longest a live log-level override may run before an admin has to re-apply it
# (issue #208). Bounds the worst case of a forgotten DEBUG override quietly
# burning log volume in production for weeks.
_MAX_LOG_LEVEL_OVERRIDE_MINUTES = 24 * 60

# APScheduler job id for the auto-revert — fixed and reused (replace_existing)
# so a second PUT reschedules rather than stacking multiple pending reverts.
_LOG_LEVEL_REVERT_JOB_ID = "log_level_revert"


# ── Response schemas ──────────────────────────────────────────────────────────

class UserRow(BaseModel):
    id: int
    email: str
    display_name: str
    auth_provider: str
    created_at: float
    project_count: int
    activity_count: int
    memory_count: int
    storage_bytes: int
    encryption_tier: str
    is_admin: bool
    plan: str
    plan_name: str
    is_comped: bool
    subscription_status: str
    stripe_customer_url: str | None
    trial_ends_at: float = Field(
        default=0.0,
        description="When the trial granting `plan` ends, unix seconds; 0 when "
                    "the plan does not come from a trial",
    )


class Totals(BaseModel):
    users: int
    projects: int
    activities: int
    memories: int
    storage_bytes: int
    recent_signups_7d: int


class StatsResponse(BaseModel):
    totals: Totals
    users: list[UserRow]


class FunnelCohortOut(BaseModel):
    week_start: str = Field(description="The Monday, UTC, the sign-up week starts on (YYYY-MM-DD)")
    signed_up: int
    first_trip: int
    exported: int
    paid: int
    pending: bool = Field(description="Some accounts' windows, or the day of grace "
                                      "after them, have not ended yet: no rates")
    late: bool = Field(description="Frozen, or still unfrozen, more than a day after "
                                   "the week closed: posters, deleted accounts and "
                                   "trips, and early paid starts may be undercounted")
    first_trip_rate: float | None = Field(description="Fraction of signed_up; null when "
                                                      "pending or signed_up is 0")
    exported_rate: float | None
    paid_rate: float | None


class FunnelResponse(BaseModel):
    window_days: int = Field(description="Days each account is observed from its sign-up")
    cohorts: list[FunnelCohortOut] = Field(description="Newest week first")


class SearchResult(BaseModel):
    id: int
    email: str
    username: str
    display_name: str
    auth_provider: str
    encryption_tier: str
    is_admin: bool
    plan: str
    plan_name: str
    is_comped: bool
    subscription_status: str
    stripe_customer_url: str | None
    trial_ends_at: float = Field(
        default=0.0,
        description="When the trial granting `plan` ends, unix seconds; 0 when "
                    "the plan does not come from a trial",
    )


class ResetPasswordResponse(BaseModel):
    temp_password: str = Field(description="Shown once; not recoverable afterwards")


class SetAdminRequest(BaseModel):
    is_admin: bool = Field(description="True to grant admin access, False to revoke it")


class OkResponse(BaseModel):
    ok: bool = True


class SetPlanRequest(BaseModel):
    plan: str = Field(
        description='Plan to grant regardless of payment — "free", "tier_1", '
                    '"tier_2", "tier_3", or "" to clear the override and fall '
                    'back to what the payment provider says.'
    )


class BroadcastEmailRequest(BaseModel):
    subject: str = Field(min_length=1)
    body: str = Field(min_length=1, description="Plain text; sent as-is, also wrapped as simple HTML")
    user_ids: list[int] = Field(
        default_factory=list,
        description="Recipient UserInfo ids; ignored when send_to_all is true",
    )
    send_to_all: bool = False


class BroadcastEmailResponse(BaseModel):
    sent_count: int


class LogLevelResponse(BaseModel):
    effective_level: str = Field(description="The level actually in effect right now")
    source: str = Field(description='"env" (LOG_LEVEL / default) or "override" (live, admin-set)')
    env_level: str = Field(description="The restart-persistent baseline (LOG_LEVEL, default INFO)")
    override_level: str | None = Field(description="The live override's level, if one is active")
    override_expires_at: float | None = Field(
        description="Unix timestamp the override auto-reverts at, or null for an indefinite override"
    )


class SetLogLevelRequest(BaseModel):
    level: str = Field(description='One of "DEBUG", "INFO", "WARNING", "ERROR"')
    duration_minutes: int | None = Field(
        default=None,
        description="Auto-revert after this many minutes; null applies indefinitely "
                    "(until manually reverted or the process restarts)",
    )


# ── Helpers ───────────────────────────────────────────────────────────────────

def _counts_by_user(sess, col, model) -> dict[int, int]:
    """GROUP BY aggregate: {user_info_id: row_count} for a per-user table."""
    return {
        uid: cnt
        for uid, cnt in sess.exec(
            select(col, func.count()).group_by(col)
        ).all()
    }


def _stripe_customer_url(customer_id: str) -> str | None:
    """Stripe dashboard link for a customer id, or ``None`` with no customer to
    link to (a comped-only account never checked out).

    Test-mode and live accounts have different dashboard hosts; which one we're
    on is read off ``STRIPE_SECRET_KEY`` the same way scripts/stripe_catalog.py
    tells a live key from a test one.
    """
    if not customer_id:
        return None
    is_live = os.environ.get("STRIPE_SECRET_KEY", "").strip().startswith("sk_live_")
    base = "https://dashboard.stripe.com/customers/" if is_live \
        else "https://dashboard.stripe.com/test/customers/"
    return base + customer_id


def _billing_fields(sub: Subscription | None,
                    rows: list[StoreSubscription] = (),
                    grants: list[PlanGrant] = (),
                    now: float | None = None) -> dict:
    """Plan/comp/Stripe-link fields for one user's ``UserRow``/``SearchResult``.

    ``sub`` is the account's billing row, ``None`` for a user who never checked
    out and was never comped; ``rows`` its subscriptions, of which the one
    deciding the plan (#482, D2) gives the plan and status; ``grants`` its plan
    grants, in force or not. The plan comes from the same rule as
    ``entitlements.plan_state`` (#718, Decision 9), without its billing-off
    shortcut: the dashboard shows what the account holds. No row at all is
    plain ``free``.
    """
    ts = time.time() if now is None else now
    governing = governing_row(rows, ts)
    subscribed_plan = (
        plan_from_subscription(governing.plan, governing.status,
                               governing.current_period_end, ts)
        if governing else FREE)
    override = sub.admin_override_plan if sub else ""
    live = [] if override else [g for g in grants
                                if g.starts_at <= ts < g.ends_at]
    plan, from_trial = resolve_plan(override, subscribed_plan, live)
    return {
        "plan": plan,
        "plan_name": plan_display_name(plan),
        "is_comped": bool(override),
        "subscription_status": (governing.status if governing else "") or "none",
        "stripe_customer_url": _stripe_customer_url(
            sub.provider_customer_id if sub else ""),
        # Only while the trial is what grants the plan: "Tier 2 · Trial until"
        # on a Tier 3 subscriber would misstate where the plan comes from.
        "trial_ends_at": max((g.ends_at for g in live if g.source == TRIAL),
                             default=0.0) if from_trial else 0.0,
    }


def _store_rows_by_user(sess, user_ids=None) -> dict[int, list[StoreSubscription]]:
    """The subscription rows of the listed users (``None``: everyone's), in
    one query rather than one per user."""
    query = select(StoreSubscription)
    if user_ids is not None:
        ids = list(user_ids)
        if not ids:
            return {}
        query = query.where(StoreSubscription.user_info_id.in_(ids))
    out: dict[int, list[StoreSubscription]] = {}
    for row in sess.exec(query).all():
        out.setdefault(row.user_info_id, []).append(row)
    return out


def _grants_by_user(sess, user_ids=None) -> dict[int, list[PlanGrant]]:
    """The plan grants of the listed users (``None``: everyone's), in one query."""
    query = select(PlanGrant)
    if user_ids is not None:
        ids = list(user_ids)
        if not ids:
            return {}
        query = query.where(PlanGrant.user_info_id.in_(ids))
    out: dict[int, list[PlanGrant]] = {}
    for grant in sess.exec(query).all():
        out.setdefault(grant.user_info_id, []).append(grant)
    return out


def _log_level_response() -> LogLevelResponse:
    info = current_level_info()
    return LogLevelResponse(
        effective_level=logging.getLevelName(info.effective_level),
        source=info.source,
        env_level=logging.getLevelName(info.env_level),
        override_level=(
            logging.getLevelName(info.override_level)
            if info.override_level is not None else None
        ),
        override_expires_at=info.override_expires_at,
    )


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/stats", response_model=StatsResponse, summary="Dashboard metrics")
def stats(_admin: Annotated[dict, Depends(require_admin)]):
    """Totals + per-user breakdown. No memory/journal content is returned."""
    now = time.time()
    with get_session() as sess:
        users = sess.exec(select(UserInfo)).all()

        project_counts = _counts_by_user(sess, DBProject.user_info_id, DBProject)
        activity_counts = _counts_by_user(sess, DBActivity.user_info_id, DBActivity)

        # Memories belong to a project which belongs to a user: join + group by owner.
        memory_counts = {
            uid: cnt
            for uid, cnt in sess.exec(
                select(DBProject.user_info_id, func.count(DBMemory.id))
                .join(DBMemory, DBMemory.project_id == DBProject.id)
                .group_by(DBProject.user_info_id)
            ).all()
        }

        tiers = user_encryption_tiers(sess, [u.id for u in users])
        # One bulk fetch for every user's subscription row, same reasoning as
        # the GROUP BY counts above: N+1 here would mean one query per user.
        subs_by_user = {
            s.user_info_id: s for s in sess.exec(select(Subscription)).all()
        }
        rows_by_user = _store_rows_by_user(sess)
        grants_by_user = _grants_by_user(sess)
        # Snapshot the plain profile fields before leaving the session so the
        # (potentially slow) storage walk below holds no DB connection.
        profiles = [
            (u.id, u.email, u.display_name, u.auth_provider, u.created_at, bool(u.is_admin))
            for u in users
        ]

    # Storage walk happens OUTSIDE the session (see src.admin.storage).
    rows: list[UserRow] = []
    total_storage = 0
    for uid, email, display_name, auth_provider, created_at, is_admin in profiles:
        storage = cached_user_storage(str(uid), now=now)
        total_storage += storage
        rows.append(UserRow(
            id=uid,
            email=email,
            display_name=display_name,
            auth_provider=auth_provider,
            created_at=created_at,
            project_count=project_counts.get(uid, 0),
            activity_count=activity_counts.get(uid, 0),
            memory_count=memory_counts.get(uid, 0),
            storage_bytes=storage,
            encryption_tier=tiers.get(uid, "none"),
            is_admin=is_admin,
            **_billing_fields(subs_by_user.get(uid), rows_by_user.get(uid, []),
                              grants_by_user.get(uid, []), now),
        ))

    recent = sum(
        1 for _, _, _, _, created_at, _ in profiles
        if created_at and (now - created_at) < _RECENT_SIGNUP_WINDOW_SECONDS
    )

    return StatsResponse(
        totals=Totals(
            users=len(rows),
            projects=sum(project_counts.values()),
            activities=sum(activity_counts.values()),
            memories=sum(memory_counts.values()),
            storage_bytes=total_storage,
            recent_signups_7d=recent,
        ),
        users=rows,
    )


@router.get("/funnel", response_model=FunnelResponse,
            summary="Sign-up → first trip → export → paid, per sign-up week")
def funnel(
    _admin: Annotated[dict, Depends(require_admin)],
    weeks: Annotated[int, Query(ge=1, le=52)] = 12,
):
    """The last ``weeks`` calendar weeks of the funnel (#715). Closed weeks
    are frozen totals; nothing about an account is returned."""
    with get_session() as sess:
        cohorts = admin_funnel.report(sess, weeks, time.time())
    return FunnelResponse(window_days=admin_funnel.FUNNEL_WINDOW_DAYS,
                          cohorts=cohorts)


@router.get("/storage/refresh", summary="Force-recompute storage cache")
def storage_refresh(_admin: Annotated[dict, Depends(require_admin)]):
    """Bust the storage TTL cache so the next /stats re-walks the filesystem."""
    refresh_storage_cache()
    return {"ok": True}


@router.get("/users/search", response_model=list[SearchResult],
            summary="Search users by email / username / display name")
def search_users(
    _admin: Annotated[dict, Depends(require_admin)],
    q: str = "",
    limit: int = 50,
):
    """Case-insensitive LIKE across email, username, display_name."""
    q = q.strip()
    if not q:
        return []
    like = f"%{q.lower()}%"
    with get_session() as sess:
        rows = sess.exec(
            select(UserInfo, LocalUser, Subscription)
            .join(LocalUser, LocalUser.id == UserInfo.local_auth_id, isouter=True)
            .join(Subscription, Subscription.user_info_id == UserInfo.id, isouter=True)
            .where(
                func.lower(UserInfo.email).like(like)
                | func.lower(UserInfo.display_name).like(like)
                | func.lower(func.coalesce(LocalUser.username, "")).like(like)
            )
            .limit(limit)
        ).all()
        tiers = user_encryption_tiers(sess, [ui.id for ui, _, _ in rows])
        rows_by_user = _store_rows_by_user(sess, [ui.id for ui, _, _ in rows])
        grants_by_user = _grants_by_user(sess, [ui.id for ui, _, _ in rows])
        now = time.time()
        return [
            SearchResult(
                id=ui.id,
                email=ui.email,
                username=lu.username if lu else "",
                display_name=ui.display_name,
                auth_provider=ui.auth_provider,
                encryption_tier=tiers[ui.id],
                is_admin=bool(ui.is_admin),
                **_billing_fields(sub, rows_by_user.get(ui.id, []),
                                  grants_by_user.get(ui.id, []), now),
            )
            for ui, lu, sub in rows
        ]


@router.post("/users/{user_info_id}/set-admin", response_model=OkResponse,
             summary="Grant or revoke admin access for a user")
def set_admin(
    user_info_id: int,
    body: SetAdminRequest,
    admin: Annotated[dict, Depends(require_admin)],
):
    """Toggle ``is_admin`` for a user. An admin cannot revoke their own access,
    so there's always at least one admin left who can undo a mistake."""
    if not body.is_admin and str(user_info_id) == str(admin.get("sub")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You cannot remove your own admin access.",
        )
    with get_session() as sess:
        user_info = sess.get(UserInfo, user_info_id)
        if user_info is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
            )
        user_info.is_admin = body.is_admin
        sess.add(user_info)
        sess.commit()

    _log.info(
        "Admin set is_admin=%s for user_info_id=%s", body.is_admin, user_info_id
    )
    return {"ok": True}


@router.put("/users/{user_info_id}/plan", response_model=OkResponse,
            summary="Grant or clear a plan override for a user")
def set_plan(
    user_info_id: int,
    body: SetPlanRequest,
    _admin: Annotated[dict, Depends(require_admin)],
):
    """Comp an account, or undo a comp.

    The override is stored beside the provider state, never on top of it, so a
    later webhook cannot silently wipe a comped plan — and clearing the override
    returns the user to whatever they are actually paying for.
    """
    plan = (body.plan or "").strip().lower()
    if plan and plan not in PLAN_ORDER:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown plan '{plan}'",
        )
    with get_session() as sess:
        if sess.get(UserInfo, user_info_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
            )
        set_admin_override(sess, user_info_id, plan)

    _log.info("Admin set plan override '%s' for user_info_id=%s", plan, user_info_id)
    return {"ok": True}


class OwedRefundOut(BaseModel):
    subscription_id: str
    customer_id: str
    state: str = Field(description="'owed', or 'pending' when a refund has been "
                                   "stuck longer than a claim can last")
    owed_cents: int | None = Field(
        description="Still to refund by hand; null when the amount is not known "
                    "yet (check Stripe)")
    refunded_cents: int
    currency: str
    reason: str
    invoice_id: str
    credit_note_id: str
    updated_at: float


def _pending_reason(row: SubscriptionRefund, unchecked: dict[str, str]) -> str:
    """What the owner is told about a listed row."""
    if row.state == OWED:
        return row.reason
    parts = []
    if row.amount < 0:
        parts.append("amount unknown — check Stripe: the withdrawal was asked for "
                     "but the refund was never computed (its cancellation may not "
                     "have landed)")
    if row.subscription_id in unchecked:
        parts.append(f"not checked at Stripe: {unchecked[row.subscription_id]}")
    elif row.to_refund > 0:
        parts.append("checked at Stripe: no credit note was made for it")
    return "; ".join(parts) or "pending"


def _stuck(row: SubscriptionRefund, now: float) -> bool:
    """A pending refund no request is working on, created longer ago than a
    claim can last. Judged on ``created_at``, which never moves: checking the
    row at Stripe touches ``updated_at``, and must not hide it."""
    return (row.state == PENDING and row.lease_until <= now
            and row.created_at < now - LEASE_SECONDS)


def _resolve_stuck(subscription_ids: list[str]) -> dict[str, str]:
    """Ask Stripe what became of stuck pending refunds (issue #441).

    A credit note may have been made and its answer lost: looked up by refund
    key, it turns the row ``done`` (or ``owed``) before anyone refunds by hand.
    Returns an error per row that could not be checked.
    """
    unchecked: dict[str, str] = {}
    if not subscription_ids:
        return unchecked
    gateway = get_gateway()
    for subscription_id in subscription_ids:
        if gateway is None:
            unchecked[subscription_id] = "billing is not configured here"
            continue
        try:
            resolve_pending(gateway, subscription_id)
        except (GatewayError, RefundInProgress) as exc:
            unchecked[subscription_id] = str(exc) or type(exc).__name__
    return unchecked


@router.get("/billing/owed-refunds", response_model=list[OwedRefundOut],
            summary="Refunds the app could not make, and stuck ones")
def owed_refunds(_admin: Annotated[dict, Depends(require_admin)]):
    """Withdrawal refunds that need the owner (issue #441).

    * ``owed`` — Stripe refused for good, there was no payment to refund, part
      was paid from the balance, or the refund failed after it was made. The
      app never retries these. Refund it in the Stripe dashboard, then mark it
      settled.
    * ``pending`` for longer than a claim lease — first checked at Stripe (a
      credit note made under its refund key resolves it), and listed if still
      pending. Its reason then says whether it was checked.

    Each outlives the account it came from. Only Stripe identifiers, amounts,
    the reason and timestamps are kept.
    """
    now = time.time()
    with get_session() as sess:
        stuck = [r.subscription_id for r in sess.exec(
            select(SubscriptionRefund).where(SubscriptionRefund.state == PENDING)
        ).all() if _stuck(r, now)]
    unchecked = _resolve_stuck(stuck)
    with get_session() as sess:
        # Stuck is judged before resolving: resolving touches the row.
        rows = [r for r in sess.exec(
            select(SubscriptionRefund)
            .where(SubscriptionRefund.state.in_((OWED, PENDING)))
            .order_by(SubscriptionRefund.updated_at)
        ).all() if r.state == OWED or r.subscription_id in stuck]
        return [
            OwedRefundOut(
                subscription_id=r.subscription_id, customer_id=r.customer_id,
                state=r.state,
                owed_cents=(r.owed if r.state == OWED
                            else None if r.amount < 0
                            else max(0, r.amount - r.refunded)),
                refunded_cents=r.refunded, currency=r.currency,
                reason=_pending_reason(r, unchecked),
                invoice_id=r.invoice_id, credit_note_id=r.credit_note_id,
                updated_at=r.updated_at,
            )
            for r in rows
        ]


@router.post("/billing/owed-refunds/{subscription_id}/settle",
             response_model=OkResponse,
             summary="Mark a refund settled by hand")
def settle_owed_refund(
    subscription_id: str,
    _admin: Annotated[dict, Depends(require_admin)],
):
    """The owner refunded it by hand (issue #441).

    A stuck ``pending`` row is first checked at Stripe: a credit note made
    under its refund key means it was refunded after all (it becomes ``done``,
    and there is nothing to settle), or that only a shortfall is owed. One that
    cannot be checked is not settled.

    While the account exists, the row becomes a ``settled`` tombstone: amounts,
    reason and ``settled_at`` stay, and neither a withdrawal nor a deletion
    will ever refund that subscription again. It goes with the account. When
    the account is already gone the record is deleted outright: no account is
    left whose later request a tombstone could protect, and the privacy policy
    promises the record goes once settled.

    The write is fenced: it happens only if nobody claimed the row since it
    was read — under the account's lock, and conditional on the state, the
    lease and the claim token seen.
    """
    with get_session() as sess:
        row = sess.get(SubscriptionRefund, subscription_id)
        state = row.state if row is not None else ""
        lease_until = row.lease_until if row is not None else 0.0
    if state not in (OWED, PENDING):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="No owed refund for that subscription")
    if lease_until > time.time():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="A refund of that subscription is in progress")
    if state == PENDING:
        unchecked = _resolve_stuck([subscription_id])
        if unchecked:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Not settled: Stripe could not be checked for a credit note "
                       f"already made for it ({unchecked[subscription_id]}). Try again.")
    with get_session() as sess:
        row = sess.get(SubscriptionRefund, subscription_id)
        if row is None or row.state not in (OWED, PENDING):
            done = row is not None and row.state == "done"
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT if done else status.HTTP_404_NOT_FOUND,
                detail=("It was refunded after all (credit note "
                        f"{row.credit_note_id}): nothing to settle." if done
                        else "No owed refund for that subscription"))
        seen = (row.state, row.claim_token, row.version)
        customer_id = row.customer_id
    with get_session() as sess:
        owner = owner_account(sess, customer_id)
        if owner:
            lock_account(sess, owner)
        now = time.time()
        fence = (
            (SubscriptionRefund.subscription_id == subscription_id)
            & (SubscriptionRefund.state == seen[0])
            & (SubscriptionRefund.lease_until <= now)
            & (SubscriptionRefund.claim_token == seen[1])
            # Every write bumps the version: the token alone is "" before and
            # after a claim, so it cannot tell that one happened (ABA).
            & (SubscriptionRefund.version == seen[2])
        )
        if owner:
            result = sess.execute(
                update(SubscriptionRefund).where(fence).values(
                    state=SETTLED, settled_at=now, claim_token="", updated_at=now,
                    version=SubscriptionRefund.version + 1))
        else:
            result = sess.execute(delete(SubscriptionRefund).where(fence))
        if result.rowcount != 1:
            sess.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail="The refund changed meanwhile; not settled. "
                                       "Look again.")
        sess.commit()
    _log.info("Admin settled the refund of subscription %s (%s)", subscription_id,
              "kept as settled" if owner else "record deleted")
    return {"ok": True}


@router.post("/users/{user_info_id}/reset-password",
             response_model=ResetPasswordResponse,
             summary="Reset a user's password")
def reset_password(
    user_info_id: int,
    _admin: Annotated[dict, Depends(require_admin)],
):
    """Set a random temp password + force change. Google accounts → 409.

    Allowed at every encryption tier (#630): the login password is not part of
    the E2EE key chain — the content key is wrapped only to the user's device
    keys and recovery method — so a reset never touches encrypted data. The
    user's trusted devices still unlock after it; a new device still needs a
    trusted device's approval or the user's recovery secret.
    """
    with get_session() as sess:
        user_info = sess.get(UserInfo, user_info_id)
        if user_info is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
            )

        tier = user_encryption_tier(sess, user_info_id)

        local_user = sess.get(LocalUser, user_info.local_auth_id)
        if local_user is None or not local_user.password_hash:
            # Google (or otherwise passwordless) account — no server password.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This account has no server-managed password to reset.",
            )

        temp_password = secrets.token_hex(_RESET_PASSWORD_BYTES)
        local_user.password_hash = LocalUser.hash_password(temp_password)
        local_user.password_change_required = True
        sess.add(local_user)
        # Ends every session the user has, in the same transaction as the
        # temporary password (#693). The admin's own session is untouched.
        epoch = session_epoch.bump(sess, user_info)
        sess.commit()
    session_epoch.remember(user_info_id, epoch)

    _log.info(
        "Admin reset password for user_info_id=%s (tier=%s)", user_info_id, tier
    )
    return ResetPasswordResponse(temp_password=temp_password)


@router.delete("/users/{user_info_id}", response_model=OkResponse,
               summary="Permanently delete a user and all their data")
def delete_user(
    user_info_id: int,
    admin: Annotated[dict, Depends(require_admin)],
):
    """Irreversibly delete a user's account, projects, and every row/file they
    own. An admin cannot delete their own account this way — use account
    settings for that, so there's always an admin left to act."""
    if str(user_info_id) == str(admin.get("sub")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You cannot delete your own account here.",
        )
    from src.auth.account_deletion import (
        BILLING_UNAVAILABLE,
        delete_user_and_data,
        purge_user_files,
    )
    from src.exceptions.errors import AccountDeletionRefused

    with get_session() as sess:
        if sess.get(UserInfo, user_info_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
            )
        try:
            delete_user_and_data(sess, user_info_id)
        except AccountDeletionRefused as exc:
            if exc.code != BILLING_UNAVAILABLE:
                raise
            # The operator is the one who can fix this, so they get the way
            # out; the user deleting themselves is only told to ask them.
            raise AccountDeletionRefused(
                "This user has a paid plan that this server cannot cancel, "
                "because billing is not configured. Nothing was deleted. To "
                "resolve it, follow the section Deleting an account in "
                "docs/BILLING.md.",
                status_code=exc.status_code, code=exc.code,
            ) from exc
    # The deletion has committed: end the user's sessions, which may already
    # be cached (#693).
    session_epoch.forget(user_info_id)
    purge_user_files(user_info_id)

    _log.info("Admin deleted user_info_id=%s", user_info_id)
    return {"ok": True}


@router.get("/log-level", response_model=LogLevelResponse,
            summary="Current effective log level")
def get_log_level(_admin: Annotated[dict, Depends(require_admin)]):
    return _log_level_response()


@router.put("/log-level", response_model=LogLevelResponse,
            summary="Apply a live log-level override (no restart required)")
def set_log_level(
    body: SetLogLevelRequest,
    _admin: Annotated[dict, Depends(require_admin)],
):
    """Overrides the effective level on this process immediately, and
    publishes it to Redis (when configured) so the worker process picks it
    up before its next job (issue #208). Process-memory only: a restart of
    either process drops back to the ``LOG_LEVEL`` baseline, same as
    clearing the override via ``DELETE``.
    """
    level_name = body.level.strip().upper()
    if level_name not in LEVEL_NAMES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown level {body.level!r}; must be one of {sorted(LEVEL_NAMES)}",
        )
    if body.duration_minutes is not None and not (
        0 < body.duration_minutes <= _MAX_LOG_LEVEL_OVERRIDE_MINUTES
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"duration_minutes must be between 1 and {_MAX_LOG_LEVEL_OVERRIDE_MINUTES}",
        )

    level = getattr(logging, level_name)
    expires_at = (
        time.time() + body.duration_minutes * 60
        if body.duration_minutes is not None else None
    )
    publish_level_override(level, expires_at)

    # Imported here, not at module load: api.router imports this module while
    # building itself, so importing api.router back at load time would be
    # circular. By request time api.router has long finished importing.
    from api.router import _scheduler

    if expires_at is not None:
        _scheduler.add_job(
            revert_log_level_override, "date",
            run_date=datetime.fromtimestamp(expires_at, tz=timezone.utc),
            id=_LOG_LEVEL_REVERT_JOB_ID, replace_existing=True,
        )
    elif _scheduler.get_job(_LOG_LEVEL_REVERT_JOB_ID) is not None:
        # An earlier finite-duration override left a pending revert behind;
        # this indefinite one supersedes it.
        _scheduler.remove_job(_LOG_LEVEL_REVERT_JOB_ID)

    _log.info(
        "Admin set log level override=%s duration_minutes=%s",
        level_name, body.duration_minutes,
    )
    return _log_level_response()


@router.delete("/log-level", response_model=LogLevelResponse,
               summary="Revert to the env-configured (LOG_LEVEL) baseline")
def clear_log_level(_admin: Annotated[dict, Depends(require_admin)]):
    revert_log_level_override()

    from api.router import _scheduler

    if _scheduler.get_job(_LOG_LEVEL_REVERT_JOB_ID) is not None:
        _scheduler.remove_job(_LOG_LEVEL_REVERT_JOB_ID)

    _log.info("Admin cleared log level override")
    return _log_level_response()


async def _send_broadcast_email(to_email: str, subject: str, text_body: str) -> None:
    """Background task: send one broadcast email. Logged, not raised, on
    failure — same rationale as ``send_invite_email`` in ``api/members.py``:
    there's no request left to report to once this runs."""
    html_body = f"<p>{html.escape(text_body).replace(chr(10), '<br>')}</p>"
    try:
        await get_email_service().send(EmailMessage(
            to=to_email, subject=subject, text_body=text_body, html_body=html_body,
        ))
    except Exception:
        _log.exception("Failed to send broadcast email to %s", to_email)


@router.post("/broadcast-email", response_model=BroadcastEmailResponse,
             summary="Send a plain-text email to selected users, or all users")
def broadcast_email(
    body: BroadcastEmailRequest,
    background_tasks: BackgroundTasks,
    _admin: Annotated[dict, Depends(require_admin)],
):
    """Queues one email per recipient via BackgroundTasks so a slow/broken
    relay never delays the response (mirrors the invite-email path)."""
    with get_session() as sess:
        if body.send_to_all:
            recipients = [u.email for u in sess.exec(select(UserInfo)).all() if u.email]
        else:
            if not body.user_ids:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="No recipients selected",
                )
            recipients = [
                u.email for u in sess.exec(
                    select(UserInfo).where(UserInfo.id.in_(body.user_ids))
                ).all() if u.email
            ]

    if not recipients:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No recipients with an email address",
        )

    for to_email in recipients:
        background_tasks.add_task(_send_broadcast_email, to_email, body.subject, body.body)

    _log.info("Admin queued broadcast email to %d recipient(s)", len(recipients))
    return BroadcastEmailResponse(sent_count=len(recipients))
