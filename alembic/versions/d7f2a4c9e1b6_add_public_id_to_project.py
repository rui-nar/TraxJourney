"""add public_id to project (#681)

Gives every trip a permanent, random identifier, called ``trip_id`` on the
wire, so a trip can be addressed without its name, which a rename changes.
Follows ``memory.public_id`` (a7b8c9d0e1f2, b8c9d0e1f2a3) in one step:

* the column is added nullable;
* every existing trip is backfilled with its own ``uuid4().hex``;
* the column is made NOT NULL (a table rebuild on SQLite) and given a unique
  index.

The downgrade drops the index and the column.

Revision ID: d7f2a4c9e1b6
Revises: c5a1e8d27f40
Create Date: 2026-12-04 00:00:00.000000

"""
import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd7f2a4c9e1b6'
down_revision: Union[str, Sequence[str], None] = 'c5a1e8d27f40'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('project', sa.Column('public_id', sa.String(), nullable=True))

    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id FROM project WHERE public_id IS NULL")
    ).fetchall()
    for (project_id,) in rows:
        conn.execute(
            sa.text("UPDATE project SET public_id = :pid WHERE id = :id"),
            {"pid": uuid.uuid4().hex, "id": project_id},
        )

    with op.batch_alter_table('project') as batch_op:
        batch_op.alter_column('public_id', existing_type=sa.String(), nullable=False)
        batch_op.create_index('ix_project_public_id', ['public_id'], unique=True)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('project') as batch_op:
        batch_op.drop_index('ix_project_public_id')
        batch_op.drop_column('public_id')
