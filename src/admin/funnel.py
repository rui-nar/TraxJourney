"""The admin funnel: sign-up → first trip → export → paid, per sign-up week (#715).

A cohort is the accounts that signed up in one week, Monday 00:00 UTC to the
next; admin accounts and accounts with no sign-up time (``created_at <= 0``)
are in none. Each account is observed for ``FUNNEL_WINDOW_DAYS`` from its own
sign-up, and a step counts only if it happened inside that window. Each step
is counted on its own, not as a subset of the one before.

A week is closed ``FUNNEL_GRACE_DAYS`` after its last account's window has
ended: the grace lets a poster or video requested at the end of a window
finish, and a subscription first seen there settle, before the week is read
for good. A step still counts by when it was requested or first seen, inside
the window, whatever its status was when the window ended. A closed week with
sign-ups is frozen into ``funnel_cohort`` by the hourly :func:`freeze_job` and
read from there from then on, so poster rows expiring, a subscription being
overwritten or an account being deleted cannot change it after the fact.
Nothing here records anything about a person: the rows are weekly totals.

Every timestamp is unix seconds, as stored.
"""
from __future__ import annotations

import datetime
import time

from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from models.admin_db import FunnelCohort
from models.billing import StoreSubscription
from models.db import get_session
from models.project_db import DBPosterJob, DBProject, DBVideoJob
from models.user import UserInfo
from src.billing.app_store import SANDBOX
from src.utils.logging import get_logger

_log = get_logger(__name__)

#: How long each account is observed from its sign-up (Decision 2): the
#: 14-day trial and a week to decide. Under the 30 days poster rows are kept
#: after they finish, so a week closes before its posters are swept.
FUNNEL_WINDOW_DAYS = 21
#: How long after the last window ends a week stays pending (Decision 4).
FUNNEL_GRACE_DAYS = 1

_DAY_S = 24 * 3600
_WEEK_S = 7 * _DAY_S
_WINDOW_S = FUNNEL_WINDOW_DAYS * _DAY_S
_GRACE_S = FUNNEL_GRACE_DAYS * _DAY_S
#: A closed week still unfrozen, or frozen, more than this after it closed is
#: late. One day: closing is day 29 for the week's earliest accounts, and
#: their finished posters are deleted at day 30.
_LATE_AFTER_S = 1 * _DAY_S

#: Subscription statuses that are not a payment: nothing was ever paid for
#: them. A trial that ended unpaid reads ``canceled`` and is counted; nothing
#: stored tells it from a cancellation after a payment. Accepted while no
#: store-native trial is sold (docs/BILLING.md, "Not in scope yet").
_UNPAID_STATUSES = ("none", "incomplete", "incomplete_expired", "trialing")

_POSTER_DONE = ("done",)
#: A finished video becomes ``expired`` when its file is swept; it was made.
_VIDEO_MADE = ("done", "expired")


def week_start(ts: float) -> datetime.date:
    """The Monday, UTC, of the week holding ``ts``."""
    day = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).date()
    return day - datetime.timedelta(days=day.weekday())


def _epoch(week: datetime.date) -> float:
    """Unix seconds of 00:00 UTC on ``week``."""
    return datetime.datetime(week.year, week.month, week.day,
                             tzinfo=datetime.timezone.utc).timestamp()


def _closes_at(week: datetime.date) -> float:
    """A grace after the window of the week's last possible account ends."""
    return _epoch(week) + _WEEK_S + _WINDOW_S + _GRACE_S


def is_closed(week: datetime.date, now: float) -> bool:
    """Whether every window of the week's accounts, and the grace, has ended."""
    return now >= _closes_at(week)


def _cohort_filter(start: float, end: float):
    """Accounts in a cohort that signed up in ``[start, end)``."""
    return (
        UserInfo.is_admin == False,  # noqa: E712
        UserInfo.created_at > 0,
        UserInfo.created_at >= start,
        UserInfo.created_at < end,
    )


def _in_window(col, now: float):
    """``col`` — when the step was requested or first seen — falls inside its
    account's window, and before ``now``. The status is judged as it is now,
    so a job finished or a subscription paid during the grace counts."""
    return (
        col >= UserInfo.created_at,
        col < UserInfo.created_at + _WINDOW_S,
        col < now,
    )


