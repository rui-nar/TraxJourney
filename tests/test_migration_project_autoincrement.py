"""Trip ids are never reused (issue #681).

SQLite without AUTOINCREMENT gives a new row ``max(id) + 1``, so deleting the
newest trip handed its id to the next one created — and caches, job payloads
and share links keyed by project id would then name a stranger's trip. The
migration rebuilds ``project`` as AUTOINCREMENT on a database that already has
trips, and rows in the many tables that reference ``project.id``; these tests
run it on one.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from models.project_db import DBProject

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_BEFORE = "e3b9c4d8a2f1"
_REVISION = "f4c8a2e6d1b9"


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    db_path = tmp_path / "project_autoinc.db"
    url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config(str(_PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    config.attributes["db_path"] = db_path
    return config


def _connect(cfg):
    """Closed on exit: ``with sqlite3.connect()`` alone only ends the
    transaction, and a connection left open holds the file under the next
    migration step."""
    return closing(sqlite3.connect(cfg.attributes["db_path"]))


def _insert_project(conn, project_id: int | None, name: str, public_id: str) -> int:
    cur = conn.execute(
        "INSERT INTO project (id, user_info_id, name, version, filter_state_json, "
        "created_at, updated_at, public_id) VALUES (?, 1, ?, 1, '{}', 1.0, 1.0, ?)",
        (project_id, name, public_id),
    )
    conn.commit()
    return cur.lastrowid


def _table_sql(conn, table: str = "project") -> str:
    return conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()[0]


def _shape(conn) -> dict:
    """Everything the rebuild must keep on ``project``: indexes (with their
    SQL), foreign keys, and each column's type, nullability and default."""
    return {
        "indexes": sorted(conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='project'"
        ).fetchall()),
        "foreign_keys": sorted(
            (r[2], r[3], r[4]) for r in conn.execute("PRAGMA foreign_key_list(project)")
        ),
        "columns": sorted(
            (r[1], r[2], r[3], r[4], r[5]) for r in conn.execute("PRAGMA table_info(project)")
        ),
    }


def _child_tables(conn) -> list[str]:
    """Every table with a foreign key to ``project``."""
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )]
    return sorted(
        t for t in tables
        if any(fk[2] == "project" for fk in conn.execute(f"PRAGMA foreign_key_list({t})"))
    )


def _seed_child(conn, table: str, project_id: int, n: int) -> None:
    """One row in *table* for *project_id*, every NOT NULL column without a
    default filled with a value of its type."""
    values: dict[str, object] = {}
    for _cid, col, typ, notnull, default, _pk in conn.execute(f"PRAGMA table_info({table})"):
        if col == "project_id":
            values[col] = project_id
        elif col == "id":
            values[col] = n
        elif notnull and default is None:
            typ = typ.upper()
            values[col] = (
                n if typ.startswith("INT") else
                1.0 if typ.startswith("FLOAT") else
                0 if typ.startswith("BOOL") else
                f"{table}-{n}"
            )
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(values.values()))


def _dump(conn, tables: list[str]) -> dict[str, list[tuple]]:
    return {t: conn.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall() for t in tables}


def test_rows_children_and_indexes_survive_the_rebuild(cfg):
    command.upgrade(cfg, _BEFORE)
    with _connect(cfg) as conn:
        _insert_project(conn, 2, "Alps", "pub-a")
        _insert_project(conn, 5, "Andes", "pub-b")
        children = _child_tables(conn)
        n = 100
        for table in children:
            for project_id in (2, 5):
                n += 1
                _seed_child(conn, table, project_id, n)
        conn.commit()
        projects_before = conn.execute("SELECT * FROM project ORDER BY id").fetchall()
        children_before = _dump(conn, children)
        shape_before = _shape(conn)
        assert "AUTOINCREMENT" not in _table_sql(conn).upper()

    # Rows of several kinds, so a rebuild that dropped any of them shows.
    for kind in ("projectitem", "memory", "journalentry", "projectmember",
                 "sharevisit", "routejob", "videojob", "projectsyncmeta"):
        assert kind in children
        assert len(children_before[kind]) == 2

    command.upgrade(cfg, _REVISION)

    with _connect(cfg) as conn:
        assert "AUTOINCREMENT" in _table_sql(conn).upper()
        assert conn.execute("SELECT * FROM project ORDER BY id").fetchall() == projects_before
        assert _dump(conn, children) == children_before
        assert _shape(conn) == shape_before
        # Children still reference the rebuilt table by name.
        for table in children:
            assert "REFERENCES project (id)" in _table_sql(conn, table)
            assert "_alembic_tmp" not in _table_sql(conn, table)
            assert conn.execute(
                f"SELECT count(*) FROM {table} WHERE project_id NOT IN (SELECT id FROM project)"
            ).fetchone() == (0,)
        indexes = dict(shape_before["indexes"])
        assert "UNIQUE" in indexes["ix_project_public_id"].upper()
        assert "UNIQUE" in indexes["uq_project_user_name"].upper()


