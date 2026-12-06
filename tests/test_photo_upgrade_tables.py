"""Photo-upgrade scan, album-photo and suggestion tables (issue #33, D8).

The three tables go with their trip and with the account of the person who
ran the scan, and a person has at most one active scan per trip.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import models.billing  # noqa: F401 — registers every table on the metadata
import models.db as db_module
import src.admin.storage as storage_mod
from models.project_db import (
    DBPhotoUpgradeAsset,
    DBPhotoUpgradeScan,
    DBPhotoUpgradeSuggestion,
    DBProject,
    delete_photo_upgrade_scans,
)
from models.user import LocalUser, UserInfo
from src.auth.account_deletion import delete_user_and_data
from src.project.project_repo import ProjectRepo


@pytest.fixture
def engine(monkeypatch, tmp_path):
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", test_engine)
    monkeypatch.setattr(storage_mod, "_DATA_DIR", str(tmp_path))
    SQLModel.metadata.create_all(test_engine)
    return test_engine


def _mk_user(sess, email) -> int:
    local = LocalUser(username=email, password_hash=b"x")
    sess.add(local)
    sess.commit()
    ui = UserInfo(local_auth_id=local.id, display_name=email, email=email)
    sess.add(ui)
    sess.commit()
    return ui.id


def _mk_project(sess, owner: int, name: str) -> int:
    proj = DBProject(user_info_id=owner, name=name)
    sess.add(proj)
    sess.commit()
    return proj.id


def _mk_scan(sess, project_id: int, user_id: int, status: str = "ready") -> int:
    """A scan with one album photo and one suggestion."""
    scan = DBPhotoUpgradeScan(project_id=project_id, user_info_id=user_id,
                              album_id="album", status=status)
    sess.add(scan)
    sess.commit()
    sess.add(DBPhotoUpgradeAsset(scan_id=scan.id, asset_id="a1",
                                 local_date="2026-05-01"))
    sess.add(DBPhotoUpgradeSuggestion(
        scan_id=scan.id, artifact_kind="memory", artifact_id=1,
        photo_uuid="u1", position=0, date="2026-05-01"))
    sess.commit()
    return scan.id


def _scan_ids(sess, model) -> set[int]:
    return set(sess.exec(select(model.scan_id)).all())


def _scans(sess) -> set[int]:
    return set(sess.exec(select(DBPhotoUpgradeScan.id)).all())


def test_deleting_a_project_removes_its_scans_assets_and_suggestions(engine):
    with Session(engine) as sess:
        owner = _mk_user(sess, "owner@x.io")
        companion = _mk_user(sess, "comp@x.io")
        trip = _mk_project(sess, owner, "Trip")
        other = _mk_project(sess, owner, "Other")
        gone = {_mk_scan(sess, trip, owner), _mk_scan(sess, trip, companion)}
        kept = _mk_scan(sess, other, owner)

    with Session(engine) as sess:
        assert ProjectRepo().delete_project(sess, owner, "Trip") is True

    with Session(engine) as sess:
        assert _scans(sess) == {kept}
        assert _scan_ids(sess, DBPhotoUpgradeAsset) == {kept}
        assert _scan_ids(sess, DBPhotoUpgradeSuggestion) == {kept}
        assert not gone & _scans(sess)


def test_deleting_an_account_removes_its_scans_in_other_peoples_projects(engine):
    with Session(engine) as sess:
        owner = _mk_user(sess, "owner@x.io")
        companion = _mk_user(sess, "comp@x.io")
        trip = _mk_project(sess, owner, "Trip")
        own_trip = _mk_project(sess, companion, "Mine")
        _mk_scan(sess, trip, companion)
        _mk_scan(sess, own_trip, companion)
        # The owner's scan of the companion's trip goes with that trip.
        _mk_scan(sess, own_trip, owner)
        kept = _mk_scan(sess, trip, owner)

    with Session(engine) as sess:
        delete_user_and_data(sess, companion)

    with Session(engine) as sess:
        assert _scans(sess) == {kept}
        assert _scan_ids(sess, DBPhotoUpgradeAsset) == {kept}
        assert _scan_ids(sess, DBPhotoUpgradeSuggestion) == {kept}


def test_the_helper_deletes_only_the_selected_scans_with_their_rows(engine):
    """A predicate selecting some scans of a trip removes those and every row
    of theirs; the other scans keep their rows."""
    with Session(engine) as sess:
        uid = _mk_user(sess, "a@x.io")
        pid = _mk_project(sess, uid, "Trip")
        gone = {_mk_scan(sess, pid, uid, status="ready"),
                _mk_scan(sess, pid, uid, status="failed")}
        kept = {_mk_scan(sess, pid, uid, status="pending")}
        applying = _mk_scan(sess, pid, uid, status="ready")
        sess.get(DBPhotoUpgradeScan, applying).apply_status = "running"
        sess.commit()
        kept.add(applying)

        n = delete_photo_upgrade_scans(
            sess,
            DBPhotoUpgradeScan.project_id == pid,
            DBPhotoUpgradeScan.status.in_(("ready", "failed")),
            DBPhotoUpgradeScan.apply_status.not_in(("pending", "running")),
        )
        sess.commit()
        assert n == 2

    with Session(engine) as sess:
        assert _scans(sess) == kept
        assert _scan_ids(sess, DBPhotoUpgradeAsset) == kept
        assert _scan_ids(sess, DBPhotoUpgradeSuggestion) == kept
        assert delete_photo_upgrade_scans(
            sess, DBPhotoUpgradeScan.id.in_(sorted(gone))) == 0


def test_the_helper_refuses_to_run_without_a_condition(engine):
    """No condition would be DELETEs with no WHERE, emptying all three tables
    for every user: refused, and nothing is deleted."""
    with Session(engine) as sess:
        uid = _mk_user(sess, "a@x.io")
        pid = _mk_project(sess, uid, "Trip")
        sid = _mk_scan(sess, pid, uid)
        with pytest.raises(ValueError):
            delete_photo_upgrade_scans(sess)
        sess.commit()

    with Session(engine) as sess:
        assert _scans(sess) == {sid}
        assert _scan_ids(sess, DBPhotoUpgradeAsset) == {sid}
        assert _scan_ids(sess, DBPhotoUpgradeSuggestion) == {sid}


def test_the_helper_honours_an_apply_that_starts_before_its_delete(tmp_path):
    """An apply another connection commits after the caller read the scan,
    just before the helper's first DELETE runs, is honoured: the condition is
    evaluated in the DELETE itself, not read beforehand. File-backed SQLite,
    so the two connections are real and separate."""
    url = f"sqlite:///{(tmp_path / 'race.db').as_posix()}"
    eng = create_engine(url)
    other = create_engine(url)
    SQLModel.metadata.create_all(eng)
    try:
        with Session(eng) as sess:
            uid = _mk_user(sess, "a@x.io")
            pid = _mk_project(sess, uid, "Trip")
            racing = _mk_scan(sess, pid, uid, status="ready")
            idle = _mk_scan(sess, pid, uid, status="ready")
            # The caller has seen both scans with no apply.
            assert sess.get(DBPhotoUpgradeScan, racing).apply_status == "idle"

            started = []

            def start_apply(conn, cursor, statement, *args):
                # The API's POST apply commits on another connection, once,
                # just before the first DELETE.
                if not started and statement.lstrip().upper().startswith("DELETE"):
                    started.append(True)
                    with other.begin() as oconn:
                        oconn.execute(text(
                            "UPDATE photoupgradescan SET apply_status = 'pending' "
                            "WHERE id = :id"), {"id": racing})

            event.listen(eng, "before_cursor_execute", start_apply)
            try:
                n = delete_photo_upgrade_scans(
                    sess,
                    DBPhotoUpgradeScan.project_id == pid,
                    DBPhotoUpgradeScan.apply_status.not_in(("pending", "running")),
                )
                sess.commit()
            finally:
                event.remove(eng, "before_cursor_execute", start_apply)
            assert started and n == 1

        with Session(eng) as sess:
            assert _scans(sess) == {racing}
            assert _scan_ids(sess, DBPhotoUpgradeAsset) == {racing}
            assert _scan_ids(sess, DBPhotoUpgradeSuggestion) == {racing}
            assert idle not in _scans(sess)
    finally:
        eng.dispose()
        other.dispose()


@pytest.mark.parametrize("first", ["pending", "scanning"])
@pytest.mark.parametrize("second", ["pending", "scanning"])
def test_a_second_active_scan_is_refused(engine, first, second):
    with Session(engine) as sess:
        uid = _mk_user(sess, "a@x.io")
        pid = _mk_project(sess, uid, "Trip")
        _mk_scan(sess, pid, uid, status=first)
        with pytest.raises(IntegrityError):
            _mk_scan(sess, pid, uid, status=second)


@pytest.mark.parametrize("finished", ["ready", "failed"])
def test_an_active_scan_beside_a_finished_one_is_allowed(engine, finished):
    with Session(engine) as sess:
        uid = _mk_user(sess, "a@x.io")
        other = _mk_user(sess, "b@x.io")
        pid = _mk_project(sess, uid, "Trip")
        _mk_scan(sess, pid, uid, status=finished)
        _mk_scan(sess, pid, uid, status=finished)
        _mk_scan(sess, pid, uid, status="pending")
        # Another person's active scan of the same trip is theirs.
        _mk_scan(sess, pid, other, status="scanning")
        assert len(_scans(sess)) == 4


def test_the_migration_refuses_a_second_active_scan(tmp_path, monkeypatch):
    """The partial unique index is created by the migration too, not only by
    the model metadata."""
    db_path = tmp_path / "scans.db"
    url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")

    insert = text(
        "INSERT INTO photoupgradescan (project_id, user_info_id, album_id, status) "
        "VALUES (1, 1, 'album', :s)")
    eng = create_engine(url)
    try:
        with eng.begin() as conn:
            conn.execute(insert, {"s": "ready"})
            conn.execute(insert, {"s": "pending"})
        with pytest.raises(IntegrityError):
            with eng.begin() as conn:
                conn.execute(insert, {"s": "scanning"})
    finally:
        eng.dispose()


def test_the_original_size_columns_come_and_go_with_their_migration(tmp_path, monkeypatch):
    """``original_width``/``original_height`` (b9d3e6f1a274) exist at head
    and are dropped again by its downgrade."""
    db_path = tmp_path / "sizes.db"
    url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)

    def columns() -> set:
        eng = create_engine(url)
        try:
            with eng.connect() as conn:
                return {row[1] for row in conn.execute(text("PRAGMA table_info(photoupgradeasset)"))}
        finally:
            eng.dispose()

    command.upgrade(cfg, "head")
    assert {"original_width", "original_height", "width", "height"} <= columns()

    command.downgrade(cfg, "f4a8c2d61e37")
    after = columns()
    assert "original_width" not in after and "original_height" not in after
    assert {"width", "height", "ahash"} <= after

    command.upgrade(cfg, "head")
    assert {"original_width", "original_height"} <= columns()


def test_the_rejected_pairs_column_comes_and_goes_with_its_migration(tmp_path, monkeypatch):
    """``rejected_pairs_json`` (c5a1e8d27f40, U9-R1-1) exists at head, reads
    as ``[]`` on a scan written before it, and its downgrade drops it."""
    db_path = tmp_path / "pairs.db"
    url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    eng = create_engine(url)
    try:
        command.upgrade(cfg, "b9d3e6f1a274")
        with eng.begin() as conn:
            conn.execute(text("INSERT INTO photoupgradescan (project_id, user_info_id, "
                              "album_id, status) VALUES (1, 1, 'album', 'ready')"))
        command.upgrade(cfg, "head")
        with eng.connect() as conn:
            assert conn.execute(text(
                "SELECT rejected_pairs_json FROM photoupgradescan")).scalar_one() == "[]"
        command.downgrade(cfg, "b9d3e6f1a274")
        with eng.connect() as conn:
            cols = {row[1] for row in conn.execute(text("PRAGMA table_info(photoupgradescan)"))}
        assert "rejected_pairs_json" not in cols and "status" in cols
    finally:
        eng.dispose()


def test_the_chosen_columns_come_and_go_with_their_migration(tmp_path, monkeypatch):
    """``chosen`` and ``selected_by_person`` (d7e2a9c4b158, #657) exist at
    head, read as false on a suggestion written before them, and their
    downgrade drops both."""
    db_path = tmp_path / "chosen.db"
    url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    eng = create_engine(url)

    def columns() -> set:
        with eng.connect() as conn:
            return {row[1] for row in conn.execute(
                text("PRAGMA table_info(photoupgradesuggestion)"))}

    try:
        command.upgrade(cfg, "c5a1e8d27f40")
        with eng.begin() as conn:
            conn.execute(text(
                "INSERT INTO photoupgradesuggestion (scan_id, artifact_kind, artifact_id, "
                "photo_uuid, position, date, state, selected, alternatives_json) "
                "VALUES (1, 'memory', 1, 'u1', 0, '2026-05-01', 'proposed', 1, '[]')"))
        command.upgrade(cfg, "head")
        with eng.connect() as conn:
            assert conn.execute(text(
                "SELECT chosen, selected_by_person FROM photoupgradesuggestion")).one() == (0, 0)
        command.downgrade(cfg, "c5a1e8d27f40")
        after = columns()
        assert "chosen" not in after and "selected_by_person" not in after
        assert {"selected", "asset_id"} <= after
    finally:
        eng.dispose()


def test_a_new_suggestion_is_neither_chosen_nor_ticked_by_the_person(engine):
    with Session(engine) as sess:
        uid = _mk_user(sess, "a@x.io")
        pid = _mk_project(sess, uid, "Trip")
        sid = _mk_scan(sess, pid, uid)
        # Written without the ORM too, so the server default is what answers.
        sess.execute(text(
            "INSERT INTO photoupgradesuggestion (scan_id, artifact_kind, artifact_id, "
            "photo_uuid, position, date, state, selected, alternatives_json) "
            "VALUES (:s, 'memory', 1, 'u2', 1, '2026-05-01', 'proposed', 0, '[]')"),
            {"s": sid})
        sess.commit()
        rows = sess.exec(select(DBPhotoUpgradeSuggestion)).all()
        assert len(rows) == 2
        assert all(r.chosen is False and r.selected_by_person is False for r in rows)
