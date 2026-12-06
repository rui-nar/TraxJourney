"""record the person's picks and ticks on photo upgrade suggestions (#657, D2)

``photoupgradesuggestion`` gains ``chosen``, true once the person chose the
row's album photo ("Choose another"), and ``selected_by_person``, true when
the row's tick is the person's own call rather than the matcher's default.
A new scan carries both from the earlier review. Existing rows get false on
both, so their picks and ticks read as the matcher's.

The downgrade drops both columns.

Revision ID: d7e2a9c4b158
Revises: c5a1e8d27f40
Create Date: 2026-12-06 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd7e2a9c4b158'
down_revision: Union[str, Sequence[str], None] = 'c5a1e8d27f40'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('photoupgradesuggestion', sa.Column(
        'chosen', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('photoupgradesuggestion', sa.Column(
        'selected_by_person', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('photoupgradesuggestion', schema=None) as batch_op:
        batch_op.drop_column('selected_by_person')
        batch_op.drop_column('chosen')
