"""What a given user is allowed to do (issue #121).

The rule that shapes this module: **billing is off unless it is switched on**.
TraxJourney ships as a public AGPL-3.0 Docker image, and a self-hoster must never meet a
paywall — so with no provider configured, ``billing_enabled()`` is False,
everyone is on the strongest plan, and no limit is ever checked.

Layering:
  * :func:`plan_from_subscription`, :func:`resolve_plan` and
    :func:`plans.over_quota` are pure — the interesting rules are testable
    without a database.
  * :func:`plan_for` and the ``ensure_*`` helpers do the DB reads and raise
    :class:`~src.exceptions.errors.QuotaExceeded`, which the app maps to 402.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlmodel import and_, func, or_, select

from models.billing import StoreSubscription, Subscription, UserUsage
from models.project_db import DBProject, DBVideoJob
from src.billing.grants import TRIAL, live_grants, stronger
from src.billing.plans import (
    FREE,
    PLAN_ORDER,
    TOP_PLAN,
    Limits,
    UNLIMITED,
    known_plan,
    limits_for,
    over_quota,
    plan_name,
)
from src.billing.trip_days import bounds, project_day_bounds, span_days
from src.exceptions.errors import QuotaExceeded

#: Provider statuses that still grant the paid plan. ``past_due`` is included on
#: purpose: a failed renewal starts a retry window at the provider, and locking
#: the account out on day one of that window loses customers who simply need to
#: update a card. ``canceled`` keeps access until ``current_period_end`` instead.
_LIVE_STATUSES = frozenset({"active", "trialing", "past_due"})


def billing_enabled() -> bool:
    """True only when this deployment sells plans.

    Read from the environment on every call rather than cached at import: tests
    flip it per case, and it costs nothing.
    """
    flag = os.environ.get("BILLING_ENABLED", "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    if flag in ("0", "false", "no", "off"):
        return False
    # Unset → infer from configuration: a deployment with Stripe keys is selling.
    return bool(os.environ.get("STRIPE_SECRET_KEY", "").strip())


def quotas_enforced() -> bool:
    """True when exceeding a limit blocks the request rather than just counting.

    Separate from :func:`billing_enabled` so the hosted deployment can turn
    billing on, watch real usage for a while, and only then start refusing —
    without a release in between, and without locking out accounts that grew
    past the limits before the limits existed.
    """
    if not billing_enabled():
        return False
    flag = os.environ.get("BILLING_ENFORCE_QUOTAS", "").strip().lower()
    return flag in ("1", "true", "yes", "on")


def plan_from_subscription(
    plan: str,
    status: str,
    current_period_end: float,
    now: float | None = None,
) -> str:
    """Pure mapping from stored provider state to the plan in force right now.

    A live status grants the plan. A dead one (``canceled``, ``incomplete``,
    ``unpaid``) still grants it until the paid period runs out — the user paid
    for that time. Anything else is ``free``.
    """
    ts = time.time() if now is None else now
    if not plan or plan == FREE:
        return FREE
    if status in _LIVE_STATUSES:
        return plan
    if current_period_end and ts < current_period_end:
        return plan
    return FREE


def subscription_is_live(status: str) -> bool:
    """True while the provider still considers the subscription running.

    Distinct from "the plan is in force": a ``canceled`` subscription inside its
    paid period still grants the plan (see :func:`plan_from_subscription`) but is
    *not* live — nothing will renew it. Callers that need to know "would buying
    again create a second subscription" want this one.
    """
    return status in _LIVE_STATUSES


def _tier_rank(plan: str) -> int:
    """Position of a plan in :data:`PLAN_ORDER`; an unknown one ranks lowest."""
    return PLAN_ORDER.index(plan) if plan in PLAN_ORDER else 0


def governing_row(rows, now: float | None = None):
    """The subscription row that decides the account's plan (#482, D2). Pure.

    1. Among the rows that grant a paid plan right now, the highest tier, then
       the latest ``current_period_end``, then the latest ``updated_at``.
    2. If none grants one, the most recently updated row, so the account can
       still be told its subscription was canceled.
    3. No rows: None.

    Two rows granting at once is not an error: the account gets the better
    plan, and :func:`duplicate` says it is paying twice.
    """
    ts = time.time() if now is None else now
    rows = list(rows)
    granting = [
        (plan_from_subscription(r.plan, r.status, r.current_period_end, ts), r)
        for r in rows
    ]
    granting = [(plan, r) for plan, r in granting if plan != FREE]
    if granting:
        return max(granting, key=lambda pr: (
            _tier_rank(pr[0]), pr[1].current_period_end or 0.0,
            pr[1].updated_at or 0.0))[1]
    if rows:
        return max(rows, key=lambda r: r.updated_at or 0.0)
    return None


def duplicate(rows) -> bool:
    """True when more than one subscription will renew (D8). Pure.

    Live and not set to end at the period's end: a duplicate the user has
    already cancelled stops counting, since it will not charge them again.
    """
    return sum(1 for r in rows
               if subscription_is_live(r.status or "")
               and not r.cancel_at_period_end) > 1


def pending_to_show(row, now: float | None = None) -> tuple[str, float]:
    """The tier change to report for a subscription row, ``("", 0.0)`` for none.

    Pure. The stored change is only ever what the last read of Stripe's
    schedule said (U1R5-1), and nothing clears it when the plan moves. So it
    is reported only while it is still to come and is not the plan the row
    already has: a change whose date has passed, or that has happened, is
    none — until the next schedule event re-reads it.
    """
    ts = time.time() if now is None else now
    if (row is None or not row.pending_plan or row.pending_plan == row.plan
            or not (row.pending_plan_at or 0.0) > ts):
        return "", 0.0
    return row.pending_plan, row.pending_plan_at


def store_rows(sess, user_info_id: int) -> list[StoreSubscription]:
    """Every subscription row of an account, in any store."""
    return list(sess.exec(
        select(StoreSubscription).where(StoreSubscription.user_info_id == user_info_id)
    ).all())


@dataclass(frozen=True)
class PlanState:
    """What decides an account's plan right now (#718, Decision 5)."""

    #: The plan in force.
    plan: str
    #: True only when no override applies and a trial grant outranks the plan
    #: the account pays for: the plan in force comes from the trial.
    from_trial: bool
    #: What the governing store row grants now; ``free`` when none does.
    subscribed_plan: str
    #: A store row with a live status exists (:func:`subscription_is_live`):
    #: buying again would start a second subscription.
    subscribed: bool


