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
    project_count,
    storage_used,
    trip_days_used,
)
from src.billing.plans import limits_for, over_quota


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
