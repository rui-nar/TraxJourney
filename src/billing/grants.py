"""Plans given for a limited time, with no payment behind them (#718).

A grant is a :class:`~models.billing.PlanGrant` row. The only kind so far is
the trial a new account starts with; which plan and for how long are read from
``TRIAL_PLAN`` and ``TRIAL_DAYS`` on every call, like the other billing
settings, so trials can be retuned or switched off with a restart.

How a grant combines with what the account pays for is decided in
``entitlements.plan_state``; this module only reads grants and compares plans.
"""
from __future__ import annotations

import os
import time

from sqlmodel import select

from models.billing import PlanGrant
from src.billing.plans import PAID_PLANS, PLAN_ORDER, TIER_2

#: ``PlanGrant.source`` of a new account's trial.
TRIAL = "trial"

_DEFAULT_TRIAL_PLAN = TIER_2
_DEFAULT_TRIAL_DAYS = 14


def trial_config() -> tuple[str, int] | None:
    """The trial's plan and length in days, or None when trials are off.

    Off when ``TRIAL_DAYS`` is 0 or less or not a whole number, or when
    ``TRIAL_PLAN`` is not a paid plan: a trial of ``free`` grants nothing, and
    an unknown plan would be shown under a name nobody can buy.
    """
    plan = os.environ.get("TRIAL_PLAN", "").strip() or _DEFAULT_TRIAL_PLAN
    raw = os.environ.get("TRIAL_DAYS", "").strip()
    try:
        days = int(raw) if raw else _DEFAULT_TRIAL_DAYS
    except ValueError:
        return None
    if days <= 0 or plan not in PAID_PLANS:
        return None
    return plan, days


def live_grants(sess, user_info_id: int, now: float | None = None) -> list[PlanGrant]:
    """The account's grants in force at ``now``: ``starts_at <= now < ends_at``."""
    ts = time.time() if now is None else now
    return list(sess.exec(
        select(PlanGrant).where(
            PlanGrant.user_info_id == user_info_id,
            PlanGrant.starts_at <= ts,
            PlanGrant.ends_at > ts,
        )
    ).all())


def trial_row(sess, user_info_id: int) -> PlanGrant | None:
    """The account's trial, whether or not it is still in force."""
    return sess.exec(
        select(PlanGrant).where(
            PlanGrant.user_info_id == user_info_id,
            PlanGrant.source == TRIAL,
        )
    ).first()


def start_trial(sess, user_info_id: int, now: float | None = None) -> PlanGrant | None:
    """Add a new account's trial to ``sess``, without committing it.

    None, and nothing added, when billing is off (a self-hosted server grants
    nothing), when trials are off (:func:`trial_config`), or when the account
    already has a trial: a trial is once per account, even one that is over.
    The dates come from the server clock only.
    """
    # Imported here: entitlements imports this module.
    from src.billing.entitlements import billing_enabled

    if not billing_enabled():
        return None
    config = trial_config()
    if config is None or trial_row(sess, user_info_id) is not None:
        return None
    plan, days = config
    starts_at = time.time() if now is None else now
    grant = PlanGrant(
        user_info_id=user_info_id,
        plan=plan,
        source=TRIAL,
        starts_at=starts_at,
        ends_at=starts_at + days * 86400,
        created_at=starts_at,
    )
    sess.add(grant)
    return grant


def _rank(plan: str) -> int:
    """Position of a plan in :data:`PLAN_ORDER`; an unknown one ranks as free."""
    return PLAN_ORDER.index(plan) if plan in PLAN_ORDER else 0


def stronger(plan_a: str, plan_b: str) -> str:
    """The higher-ranked of two plans. Pure. On a tie, ``plan_a``."""
    return plan_b if _rank(plan_b) > _rank(plan_a) else plan_a