def plan_state(sess, user_info_id: int, now: float | None = None) -> PlanState:
    """The plan in force and where it comes from.

    Billing off ⇒ the top plan, read from nothing. Otherwise an admin override
    wins outright; failing that, the stronger of the governing subscription's
    plan and any grant in force. A grant therefore never lowers a paid plan,
    and a plan bought during a stronger trial takes over when the trial ends.
    """
    if not billing_enabled():
        return PlanState(plan=TOP_PLAN, from_trial=False,
                         subscribed_plan=FREE, subscribed=False)
    ts = time.time() if now is None else now
    rows = store_rows(sess, user_info_id)
    governing = governing_row(rows, ts)
    subscribed_plan = FREE if governing is None else plan_from_subscription(
        governing.plan, governing.status, governing.current_period_end, ts)
    subscribed = any(subscription_is_live(r.status or "") for r in rows)
    row = _subscription(sess, user_info_id)
    override = row.admin_override_plan if row is not None else ""
    grants = [] if override else live_grants(sess, user_info_id, ts)
    plan, from_trial = resolve_plan(override, subscribed_plan, grants)
    return PlanState(plan=plan, from_trial=from_trial,
                     subscribed_plan=subscribed_plan, subscribed=subscribed)


def resolve_plan(override_plan: str, subscribed_plan: str,
                 grants) -> tuple[str, bool]:
    """The plan in force and whether the trial grants it (Decision 5). Pure.

    ``grants`` are the grants in force (``grants.live_grants``). An override
    wins outright; otherwise a grant replaces the subscribed plan only when it
    ranks strictly higher, so a tie keeps what the account pays for.
    """
    if override_plan:
        return override_plan, False
    plan, from_trial = subscribed_plan, False
    for grant in grants:
        if stronger(plan, grant.plan) != plan:
            plan, from_trial = grant.plan, grant.source == TRIAL
    return plan, from_trial


