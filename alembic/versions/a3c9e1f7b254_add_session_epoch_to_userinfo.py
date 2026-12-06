"""add session_epoch to userinfo (#693, Decision 4)

``userinfo`` gains ``session_epoch``, a counter every session token carries as
its ``sep`` claim. A token is accepted only while its ``sep`` equals the
account's epoch, so incrementing it ends every other session: a password
change, an admin reset and a self-service reset do. Existing rows get 0, which
is what a token issued before this column existed counts as, so the deploy
signs nobody out.

The downgrade drops the column.

Revision ID: a3c9e1f7b254
Revises: d7e2a9c4b158
Create Date: 2026-12-06 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a3c9e1f7b254'
down_revision: Union[str, Sequence[str], None] = 'd7e2a9c4b158'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'userinfo',
        sa.Column('session_epoch', sa.Integer(), nullable=False, server_default='0'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('userinfo', 'session_epoch')
