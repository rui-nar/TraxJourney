"""drop routejob.project_name (#681)

A route job runs by ``project_id`` now (D7): the name it kept went stale on a
rename, which never updated it, and the job then lost its trip.

The downgrade restores the column from ``project.name``: it is added
nullable, filled from each job's trip (an empty name for a job whose trip is
gone), and made NOT NULL (a table rebuild on SQLite), as the table was
created.

Revision ID: e3b9c4d8a2f1
Revises: d7f2a4c9e1b6
Create Date: 2026-12-05 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e3b9c4d8a2f1'
down_revision: Union[str, Sequence[str], None] = 'd7f2a4c9e1b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('routejob') as batch_op:
        batch_op.drop_column('project_name')


def downgrade() -> None:
    """Downgrade schema."""
    op.add_column('routejob', sa.Column('project_name', sa.String(), nullable=True))
    op.execute(
        "UPDATE routejob SET project_name = COALESCE("
        "(SELECT project.name FROM project WHERE project.id = routejob.project_id), '')"
    )
    with op.batch_alter_table('routejob') as batch_op:
        batch_op.alter_column('project_name', existing_type=sa.String(), nullable=False)
