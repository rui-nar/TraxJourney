"""add funnel_cohort (#715, Decision 5)

``funnel_cohort`` holds the frozen totals of one closed sign-up week of the
admin funnel report, one row per week; the unique ``week_start`` makes a
second freeze of the same week fail. It references no account, so account
deletion never touches it.

Nothing is backfilled: the hourly job freezes every closed week with sign-ups
on its first run, and marks those frozen late.

The downgrade drops the table and every frozen week with it; the next freeze
after an upgrade recomputes them from what is left, marked late.

Revision ID: d3f7b2a9c541
Revises: c8e1a4d7f2b6
Create Date: 2026-12-08 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd3f7b2a9c541'
down_revision: Union[str, Sequence[str], None] = 'c8e1a4d7f2b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'funnel_cohort',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('week_start', sa.Date(), nullable=False),
        sa.Column('window_days', sa.Integer(), nullable=False),
        sa.Column('signed_up', sa.Integer(), nullable=False),
        sa.Column('first_trip', sa.Integer(), nullable=False),
        sa.Column('exported', sa.Integer(), nullable=False),
        sa.Column('paid', sa.Integer(), nullable=False),
        sa.Column('frozen_at', sa.Float(), nullable=False),
        sa.Column('late', sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('week_start', name='uq_funnel_cohort_week_start'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('funnel_cohort')
