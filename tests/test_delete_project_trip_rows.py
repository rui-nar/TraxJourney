"""Deleting a trip removes the rows that grant access to it (#681, U3R2-1).

Companions, invite links, email invites, sync settings and share visits are
keyed by the trip's row id. Left behind, they named whatever trip later held
that id: an old companion saw it under "shared with me" with the old role, and
an old invite token joined it. Job rows stay — a running worker reads its own.
"""
from __future__ import annotations

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import models.billing  # noqa: F401 — registers every table on the metadata
import models.db as db_module
from models.project_db import (
    DBProject,
    DBProjectInvite,
    DBProjectMember,
    DBProjectPendingInvite,
    DBProjectSyncMeta,
    DBShareVisit,
    DBVideoJob,
)
from models.user import UserInfo
from src.project.project_repo import ProjectRepo

_TRIP_ROWS = (DBProjectMember, DBProjectInvite, DBProjectPendingInvite,
              DBProjectSyncMeta, DBShareVisit)


@pytest.fixture
def engine(monkeypatch):
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", test_engine)
    SQLModel.metadata.create_all(test_engine)
    return test_engine


def _mk_user(sess, email) -> int:
    ui = UserInfo(display_name=email, email=email)
    sess.add(ui)
    sess.commit()
    return ui.id


def _mk_trip(sess, owner: int, name: str, companion: int) -> int:
    """A trip with one row in each of the five tables, and one video job."""
    proj = DBProject(user_info_id=owner, name=name)
    sess.add(proj)
    sess.commit()
    pid = proj.id
    sess.add(DBProjectMember(project_id=pid, user_info_id=companion,
                             role="co-owner", invited_by=owner))
    sess.add(DBProjectInvite(project_id=pid, created_by=owner))
    sess.add(DBProjectPendingInvite(project_id=pid, email=f"{name}@x.io",
                                    invited_by=owner))
    sess.add(DBProjectSyncMeta(project_id=pid))
    sess.add(DBShareVisit(project_id=pid, token_type="full",
                          visitor_type="anonymous", anonymous_id="v"))
    sess.add(DBVideoJob(project_id=pid, user_info_id=owner))
    sess.commit()
    return pid


def _project_ids(sess, model) -> list[int]:
    return sorted(sess.exec(select(model.project_id)).all())


def test_deleting_a_trip_removes_its_members_invites_sync_and_visits(engine):
    with Session(engine) as sess:
        owner = _mk_user(sess, "owner@x.io")
        companion = _mk_user(sess, "comp@x.io")
        kept = _mk_trip(sess, owner, "Kept", companion)
        gone = _mk_trip(sess, owner, "Gone", companion)

    with Session(engine) as sess:
        assert ProjectRepo().delete_project(sess, gone) is True

    with Session(engine) as sess:
        for model in _TRIP_ROWS:
            assert _project_ids(sess, model) == [kept], model.__tablename__
        # A worker running a job for the deleted trip still finds its row.
        assert _project_ids(sess, DBVideoJob) == [kept, gone]


def test_a_trip_created_after_deleting_the_newest_inherits_nothing(engine):
    with Session(engine) as sess:
        owner = _mk_user(sess, "owner@x.io")
        companion = _mk_user(sess, "comp@x.io")
        newest = _mk_trip(sess, owner, "Gone", companion)

    with Session(engine) as sess:
        assert ProjectRepo().delete_project(sess, newest) is True

    with Session(engine) as sess:
        fresh = DBProject(user_info_id=owner, name="Fresh")
        sess.add(fresh)
        sess.commit()
        assert fresh.id != newest
        for model in _TRIP_ROWS:
            assert sess.exec(
                select(model).where(model.project_id == fresh.id)).all() == []
            assert sess.exec(
                select(model).where(model.project_id == newest)).all() == []
