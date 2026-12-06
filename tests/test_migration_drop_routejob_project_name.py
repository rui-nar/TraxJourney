"""Migration test for e3b9c4d8a2f1 — drop ``routejob.project_name`` (#681, U3).

A route job runs by ``project_id``: the upgrade drops the name it kept and
leaves every job, and the table's indexes, in place. The downgrade restores
the column from ``project.name`` — an empty name for a job whose trip is
gone — NOT NULL, as the table was created. Hermetic: a throwaway SQLite DB.
"""
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import MetaData, Table, create_engine, insert, inspect, text

from models.project_db import DBProject

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_PREV_REV = "d7f2a4c9e1b6"
_DROP_REV = "e3b9c4d8a2f1"


def _cfg(db_path: Path) -> Config:
    cfg = Config(str(_PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    return cfg


@pytest.fixture()
def db(tmp_path, monkeypatch):
    db_path = tmp_path / "routejob_name.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    return db_path


def _seed_project(engine, project_id: int, name: str) -> None:
    """A project row with every NOT NULL column its model default."""
    obj = DBProject(id=project_id, user_info_id=1, name=name)
    data = {k: v for k, v in obj.__dict__.items() if not k.startswith("_sa_")}
    tbl = Table("project", MetaData(), autoload_with=engine)
    with engine.begin() as conn:
        conn.execute(insert(tbl), {k: v for k, v in data.items() if k in tbl.columns})


def _seed_job(engine, job_id: int, project_id: int, project_name: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO routejob (id, project_id, user_info_id, project_name, segment_id, "
            "status, params_json, created_at, attempts) "
            "VALUES (:id, :p, 1, :n, 'seg', 'pending', '{}', 1.0, 0)"),
            {"id": job_id, "p": project_id, "n": project_name})


def test_upgrade_drops_the_name_and_keeps_the_jobs(db):
    cfg = _cfg(db)
    command.upgrade(cfg, _PREV_REV)
    engine = create_engine(f"sqlite:///{db.as_posix()}")
    _seed_project(engine, 1, "Alps")
    _seed_job(engine, 1, 1, "Alps")
    _seed_job(engine, 2, 1, "an old name")

    command.upgrade(cfg, _DROP_REV)

    insp = inspect(engine)
    assert "project_name" not in {c["name"] for c in insp.get_columns("routejob")}
    assert {i["name"] for i in insp.get_indexes("routejob")} == {
        "ix_routejob_project_id", "ix_routejob_user_info_id",
        "ix_routejob_segment_id", "ix_routejob_status"}
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT id, project_id FROM routejob ORDER BY id")).all()
    assert [tuple(r) for r in rows] == [(1, 1), (2, 1)]
    engine.dispose()


def test_downgrade_restores_the_name_from_the_trip(db):
    cfg = _cfg(db)
    command.upgrade(cfg, _DROP_REV)
    engine = create_engine(f"sqlite:///{db.as_posix()}")
    _seed_project(engine, 1, "Pyrenees")
    with engine.begin() as conn:
        for job_id, project_id in ((1, 1), (2, 99)):     # 99: a trip that is gone
            conn.execute(text(
                "INSERT INTO routejob (id, project_id, user_info_id, segment_id, status, "
                "params_json, created_at, attempts) "
                "VALUES (:id, :p, 1, 'seg', 'pending', '{}', 1.0, 0)"),
                {"id": job_id, "p": project_id})

    command.downgrade(cfg, _PREV_REV)

    cols = {c["name"]: c for c in inspect(engine).get_columns("routejob")}
    assert cols["project_name"]["nullable"] is False
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT id, project_name FROM routejob ORDER BY id")).all()
    assert [tuple(r) for r in rows] == [(1, "Pyrenees"), (2, "")]
    engine.dispose()
