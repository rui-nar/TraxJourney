"""add plan_grant (#718, Decision 2)

``plan_grant`` holds a plan given for a limited time with no payment behind
it, one row per grant; a new account's trial is the first kind
(``source = "trial"``). The unique ``(user_info_id, source)`` makes each kind
of grant once per account. The rows go with the account: the foreign key
cascades, and ``delete_user_and_data`` deletes them by hand for SQLite, where
foreign keys are not enforced.

Nothing is backfilled: accounts that exist when this ships get no grant.

The downgrade drops the table, which ends every grant in force.

Revision ID: c8e1a4d7f2b6
Revises: b5d2f8a1c937
Create Date: 2026-12-07 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c8e1a4d7f2b6'
down_revision: Union[str, Sequence[str], None] = 'b5d2f8a1c937'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'plan_grant',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_info_id', sa.Integer(), nullable=False),
        sa.Column('plan', sa.String(), nullable=False),
        sa.Column('source', sa.String(), nullable=False),
        sa.Column('starts_at', sa.Float(), nullable=False),
        sa.Column('ends_at', sa.Float(), nullable=False),
        sa.Column('created_at', sa.Float(), nullable=False),
        sa.Column('reminder_sent_at', sa.Float(), nullable=False),
        sa.Column('ended_notice_sent_at', sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(['user_info_id'], ['userinfo.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_info_id', 'source',
                            name='uq_plan_grant_user_info_id_source'),
    )
    op.create_index(op.f('ix_plan_grant_user_info_id'),
                    'plan_grant', ['user_info_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_plan_grant_user_info_id'), table_name='plan_grant')
    op.drop_table('plan_grant')
