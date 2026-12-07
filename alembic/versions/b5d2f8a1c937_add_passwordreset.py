"""add passwordreset (#693, Decision 1)

``passwordreset`` holds a live self-service reset link, at most one per
account. Only the SHA-256 of the token is stored, so a copy of the database
cannot be used to take over an account with a pending reset. The rows go with
the account: the foreign key cascades, and ``delete_user_and_data`` deletes
them by hand for SQLite, where foreign keys are not enforced.

Nothing is backfilled: the table starts empty.

The downgrade drops the table, which ends every pending reset link.

Revision ID: b5d2f8a1c937
Revises: a3c9e1f7b254
Create Date: 2026-12-06 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b5d2f8a1c937'
down_revision: Union[str, Sequence[str], None] = 'a3c9e1f7b254'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'passwordreset',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_info_id', sa.Integer(), nullable=False),
        sa.Column('token_hash', sa.String(), nullable=False),
        sa.Column('email', sa.String(), nullable=False),
        sa.Column('expires_at', sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(['user_info_id'], ['userinfo.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_passwordreset_user_info_id'),
                    'passwordreset', ['user_info_id'], unique=True)
    op.create_index(op.f('ix_passwordreset_token_hash'),
                    'passwordreset', ['token_hash'], unique=True)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_passwordreset_token_hash'), table_name='passwordreset')
    op.drop_index(op.f('ix_passwordreset_user_info_id'), table_name='passwordreset')
    op.drop_table('passwordreset')