def plan_for(sess, user_info_id: int, now: float | None = None) -> str:
    """The plan in force for a user: override > the stronger of the governing
    subscription and any grant in force > free (:func:`plan_state`).

    Returns the top plan for everyone when billing is disabled — a self-hosted
    instance has no tiers, so nothing downstream needs a special case.
    """
    return plan_state(sess, user_info_id, now).plan


def brand_mark_removable(sess, user_info_id: int, now: float | None = None) -> bool:
    """May this account export without the TraxJourney mark (#713, Decision 2)?

    Billing off ⇒ yes, like every other limit. Otherwise only a paid plan of the
    account's own counts, whatever a trial adds: an override to a paid plan, or
    a subscription. A trial alone does not, and an override to Free does not
    even over a live subscription. Not tied to ``quotas_enforced()``: the mark
    is a plan feature, not a quota.
    """
    if not billing_enabled():
        return True
    state = plan_state(sess, user_info_id, now)
    return state.plan != FREE and (not state.from_trial
                                   or state.subscribed_plan != FREE)


def limits_for_user(sess, user_info_id: int, now: float | None = None) -> Limits:
    """Effective limits for a user — unlimited when billing is disabled."""
    if not billing_enabled():
        return UNLIMITED
    return limits_for(plan_for(sess, user_info_id, now))


def _subscription(sess, user_info_id: int) -> Subscription | None:
    return sess.exec(
        select(Subscription).where(Subscription.user_info_id == user_info_id)
    ).first()


def project_count(sess, user_info_id: int) -> int:
    """Projects the user *owns*. Projects shared with them are the owner's."""
    return int(
        sess.exec(
            select(func.count(DBProject.id)).where(
                DBProject.user_info_id == user_info_id
            )
        ).one()
    )


def storage_used(sess, user_info_id: int) -> int:
    """Bytes currently counted against the user (0 when never accounted)."""
    row = sess.exec(
        select(UserUsage).where(UserUsage.user_info_id == user_info_id)
    ).first()
    return int(row.storage_bytes) if row else 0


def ensure_project_quota(sess, user_info_id: int, now: float | None = None) -> None:
    """Raise :class:`QuotaExceeded` if creating one more project is not allowed."""
    if not quotas_enforced():
        return
    state = plan_state(sess, user_info_id, now)
    plan = state.plan
    limit = limits_for(plan).max_projects
    used = project_count(sess, user_info_id)
    if over_quota(used, 1, limit):
        raise QuotaExceeded(
            f"Your plan includes {limit} trip{'s' if limit != 1 else ''}. "
            "Upgrade to create more.",
            plan=plan, limit=limit, used=used, needed=used + 1,
            resource="projects", subscribed=state.subscribed,
            account_id=user_info_id,
        )


def ensure_storage_quota(
    sess, user_info_id: int, incoming_bytes: int, now: float | None = None
) -> None:
    """Raise :class:`QuotaExceeded` if storing ``incoming_bytes`` would overflow."""
    if not quotas_enforced():
        return
    state = plan_state(sess, user_info_id, now)
    plan = state.plan
    limit = limits_for(plan).max_storage_bytes
    used = storage_used(sess, user_info_id)
    if over_quota(used, incoming_bytes, limit):
        raise QuotaExceeded(
            "This upload would exceed your plan's storage. "
            "Upgrade for more space, or delete some photos.",
            plan=plan, limit=limit, used=used, needed=used + incoming_bytes,
            resource="storage", subscribed=state.subscribed,
            account_id=user_info_id,
        )


def _utc_month_bounds(now: float) -> tuple[float, float]:
    """Epoch seconds of the first instant of ``now``'s UTC month and the next."""
    t = datetime.fromtimestamp(now, tz=timezone.utc)
    start = t.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    return start.timestamp(), end.timestamp()


