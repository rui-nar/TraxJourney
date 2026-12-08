"""Why an account holds more than its plan covers (#718, Decisions 6 and 7).

One rule, :func:`reasons`, shared by the refusal to add data, ``/me`` and the
trial-ended e-mail, so the three can never disagree. It measures; it does not
decide whether quotas are enforced — callers do.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlmodel import select

from models.project_db import DBProject
from src.billing.entitlements import (
    plan_for,
    plan_state,
    project_count,
    quotas_enforced,
    storage_used,
    trip_days_used,
)
from src.billing.plans import _format_bytes, limits_for, over_quota
from src.exceptions.errors import QuotaExceeded


@dataclass(frozen=True)
class Reason:
    """One limit the account is over: ``"projects"``, ``"storage"`` or
    ``"trip_days"``, with the plan's limit and what the account holds."""

    resource: str
    limit: int
    used: int


def reasons(
    sess,
    owner_id: int,
    project_id: int | None = None,
    plan: str | None = None,
    now: float | None = None,
) -> list[Reason]:
    """The limits of ``plan`` the account holds more than, in a fixed order.

    ``projects`` when it owns more trips than the plan allows, ``storage`` when
    it stores more bytes, ``trip_days`` when the trip ``project_id`` is longer
    than the plan allows — or, with no ``project_id``, when any trip it owns
    is (``used`` is then the longest one's length). A value exactly on a limit
    is inside the plan. ``plan`` defaults to the plan in force.
    """
    if plan is None:
        plan = plan_for(sess, owner_id, now)
    limits = limits_for(plan)
    out: list[Reason] = []

    trips = project_count(sess, owner_id)
    if over_quota(trips, 0, limits.max_projects):
        out.append(Reason("projects", limits.max_projects, trips))

    stored = storage_used(sess, owner_id)
    if over_quota(stored, 0, limits.max_storage_bytes):
        out.append(Reason("storage", limits.max_storage_bytes, stored))

    if limits.max_trip_days is not None:
        if project_id is not None:
            days = trip_days_used(sess, project_id)
        else:
            owned = sess.exec(
                select(DBProject.id).where(DBProject.user_info_id == owner_id)
            ).all()
            days = max((trip_days_used(sess, pid) for pid in owned), default=0)
        if over_quota(days, 0, limits.max_trip_days):
            out.append(Reason("trip_days", limits.max_trip_days, days))

    return out


def _refusal_message(reason: Reason) -> str:
    """What the user is told, one wording per reason: none tells them to
    remove trips when trips are not what is over."""
    if reason.resource == "projects":
        return (f"This account has {reason.used} trips and your plan covers "
                f"{reason.limit}. Everything you have stays available. To add "
                "more, choose a plan or remove some trips.")
    if reason.resource == "storage":
        return (f"This account stores {_format_bytes(reason.used)} of photos and "
                f"your plan covers {_format_bytes(reason.limit)}. Everything you "
                "have stays available. To add more, choose a plan or remove some "
                "photos.")
    return (f"This trip is {reason.used} days long and your plan covers "
            f"{reason.limit}. Everything in it stays available. To add to it, "
            "choose a plan.")


def ensure_can_add(
    sess,
    owner_id: int,
    project_id: int | None = None,
    now: float | None = None,
) -> None:
    """Raise :class:`QuotaExceeded` if the account ``owner_id`` holds more than
    its plan covers, so it may not add data (Decision 6).

    ``owner_id`` is whose plan applies: the trip's owner for anything added to
    a trip, a companion's write included. With ``project_id`` that trip's
    length counts too; without one only the account-level limits do, so a
    person is not refused because some other trip is long.

    The refusal names what the account already holds (``needed == used``), so
    the upgrade sheet recommends the plan that covers it. Reading, editing and
    deleting never come here: deleting is how an account gets back inside.
    """
    if not quotas_enforced():
        return
    state = plan_state(sess, owner_id, now)
    found = [r for r in reasons(sess, owner_id, project_id, plan=state.plan, now=now)
             if project_id is not None or r.resource != "trip_days"]
    if not found:
        return
    first = found[0]
    raise QuotaExceeded(
        _refusal_message(first),
        plan=state.plan, limit=first.limit, used=first.used, needed=first.used,
        resource=first.resource, subscribed=state.subscribed,
        account_id=owner_id,
    )
