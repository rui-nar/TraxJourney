"""Tables kept for the admin dashboard alone, owned by no account.

``FunnelCohort`` holds the frozen totals of one sign-up week of the funnel
report (#715): how many accounts signed up that week, and how many of them
created a trip, exported, and started paying inside their window
(``src.admin.funnel``). A row is written once, when its week has closed, and
never changed after: poster rows expiring, a subscription changing or an
account being deleted cannot move a closed week's numbers. It names no account.
"""
from __future__ import annotations

import datetime
import time

import sqlalchemy
import sqlmodel


class FunnelCohort(sqlmodel.SQLModel, table=True):
    """One closed sign-up week of the funnel, frozen (#715, Decision 5).

    The unique ``week_start`` is what makes a second freeze of the same week —
    two workers at once — fail instead of writing a second row.
    """

    __tablename__ = "funnel_cohort"
    __table_args__ = (
        sqlalchemy.UniqueConstraint("week_start", name="uq_funnel_cohort_week_start"),
    )

    id: int | None = sqlmodel.Field(default=None, primary_key=True)
    # The Monday, UTC, the week starts on.
    week_start: datetime.date
    # The window each account was observed for, in days, when this was frozen.
    window_days: int
    signed_up: int
    first_trip: int
    exported: int
    paid: int
    # When the row was written, unix seconds.
    frozen_at: float = sqlmodel.Field(default_factory=time.time)
    # Frozen more than two days after the week closed: poster use, deleted
    # accounts and trips, and early paid starts may be undercounted.
    late: bool = sqlmodel.Field(default=False)