def videos_this_month(sess, user_info_id: int, now: float | None = None) -> int:
    """Video jobs the user started in the current UTC calendar month (D3).

    Every job counts — pending, running, done, expired — except a ``failed``
    one: the user did not get a video, so it must not cost them one. The month
    is UTC rather than the user's local one so nobody can buy an extra render
    by moving their clock across a timezone. Previews (``kind='preview'``) are
    free and never count (docs/plans/VIDEO_PREVIEW_PLAN.md D3).
    """
    start, end = _utc_month_bounds(time.time() if now is None else now)
    return int(
        sess.exec(
            select(func.count(DBVideoJob.id)).where(
                DBVideoJob.user_info_id == user_info_id,
                DBVideoJob.kind == "video",
                DBVideoJob.status != "failed",
                DBVideoJob.created_at >= start,
                DBVideoJob.created_at < end,
            )
        ).one()
    )


#: The rolling window of the preview rate limit (docs/plans/VIDEO_PREVIEW_PLAN.md D6).
PREVIEW_WINDOW_S = 3600.0
#: How long a pending or running preview keeps counting. Past this it is taken
#: as lost (its worker died, its enqueue vanished) and stops costing the user.
PREVIEW_IN_FLIGHT_S = 900.0


def _counting_preview(user_info_id: int, now: float):
    """The WHERE clause of a preview that counts toward the hourly limit (D6).

    The one definition shared by :func:`previews_in_last_hour` and
    :func:`preview_slot_frees_at`, so the count and the Retry-After can never
    disagree about which rows cost the user a slot.
    """
    return and_(
        DBVideoJob.user_info_id == user_info_id,
        DBVideoJob.kind == "preview",
        DBVideoJob.created_at > now - PREVIEW_WINDOW_S,
        or_(
            DBVideoJob.status == "done",
            and_(DBVideoJob.status == "failed",
                 DBVideoJob.started_at.is_not(None),
                 DBVideoJob.completed_at.is_not(None),
                 DBVideoJob.completed_at
                 <= DBVideoJob.created_at + PREVIEW_IN_FLIGHT_S),
            and_(DBVideoJob.status.in_(("pending", "running")),
                 DBVideoJob.created_at > now - PREVIEW_IN_FLIGHT_S),
        ),
    )


def previews_in_last_hour(sess, user_info_id: int, now: float | None = None) -> int:
    """Preview jobs that count toward the user's hourly rate limit (D6).

    Counted: previews created in the last hour that are ``done``, ``failed``
    after starting and within :data:`PREVIEW_IN_FLIGHT_S` of creation (a
    timed-out or OOM-killed attempt still used a worker), or
    ``pending``/``running`` and younger than :data:`PREVIEW_IN_FLIGHT_S`. A
    preview that failed before it started, or has ``expired``, does not count.
    The window is open at its old end: a row exactly one hour old has left it.

    The in-flight bound on ``failed`` is what keeps a row from coming back: a
    preview orphaned in ``running`` stops counting at 15 minutes, and when the
    hourly sweep later fails it (``started_at`` kept, ``completed_at`` well
    past 15 minutes) it must not start counting again.
    """
    now = time.time() if now is None else now
    return int(
        sess.exec(
            select(func.count(DBVideoJob.id)).where(
                _counting_preview(user_info_id, now))
        ).one()
    )


def preview_slot_frees_at(sess, user_info_id: int, now: float | None = None,
                          limit: int = 10) -> float | None:
    """The earliest instant the preview count drops below ``limit``, or None.

    None when the user is already under ``limit``. Otherwise every counting
    row — ``done``, counted ``failed``, ``pending`` or ``running`` — is taken to
    leave the count at ``created_at +`` :data:`PREVIEW_WINDOW_S`, and the count
    first goes below ``limit`` when ``count - limit + 1`` of them have left.

    The forecast assumes in-flight previews complete, which is the normal path:
    a preview finishes in about a minute and then counts for the full hour. A
    lost preview drops out earlier, at ``created_at +``
    :data:`PREVIEW_IN_FLIGHT_S`, so it makes the answer an over-estimate — the
    safe direction, since a Retry-After means "not before".
    """
    now = time.time() if now is None else now
    created = sess.exec(
        select(DBVideoJob.created_at).where(
            _counting_preview(user_info_id, now))
    ).all()
    excess = len(created) - limit
    if excess < 0:
        return None
    leaves = sorted(c + PREVIEW_WINDOW_S for c in created)
    return leaves[excess]


