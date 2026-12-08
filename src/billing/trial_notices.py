"""The two e-mails about a trial: three days before it ends, and when it has
ended (#718, Decision 8).

:func:`sweep_trial_notices` runs hourly in the API process. Each notice is
stamped on its :class:`~models.billing.PlanGrant` row and committed *before*
the message is sent, so a crash between the two loses a notice rather than
sending it twice. A notice that is skipped (no address, the account pays for at
least the trial's plan, stale news) is stamped all the same, so it is never
reconsidered.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone

from sqlalchemy import or_, update
from sqlmodel import select

from models.billing import PlanGrant, Subscription
from models.db import get_session
from models.user import UserInfo
from src.billing import over_plan
from src.billing.entitlements import (
    billing_enabled,
    plan_display_name,
    plan_state,
    quotas_enforced,
)
from src.billing.grants import TRIAL, stronger, trial_config
from src.billing.plans import _format_bytes
from src.brand import APP_NAME
from src.email.service import EmailMessage, get_email_service
from src.email.templates import render_trial_ended_email, render_trial_ending_email

_log = logging.getLogger(__name__)

#: How long before the end the reminder goes out.
REMINDER_BEFORE_S = 3 * 86400
# A trial no longer than this window is inside it from its first minute, so it
# gets no reminder: the e-mail would arrive at sign-up.
#: An ended trial first seen later than this after its end gets no e-mail: a
#: server that was down must not mail stale news.
STALE_AFTER_S = 7 * 86400


def _frontend_origin() -> str:
    """Base URL for the link in the e-mail, read at call time."""
    return os.environ.get("FRONTEND_ORIGIN", "http://localhost:5500")


def _written_date(ts: float) -> str:
    """``21 December 2026``, in UTC."""
    day = datetime.fromtimestamp(ts, tz=timezone.utc)
    return f"{day.day} {day:%B %Y}"


def _pays_for_trial_plan(sess, grant: PlanGrant, now: float) -> bool:
    """True when, leaving the trial aside, the account already has a plan at
    least as strong as the trial's: a live subscription or an admin override.
    The trial ending then changes nothing for it."""
    row = sess.exec(
        select(Subscription).where(Subscription.user_info_id == grant.user_info_id)
    ).first()
    base = (row.admin_override_plan if row is not None else "") or plan_state(
        sess, grant.user_info_id, now).subscribed_plan
    return stronger(base, grant.plan) == base


def _reason_line(reason: over_plan.Reason, plan_name: str) -> str:
    if reason.resource == "projects":
        return f"more trips than {plan_name} includes ({reason.used}; it includes {reason.limit})"
    if reason.resource == "storage":
        return (f"more photo storage than {plan_name} includes "
                f"({_format_bytes(reason.used)}; it includes {_format_bytes(reason.limit)})")
    return (f"a trip longer than {plan_name} covers ({reason.used} days long; "
            f"it covers {reason.limit} days)")


def _stamp(sess, grant_id: int, column, now: float) -> bool:
    """Stamp one notice if it is still unstamped, and commit. False when it was
    already stamped (nothing to send)."""
    result = sess.execute(
        update(PlanGrant)
        .where(PlanGrant.id == grant_id, column == 0)
        .values({column.key: now})
    )
    sess.commit()
    return result.rowcount == 1


def _ending_message(grant_id: int, now: float) -> EmailMessage | None:
    """Stamp the reminder; the message to send, or None when it is skipped."""
    with get_session() as sess:
        if not _stamp(sess, grant_id, PlanGrant.reminder_sent_at, now):
            return None
        grant = sess.get(PlanGrant, grant_id)
        user = sess.get(UserInfo, grant.user_info_id)
        if user is None or not user.email or _pays_for_trial_plan(sess, grant, now):
            return None
        if grant.ends_at - grant.starts_at <= REMINDER_BEFORE_S:
            return None
        plan_name = plan_display_name(grant.plan)
        end_date = _written_date(grant.ends_at)
        text_body, html_body = render_trial_ending_email(
            display_name=user.display_name or "",
            plan_name=plan_name,
            end_date=end_date,
            plan_url=f"{_frontend_origin()}/settings/plan",
        )
        return EmailMessage(
            to=user.email,
            subject=f"{plan_name} on your {APP_NAME} account ends on {end_date}",
            text_body=text_body,
            html_body=html_body,
        )


def _ended_message(grant_id: int, now: float) -> EmailMessage | None:
    """Stamp the end notice; the message to send, or None when it is skipped."""
    with get_session() as sess:
        if not _stamp(sess, grant_id, PlanGrant.ended_notice_sent_at, now):
            return None
        grant = sess.get(PlanGrant, grant_id)
        if now - grant.ends_at > STALE_AFTER_S:
            return None
        user = sess.get(UserInfo, grant.user_info_id)
        if user is None or not user.email or _pays_for_trial_plan(sess, grant, now):
            return None
        # The trial is over at ``now``, so the plan in force is the one after it.
        current = plan_state(sess, grant.user_info_id, now).plan
        current_name = plan_display_name(current)
        found = [] if not quotas_enforced() else over_plan.reasons(
            sess, grant.user_info_id, plan=current, now=now)
        paused = [_reason_line(r, current_name) for r in found]
        plan_name = plan_display_name(grant.plan)
        text_body, html_body = render_trial_ended_email(
            display_name=user.display_name or "",
            plan_name=plan_name,
            end_date=_written_date(grant.ends_at),
            current_plan_name=current_name,
            paused_reasons=paused,
            # Trip length alone pauses adding to that trip, not the account.
            trip_length_only=[r.resource for r in found] == ["trip_days"],
            plan_url=f"{_frontend_origin()}/settings/plan",
        )
        return EmailMessage(
            to=user.email,
            subject=f"{plan_name} on your {APP_NAME} account has ended",
            text_body=text_body,
            html_body=html_body,
        )


def _warn_if_owed(now: float) -> None:
    """Trials are switched off while some still run or just ended: say so once
    per sweep, because those accounts will get no notice."""
    with get_session() as sess:
        owed = len(sess.exec(
            select(PlanGrant.id).where(
                PlanGrant.source == TRIAL,
                PlanGrant.ends_at > now - STALE_AFTER_S,
                or_(PlanGrant.reminder_sent_at == 0,
                    PlanGrant.ended_notice_sent_at == 0),
            )
        ).all())
    if owed:
        _log.warning("trials disabled; %d running or recently ended trials "
                     "will get no notice", owed)


def sweep_trial_notices(now: float | None = None) -> int:
    """The API's hourly trial e-mail sweep. Returns how many e-mails it sent.
    Never raises: one failing account is logged and the sweep goes on.

    A no-op when billing is off or trials are off (``trial_config()``).
    """
    ts = time.time() if now is None else now
    try:
        if not billing_enabled():
            return 0
        if trial_config() is None:
            _warn_if_owed(ts)
            return 0
        with get_session() as sess:
            ending = list(sess.exec(select(PlanGrant.id).where(
                PlanGrant.source == TRIAL,
                PlanGrant.reminder_sent_at == 0,
                PlanGrant.ends_at - REMINDER_BEFORE_S <= ts,
                PlanGrant.ends_at > ts,
            )).all())
            ended = list(sess.exec(select(PlanGrant.id).where(
                PlanGrant.source == TRIAL,
                PlanGrant.ended_notice_sent_at == 0,
                PlanGrant.ends_at <= ts,
            )).all())
    except Exception:  # noqa: BLE001 — a scheduled job must not die loudly
        _log.exception("Trial notice sweep failed")
        return 0

    sent = 0
    for builder, grant_ids in ((_ending_message, ending), (_ended_message, ended)):
        for grant_id in grant_ids:
            try:
                message = builder(grant_id, ts)
                if message is None:
                    continue
                asyncio.run(get_email_service().send(message))
                sent += 1
            except Exception:  # noqa: BLE001 — one account must not stop the rest
                _log.exception("Trial notice for grant %s failed", grant_id)
    if sent:
        _log.info("Trial notice sweep: sent %d e-mail(s)", sent)
    return sent
