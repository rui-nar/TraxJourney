"""make project ids AUTOINCREMENT, so they are never reused (issue #681)

Without AUTOINCREMENT, SQLite gives a new row ``max(id) + 1`` — so deleting
the newest trip hands its id to the next one created. Since #681 that id
outlives the row: the share-link cache, route/video/poster job payloads and
other caches key by project id, and a reused id would then name a stranger's
trip.

SQLite cannot add AUTOINCREMENT to an existing table, so the table is rebuilt
(batch mode: copy, drop, rename), exactly as ``6abe17b5d61f`` did for
``userinfo`` (#429). Rows, ids and indexes (``ix_project_public_id``,
``uq_project_user_name``, ...) are kept, and copying the rows sets
``sqlite_sequence`` to the current max id, so the next trip gets a fresh one.
An id deleted *before* this migration that was above the current max can
still be handed out once; nothing records it any more.

Many tables reference ``project.id``. The rebuild leaves their rows alone:
no connection turns ``PRAGMA foreign_keys`` on (models/db.py, alembic/env.py),
and none of those keys has an ``ON DELETE`` action, so dropping the old table
deletes nothing in them; their ``REFERENCES project (id)`` names the table, so
it resolves to the rebuilt one after the rename. ``d7f2a4c9e1b6`` and
``c4e2a9f1b7d3`` already rebuilt this table the same way.

Postgres (and any other backend) already never reuses sequence values, so
this is SQLite-only.

Revision ID: f4c8a2e6d1b9
Revises: e3b9c4d8a2f1
Create Date: 2026-12-05

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'f4c8a2e6d1b9'
down_revision: Union[str, Sequence[str], None] = 'e3b9c4d8a2f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _rebuild(autoincrement: bool) -> None:
    if op.get_bind().dialect.name != "sqlite":
        return
    # Re-runnable after a run that died half-way, as in 4b9d2e7a1c63: pysqlite
    # autocommits the batch's CREATE TABLE before the copy's transaction opens.
    op.execute(sa.text("DROP TABLE IF EXISTS _alembic_tmp_project"))
    with op.batch_alter_table(
        "project",
        recreate="always",
        table_kwargs={"sqlite_autoincrement": autoincrement},
    ):
        pass


def upgrade() -> None:
    _rebuild(True)


def downgrade() -> None:
    _rebuild(False)