def ensure_video_quota(sess, user_info_id: int, now: float | None = None) -> None:
    """Raise :class:`QuotaExceeded` if starting one more video is not allowed.

    ``user_info_id`` is the *requester*: on a shared trip the companion who asks
    for the render spends their own allowance, not the owner's (D12).
    """
    if not quotas_enforced():
        return
    state = plan_state(sess, user_info_id, now)
    plan = state.plan
    limit = limits_for(plan).max_videos_per_month
    used = videos_this_month(sess, user_info_id, now)
    if over_quota(used, 1, limit):
        raise QuotaExceeded(
            f"Your plan includes {limit} video{'s' if limit != 1 else ''} per "
            "month. Upgrade to make more.",
            plan=plan, limit=limit, used=used, needed=used + 1,
            resource="videos", subscribed=state.subscribed,
            account_id=user_info_id,
        )


def trip_days_used(sess, project_id: int, *extra_dates) -> int:
    """How many days the trip would span once ``extra_dates`` are part of it."""
    first, last = project_day_bounds(sess, project_id)
    return span_days(*bounds([first, last, *extra_dates]))


def ensure_trip_days_quota(
    sess,
    project_id: int,
    owner_id: int,
    *extra_dates,
    now: float | None = None,
) -> None:
    """Raise :class:`QuotaExceeded` if dating something would stretch the trip
    past the plan's limit.

    ``extra_dates`` are the dates about to join the trip — a memory's date, an
    imported activity's, a new ``trip_start``. A date that already falls inside
    the trip's span changes nothing and is always allowed; only the ones that
    push the first or last day outwards can fail.

    The *owner's* plan applies, like storage: a companion editing a shared trip
    spends the owner's allowance, not their own.
    """
    if not quotas_enforced():
        return
    used = trip_days_used(sess, project_id)
    prospective = trip_days_used(sess, project_id, *extra_dates)
    ensure_trip_span_quota(sess, owner_id, used, prospective, now=now)


def ensure_trip_span_quota(
    sess,
    owner_id: int,
    used: int,
    prospective: int,
    now: float | None = None,
) -> None:
    """Raise :class:`QuotaExceeded` if a trip going from ``used`` days to
    ``prospective`` days breaks the owner's plan limit.

    The one place the trip-length rule lives: :func:`ensure_trip_days_quota`
    measures the two spans from the dates about to join, a trip import
    (#492) from the trip before and after its write.
    """
    if not quotas_enforced():
        return
    state = plan_state(sess, owner_id, now)
    plan = state.plan
    limit = limits_for(plan).max_trip_days
    if limit is None:
        return
    # Only a change that makes the trip *longer* can fail. An action that leaves
    # the span alone — or shortens it — is always allowed, so a trip that was
    # already too long when the limits arrived stays fully editable instead of
    # freezing solid, and clearing a date is never refused.
    if prospective > limit and prospective > used:
        raise QuotaExceeded(
            f"That would make this trip {prospective} days long, and your plan "
            f"covers {limit}. Upgrade for longer trips.",
            plan=plan, limit=limit, used=used, needed=prospective,
            resource="trip_days", subscribed=state.subscribed,
            account_id=owner_id,
        )


def quota_body(exc: QuotaExceeded) -> dict:
    """The fields of a 402 ``quota_exceeded`` body, without ``request_id``.

    One builder for the refusal handler and for anything else that reports a
    limit in the same shape (#716), so the two cannot drift. ``subscribed`` and
    ``account_id`` appear only when the raiser said them.
    """
    body = {
        "detail": str(exc),
        "code": "quota_exceeded",
        "resource": exc.resource,
        "plan": exc.plan,
        "limit": exc.limit,
        "used": exc.used,
        "needed": exc.needed,
    }
    if exc.subscribed is not None:
        body["subscribed"] = exc.subscribed
    if exc.account_id is not None:
        body["account_id"] = exc.account_id
    return body


def plan_display_name(plan: str) -> str:
    """Name to show for a plan id — falls back sanely for an unknown one."""
    return plan_name(plan if known_plan(plan) else FREE)
