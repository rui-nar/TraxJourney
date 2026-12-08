"""add photo_fetch (#716, Decision 3)

``photo_fetch`` records the memory photos fetched from a URL in the background
that are still running (``queued``) or that a plan left out (``left_out``),
one row per (memory, URL). ``GET /api/projects/{trip_id}/photo-fetches`` reads
it. AUTOINCREMENT, so a row replaced by a later post never hands its id to the
next one: the task that was given the old id then finds it gone and records
nothing.

The rows go with their memory, trip and account; ``delete_user_and_data``
deletes them by hand, as for every table. Nothing is backfilled.

The downgrade drops the table: what was recorded is lost, and the previous
server never reads it.

Revision ID: d2a7c4e9b815
Revises: d3f7b2a9c541
Create Date: 2026-12-08 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd2a7c4e9b815'
down_revision: Union[str, Sequence[str], None] = 'd3f7b2a9c541'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'photo_fetch',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('memory_id', sa.Integer(), nullable=False),
        sa.Column('account_id', sa.Integer(), nullable=False),
        sa.Column('url_hash', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('bytes', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(['account_id'], ['userinfo.id']),
        sa.ForeignKeyConstraint(['memory_id'], ['memory.id']),
        sa.ForeignKeyConstraint(['project_id'], ['project.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('memory_id', 'url_hash',
                            name='uq_photo_fetch_memory_id_url_hash'),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f('ix_photo_fetch_project_id'),
                    'photo_fetch', ['project_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_photo_fetch_project_id'), table_name='photo_fetch')
    op.drop_table('photo_fetch')
