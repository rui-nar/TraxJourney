"""make project ids AUTOINCREMENT, so they are never reused (issue #681)

Without AUTOINCREMENT, SQLite gives a new row ``max(id) + 1`` — so deleting
the newest trip hands its id to the next one created. Since #681 that id
outlives the row: the share-link cache, route/video/poster job payloads and
other caches key by project id, and a reused id would then name a stranger's
trip.

Three steps:

1. Rows a deleted trip left behind in ``projectmember``, ``projectinvite``,
   ``projectpendinginvite``, ``projectsyncmeta`` and ``sharevisit`` are
   deleted. Trip deletion did not remove them, and they grant access: a trip
   that got the id would inherit the old companions, invite links, sync
   settings and share visits (U3R2-1). Where foreign keys are enforced there
   are none, so this is a no-op outside SQLite.
2. SQLite cannot add AUTOINCREMENT to an existing table, so the table is
   rebuilt (batch mode: copy, drop, rename), exactly as ``6abe17b5d61f`` did
   for ``userinfo`` (#429). Rows, ids and indexes (``ix_project_public_id``,
   ``uq_project_user_name``, ...) are kept.
3. ``sqlite_sequence`` is set to the highest id that ``project`` or any table
   referencing it still names. Copying the rows alone would set it to the
   highest surviving trip id, and the next trip would then take the id of a
   deleted newer trip whose job rows (``videojob``, ``routejob``, ...) are
   still there — job rows are kept on purpose, so a running worker finds its
   own. An id deleted before this migration that no row names any more can
   still be handed out once; nothing names it, so nothing is inherited.

Many tables reference ``project.id``. The rebuild leaves their rows alone:
no connection turns ``PRAGMA foreign_keys`` on (models/db.py, alembic/env.py),
and none of those keys has an ``ON DELETE`` action, so dropping the old table
deletes nothing in them; their ``REFERENCES project (id)`` names the table, so
it resolves to the rebuilt one after the rename. ``d7f2a4c9e1b6`` and
``c4e2a9f1b7d3`` already rebuilt this table the same way.

Postgres (and any other backend) already never reuses sequence values, so
steps 2 and 3 are SQLite-only. The downgrade rebuilds the table without
AUTOINCREMENT; the deleted orphans are not restored.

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

# Rows that grant access to a trip, or describe it, and go with it.
_TRIP_ROWS = ("projectmember", "projectinvite", "projectpendinginvite",
              "projectsyncmeta", "sharevisit")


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


def _referencing_columns(conn) -> list[tuple[str, str]]:
    """``(table, column)`` for every foreign key to ``project``, from the
    live schema, so a table added later counts without a change here."""
    tables = [r[0] for r in conn.execute(sa.text(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ))]
    return [
        (table, fk[3])
        for table in tables
        for fk in conn.execute(sa.text(f'PRAGMA foreign_key_list("{table}")'))
        if fk[2] == "project"
    ]


def _seed_sequence() -> None:
    conn = op.get_bind()
    highest = conn.execute(sa.text("SELECT max(id) FROM project")).scalar() or 0
    for table, column in _referencing_columns(conn):
        named = conn.execute(sa.text(f'SELECT max("{column}") FROM "{table}"')).scalar()
        highest = max(highest, named or 0)
    if highest:
        conn.execute(sa.text("DELETE FROM sqlite_sequence WHERE name = 'project'"))
        conn.execute(sa.text(
            "INSERT INTO sqlite_sequence (name, seq) VALUES ('project', :seq)"),
            {"seq": highest})


def upgrade() -> None:
    for table in _TRIP_ROWS:
        op.execute(sa.text(
            f"DELETE FROM {table} WHERE project_id NOT IN (SELECT id FROM project)"))
    if op.get_bind().dialect.name != "sqlite":
        return
    _rebuild(True)
    _seed_sequence()


def downgrade() -> None:
    _rebuild(False)