def _counts(sess, weeks: list[datetime.date], now: float) -> dict[datetime.date, dict]:
    """The four counts of each of ``weeks``: one query per step over the
    accounts of the whole span, bucketed by week here."""
    out = {w: {"signed_up": 0, "first_trip": 0, "exported": 0, "paid": 0}
           for w in weeks}
    if not weeks:
        return out
    span = _cohort_filter(_epoch(min(weeks)), _epoch(max(weeks)) + _WEEK_S)

    def tally(step: str, rows) -> None:
        for _uid, created_at in set(rows):
            week = week_start(created_at)
            if week in out:
                out[week][step] += 1

    tally("signed_up", sess.exec(
        select(UserInfo.id, UserInfo.created_at).where(*span)).all())
    tally("first_trip", sess.exec(
        select(UserInfo.id, UserInfo.created_at)
        .join(DBProject, DBProject.user_info_id == UserInfo.id)
        .where(*span, *_in_window(DBProject.created_at, now))
        .distinct()).all())
    posters = sess.exec(
        select(UserInfo.id, UserInfo.created_at)
        .join(DBPosterJob, DBPosterJob.user_info_id == UserInfo.id)
        .where(*span, DBPosterJob.status.in_(_POSTER_DONE),
               *_in_window(DBPosterJob.created_at, now))
        .distinct()).all()
    videos = sess.exec(
        select(UserInfo.id, UserInfo.created_at)
        .join(DBVideoJob, DBVideoJob.user_info_id == UserInfo.id)
        .where(*span, DBVideoJob.kind == "video",
               DBVideoJob.status.in_(_VIDEO_MADE),
               *_in_window(DBVideoJob.created_at, now))
        .distinct()).all()
    tally("exported", list(posters) + list(videos))
    tally("paid", sess.exec(
        select(UserInfo.id, UserInfo.created_at)
        .join(StoreSubscription, StoreSubscription.user_info_id == UserInfo.id)
        .where(*span, StoreSubscription.environment != SANDBOX,
               StoreSubscription.status.not_in(_UNPAID_STATUSES),
               *_in_window(StoreSubscription.created_at, now))
        .distinct()).all())
    return out


def compute(sess, week: datetime.date, now: float) -> dict:
    """The four counts of one week, from the live tables."""
    return _counts(sess, [week], now)[week]


def _frozen(sess, weeks=None) -> dict[datetime.date, FunnelCohort]:
    query = select(FunnelCohort)
    if weeks is not None:
        query = query.where(FunnelCohort.week_start.in_(list(weeks)))
    return {row.week_start: row for row in sess.exec(query).all()}


def freeze_closed(sess, now: float) -> int:
    """Freeze every closed week that has sign-ups and no row yet; returns how
    many rows it wrote. A row another worker wrote first is left as it is."""
    # A closed week's accounts all signed up at least a window ago.
    signups = sess.exec(
        select(UserInfo.created_at).where(*_cohort_filter(0, now - _WINDOW_S))).all()
    frozen = set(_frozen(sess))
    weeks = sorted({week_start(ts) for ts in signups} - frozen)
    weeks = [w for w in weeks if is_closed(w, now)]
    counts = _counts(sess, weeks, now)
    written = 0
    for week in weeks:
        sess.add(FunnelCohort(
            week_start=week, window_days=FUNNEL_WINDOW_DAYS, frozen_at=now,
            late=now > _closes_at(week) + _LATE_AFTER_S, **counts[week]))
        try:
            sess.commit()
            written += 1
        except IntegrityError:
            # Frozen meanwhile by another worker: theirs stands.
            sess.rollback()
    return written


def freeze_job() -> int:
    """The API's hourly freeze. Never raises."""
    try:
        with get_session() as sess:
            written = freeze_closed(sess, time.time())
    except Exception:  # noqa: BLE001 — a scheduled job must not die loudly
        _log.exception("Funnel freeze failed")
        return 0
    if written:
        _log.info("Funnel: froze %d closed week(s)", written)
    return written


def _rate(count: int, signed_up: int, pending: bool) -> float | None:
    return None if pending or not signed_up else count / signed_up


def report(sess, weeks: int, now: float) -> list[dict]:
    """The last ``weeks`` calendar weeks, newest first, with or without
    sign-ups: frozen weeks from the table, the others computed."""
    current = week_start(now)
    asked = [current - datetime.timedelta(weeks=i) for i in range(weeks)]
    frozen = _frozen(sess, asked)
    live = _counts(sess, [w for w in asked if w not in frozen], now)
    out = []
    for week in asked:
        row = frozen.get(week)
        if row is not None:
            counts = {"signed_up": row.signed_up, "first_trip": row.first_trip,
                      "exported": row.exported, "paid": row.paid}
            pending, late = False, row.late
        else:
            counts = live[week]
            pending = not is_closed(week, now)
            late = (not pending and counts["signed_up"] > 0
                    and now > _closes_at(week) + _LATE_AFTER_S)
        out.append({
            "week_start": week.isoformat(),
            **counts,
            "pending": pending,
            "late": late,
            **{f"{step}_rate": _rate(counts[step], counts["signed_up"], pending)
               for step in ("first_trip", "exported", "paid")},
        })
    return out