def test_public_id_stays_unique(cfg):
    command.upgrade(cfg, _BEFORE)
    with _connect(cfg) as conn:
        _insert_project(conn, 1, "Alps", "pub-a")
    command.upgrade(cfg, _REVISION)

    with _connect(cfg) as conn:
        assert conn.execute("SELECT public_id FROM project").fetchall() == [("pub-a",)]
        with pytest.raises(sqlite3.IntegrityError):
            _insert_project(conn, None, "Andes", "pub-a")


def test_a_deleted_newest_id_is_not_handed_out_again(cfg):
    command.upgrade(cfg, _BEFORE)
    with _connect(cfg) as conn:
        _insert_project(conn, 3, "Alps", "pub-a")
        _insert_project(conn, 9, "Andes", "pub-b")
    command.upgrade(cfg, _REVISION)

    with _connect(cfg) as conn:
        assert conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name='project'"
        ).fetchone() == (9,)
        newest = _insert_project(conn, None, "Atlas", "pub-c")
        assert newest == 10
        conn.execute("DELETE FROM project WHERE id = ?", (newest,))
        conn.commit()
        assert _insert_project(conn, None, "Alborz", "pub-d") == newest + 1


def test_downgrade_then_upgrade_keeps_rows(cfg):
    command.upgrade(cfg, _REVISION)
    with _connect(cfg) as conn:
        _insert_project(conn, 5, "Alps", "pub-a")
        _seed_child(conn, "memory", 5, 1)
        conn.commit()

    command.downgrade(cfg, _BEFORE)

    with _connect(cfg) as conn:
        assert "AUTOINCREMENT" not in _table_sql(conn).upper()
        assert conn.execute("SELECT id, public_id FROM project").fetchall() == [(5, "pub-a")]
        assert conn.execute("SELECT id, project_id FROM memory").fetchall() == [(1, 5)]

    command.upgrade(cfg, _REVISION)

    with _connect(cfg) as conn:
        assert "AUTOINCREMENT" in _table_sql(conn).upper()
        assert conn.execute("SELECT id, public_id FROM project").fetchall() == [(5, "pub-a")]
        assert conn.execute("SELECT id, project_id FROM memory").fetchall() == [(1, 5)]


def test_the_model_itself_never_reuses_an_id():
    """Tables built from metadata (tests, a fresh install) behave the same."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        first = DBProject(user_info_id=1, name="Alps")
        sess.add(first)
        sess.commit()
        old_id = first.id
        sess.delete(first)
        sess.commit()

        second = DBProject(user_info_id=1, name="Andes")
        sess.add(second)
        sess.commit()
        assert second.id != old_id


_TRIP_ROWS = ("projectmember", "projectinvite", "projectpendinginvite",
              "projectsyncmeta", "sharevisit")


def test_a_deleted_trips_leftovers_are_not_inherited(cfg):
    """A deleted trip left member, invite, sync and visit rows behind, and job
    rows (kept on purpose). The next trip must neither find the first kind
    nor take an id the second still names (U3R2-1)."""
    command.upgrade(cfg, _BEFORE)
    with _connect(cfg) as conn:
        _insert_project(conn, 2, "Alps", "pub-a")
        # Trip 7 was deleted (once the newest); trip 4 too.
        for n, table in enumerate(_TRIP_ROWS):
            _seed_child(conn, table, 2, 100 + n)
            _seed_child(conn, table, 7, 200 + n)
            _seed_child(conn, table, 4, 300 + n)
        _seed_child(conn, "videojob", 7, 400)
        _seed_child(conn, "routejob", 9, 401)
        conn.commit()

    command.upgrade(cfg, _REVISION)

    with _connect(cfg) as conn:
        for table in _TRIP_ROWS:
            assert conn.execute(
                f"SELECT DISTINCT project_id FROM {table}"
            ).fetchall() == [(2,)], table
        # Job rows stay, and the sequence starts above every id they name.
        assert conn.execute("SELECT project_id FROM videojob").fetchall() == [(7,)]
        assert conn.execute("SELECT project_id FROM routejob").fetchall() == [(9,)]
        assert conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name='project'"
        ).fetchone() == (9,)
        assert _insert_project(conn, None, "Andes", "pub-b") == 10
