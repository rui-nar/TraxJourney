"""An activity row its trip lets go of is deleted (issues #509, #592).

Regression (#509): removing an activity from its last trip, or deleting the
trip, unlinked the timeline item and left the row (name, track, prepared
geometry) in the database for good, reachable from nowhere. Split families
were worse: the trip's tails stayed and kept naming the root.

Since #592 every row belongs to the one trip holding it, so "its last trip" is
simply "its trip": another trip holding the same Strava activity has a row of
its own and keeps it. A row goes once no item references it, unless a piece
of its split family still names it as root: then it goes with the last such
piece. A file-backed SQLite is used throughout, as the routes open sessions of
their own.
"""
from __future__ import annotations

import logging

import polyline as polyline_lib
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

import models.db as db_module
from api.deps import get_current_user
from api.router import app
from models.project_db import (
    DBActivity,
    DBActivityGeoPrepared,
    DBProject,
    DBProjectItem,
    DBProjectMember,
)
from models.user import UserInfo

_TRACK = [(48.0, 2.0), (48.0, 2.01), (48.0, 2.02)]


def _trip_id(name: str, owner: int | None = None) -> str:
    """The trip_id (#681) of the trip named *name* — *owner*'s, when given."""
    import models.db
    from models.project_db import DBProject
    from sqlmodel import select
    with models.db.get_session() as sess:
        query = select(DBProject.public_id).where(DBProject.name == name)
        if owner is not None:
            query = query.where(DBProject.user_info_id == owner)
        return sess.exec(query).one()


@pytest.fixture
def engine(monkeypatch, tmp_path):
    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'orphans.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_TRIP_DAYS", "FREE_MAX_PROJECTS"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)
    try:
        yield engine
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


# ── Seeding ────────────────────────────────────────────────────────────────────

def _user(engine, name: str) -> int:
    with Session(engine) as sess:
        u = UserInfo(display_name=name, email=f"{name}@e.com")
        sess.add(u)
        sess.commit()
        return u.id


def _activity(engine, act_id: int, owner: int, name: str = "Ride", **kw) -> None:
    """An activity row and its prepared geometry."""
    with Session(engine) as sess:
        sess.add(DBActivity(id=act_id, user_info_id=owner, name=name, type="Ride",
                            start_date=kw.pop("start_date", "2026-06-10T09:00:00Z"),
                            **kw))
        sess.add(DBActivityGeoPrepared(activity_id=act_id, version=1, blob=b"geo"))
        sess.commit()


def _split_family(engine, owner: int, root: int = 111) -> tuple[int, int]:
    """Root *root* split into three: tail -5 cut out of the root, tail -6 cut
    out of tail -5. Named as split_activity names them."""
    _activity(engine, root, owner, name="Ride (1/3)", split_base_name="Ride",
              is_edited=True, start_date="2026-06-10T09:00:00Z")
    _activity(engine, -5, owner, name="Ride (2/3)", split_root_id=root,
              split_parent_id=root, start_date="2026-06-10T10:00:00Z")
    _activity(engine, -6, owner, name="Ride (3/3)", split_root_id=root,
              split_parent_id=-5, start_date="2026-06-10T11:00:00Z")
    return -5, -6


def _trip(engine, owner: int, name: str, activity_ids, members=()) -> int:
    with Session(engine) as sess:
        proj = DBProject(user_info_id=owner, name=name)
        sess.add(proj)
        sess.commit()
        for pos, aid in enumerate(activity_ids):
            sess.add(DBProjectItem(project_id=proj.id, position=pos,
                                   item_type="activity", activity_id=aid))
        for member in members:
            sess.add(DBProjectMember(project_id=proj.id, user_info_id=member,
                                     role="editor", invited_by=owner))
        sess.commit()
        return proj.id


def _leave(engine, project_id: int, member: int) -> None:
    with Session(engine) as sess:
        for row in sess.exec(select(DBProjectMember).where(
                DBProjectMember.project_id == project_id,
                DBProjectMember.user_info_id == member)).all():
            sess.delete(row)
        sess.commit()


def _as(uid: int) -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(uid), "email": "x@e.com"}
    return TestClient(app)


def _remove(uid: int, trip: str, index: int, owner: int | None = None) -> None:
    url = f"/api/projects/{_trip_id(trip, owner or uid)}/items/{index}"
    resp = _as(uid).delete(url)
    assert resp.status_code == 204, resp.text


def _delete_trip(uid: int, trip: str) -> None:
    resp = _as(uid).delete(f"/api/projects/{_trip_id(trip)}")
    assert resp.status_code == 204, resp.text


def _rows(engine) -> set[int]:
    with Session(engine) as sess:
        return set(sess.exec(select(DBActivity.id)).all())


def _prepared(engine) -> set[int]:
    with Session(engine) as sess:
        return set(sess.exec(select(DBActivityGeoPrepared.activity_id)).all())


# ── Removing an item ───────────────────────────────────────────────────────────

def test_removing_an_activity_from_its_trip_deletes_it(engine):
    uid = _user(engine, "owner")
    _activity(engine, 1, uid)
    _activity(engine, 2, uid)
    _trip(engine, uid, "Trip", [1, 2])

    _remove(uid, "Trip", 0)

    assert _rows(engine) == {2}
    assert _prepared(engine) == {2}


def test_removing_an_activity_from_one_trip_keeps_the_other_trips_copy(engine):
    """The same Strava activity in two trips is two rows (#592): removing it
    from one deletes that trip's row only."""
    uid = _user(engine, "owner")
    _activity(engine, 1, uid, strava_id=900, strava_user_id=uid)
    _activity(engine, 2, uid, strava_id=900, strava_user_id=uid)
    _trip(engine, uid, "Trip", [1])
    _trip(engine, uid, "Other", [2])

    _remove(uid, "Trip", 0)

    assert _rows(engine) == {2}
    assert _prepared(engine) == {2}


def test_owner_removing_a_companions_activity_deletes_it(engine):
    """The cleanup considers the removed row whoever owns it (plan R1-3)."""
    owner = _user(engine, "owner")
    companion = _user(engine, "companion")
    _activity(engine, 7, companion)
    _trip(engine, owner, "Trip", [7], members=[companion])

    _remove(owner, "Trip", 0)

    assert _rows(engine) == set()
    assert _prepared(engine) == set()


def test_an_editor_removing_their_own_activity_deletes_it(engine):
    owner = _user(engine, "owner")
    companion = _user(engine, "companion")
    _activity(engine, 7, companion)
    _trip(engine, owner, "Trip", [7], members=[companion])

    _remove(companion, "Trip", 0, owner=owner)

    assert _rows(engine) == set()
    assert _prepared(engine) == set()


def test_removing_the_head_then_the_last_tail_deletes_the_root(engine):
    """The root is kept while its tail is in the trip, and reconsidered when
    the tail goes (plan R1-6)."""
    uid = _user(engine, "owner")
    _activity(engine, 111, uid, name="Ride (1/2)", split_base_name="Ride", is_edited=True)
    _activity(engine, -5, uid, name="Ride (2/2)", split_root_id=111, split_parent_id=111,
              start_date="2026-06-10T10:00:00Z")
    _trip(engine, uid, "Trip", [111, -5])

    _remove(uid, "Trip", 0)
    assert _rows(engine) == {111, -5}

    _remove(uid, "Trip", 0)
    assert _rows(engine) == set()
    assert _prepared(engine) == set()


def test_owner_removes_a_departed_companions_split_tail_then_its_head(engine):
    """A companion imported and split the activity, then left the trip. The
    tail is freed all the same — the removed item proves it was this trip's —
    and once the head goes too, so does the root (plan R4-1)."""
    owner = _user(engine, "owner")
    companion = _user(engine, "companion")
    _activity(engine, 111, companion, name="Ride (1/2)", split_base_name="Ride",
              is_edited=True)
    _activity(engine, -5, companion, name="Ride (2/2)", split_root_id=111,
              split_parent_id=111, start_date="2026-06-10T10:00:00Z")
    trip = _trip(engine, owner, "Trip", [111, -5], members=[companion])
    _leave(engine, trip, companion)

    _remove(owner, "Trip", 1)
    assert _rows(engine) == {111}
    with Session(engine) as sess:
        assert sess.get(DBActivity, 111).name == "Ride"

    _remove(owner, "Trip", 0)
    assert _rows(engine) == set()
    assert _prepared(engine) == set()


# ── Deleting a split tail directly ────────────────────────────────────────────
#
# The Flutter panel deletes every negative-id item through
# DELETE .../activities/{id}/local, not the timeline route, so that route must
# reconsider the root too, under the same rule (review I-R1-1).

def _delete_local(uid: int, trip: str, act_id: int, owner: int | None = None) -> None:
    url = f"/api/projects/{_trip_id(trip, owner or uid)}/activities/{act_id}/local"
    resp = _as(uid).delete(url)
    assert resp.status_code == 204, resp.text


def test_removing_the_head_then_deleting_the_last_tail_locally_deletes_the_root(engine):
    uid = _user(engine, "owner")
    _activity(engine, 111, uid, name="Ride (1/2)", split_base_name="Ride", is_edited=True)
    _activity(engine, -5, uid, name="Ride (2/2)", split_root_id=111, split_parent_id=111,
              start_date="2026-06-10T10:00:00Z")
    _trip(engine, uid, "Trip", [111, -5])

    _remove(uid, "Trip", 0)
    assert _rows(engine) == {111, -5}

    _delete_local(uid, "Trip", -5)
    assert _rows(engine) == set()
    assert _prepared(engine) == set()


def test_owner_deleting_a_departed_companions_tail_locally_frees_it_and_its_root(engine):
    """The trip-rewrite gate would refuse a departed companion's row; a
    Strava tail the trip holds is the owner's to free all the same, and its
    root goes with it once nothing else holds it (F1-R1-1)."""
    owner = _user(engine, "owner")
    companion = _user(engine, "companion")
    _activity(engine, 111, companion, name="Ride (1/2)", split_base_name="Ride",
              is_edited=True)
    _activity(engine, -5, companion, name="Ride (2/2)", split_root_id=111,
              split_parent_id=111, start_date="2026-06-10T10:00:00Z")
    trip = _trip(engine, owner, "Trip", [111, -5], members=[companion])
    _leave(engine, trip, companion)

    _remove(owner, "Trip", 0)
    assert _rows(engine) == {111, -5}

    _delete_local(owner, "Trip", -5)
    assert _rows(engine) == set()
    assert _prepared(engine) == set()


def test_an_editor_deleting_a_tail_of_the_owners_split_locally_deletes_it(engine):
    """Any editor of the trip may delete its local rows (#592, plan Decision 9,
    owner answer EQ1-1): this was a 403 for anyone but the tail's account or
    the trip's owner."""
    owner = _user(engine, "owner")
    companion = _user(engine, "companion")
    _activity(engine, 111, owner, name="Ride (1/2)", split_base_name="Ride", is_edited=True)
    _activity(engine, -5, owner, name="Ride (2/2)", split_root_id=111, split_parent_id=111,
              start_date="2026-06-10T10:00:00Z")
    _activity(engine, 222, owner, name="Walk", start_date="2026-06-11T09:00:00Z")
    _trip(engine, owner, "Trip", [111, -5, 222], members=[companion])

    _delete_local(companion, "Trip", -5, owner=owner)

    assert _rows(engine) == {111, 222}
    assert _prepared(engine) == {111, 222}
    with Session(engine) as sess:
        assert not sess.exec(select(DBProjectItem).where(DBProjectItem.activity_id == -5)).first()
        assert {it.activity_id for it in sess.exec(select(DBProjectItem)).all()} == {111, 222}


def test_an_editor_deleting_a_tail_of_their_own_split_locally_frees_it_and_its_root(engine):
    owner = _user(engine, "owner")
    companion = _user(engine, "companion")
    _activity(engine, 111, companion, name="Ride (1/2)", split_base_name="Ride",
              is_edited=True)
    _activity(engine, -5, companion, name="Ride (2/2)", split_root_id=111,
              split_parent_id=111, start_date="2026-06-10T10:00:00Z")
    _trip(engine, owner, "Trip", [111, -5], members=[companion])

    _remove(companion, "Trip", 0, owner=owner)
    assert _rows(engine) == {111, -5}

    _delete_local(companion, "Trip", -5, owner=owner)
    assert _rows(engine) == set()
    assert _prepared(engine) == set()


# ── Deleting a trip ────────────────────────────────────────────────────────────

def test_deleting_a_trip_deletes_its_rows_and_keeps_the_other_trips(engine):
    """Activity 2 is in both trips as two rows (#592): the other trip keeps
    its own copy."""
    uid = _user(engine, "owner")
    for aid in (1, 2, 3, 4):
        _activity(engine, aid, uid)
    _trip(engine, uid, "Trip", [1, 2])
    _trip(engine, uid, "Other", [3, 4])

    _delete_trip(uid, "Trip")

    assert _rows(engine) == {3, 4}
    assert _prepared(engine) == {3, 4}


def test_deleting_a_trip_deletes_its_whole_split_family(engine):
    uid = _user(engine, "owner")
    _split_family(engine, uid)
    _trip(engine, uid, "Trip", [111, -5, -6])

    _delete_trip(uid, "Trip")

    assert _rows(engine) == set()
    assert _prepared(engine) == set()


def test_deleting_a_trip_leaves_another_trips_split_copy_alone(engine):
    """The other trip split its own copy: none of its rows is touched, and
    its cached copy has nothing to notice."""
    uid = _user(engine, "owner")
    _split_family(engine, uid)
    _activity(engine, 222, uid, name="Ride (1/2)", split_base_name="Ride", is_edited=True)
    _activity(engine, -7, uid, name="Ride (2/2)", split_root_id=222, split_parent_id=222,
              start_date="2026-06-10T10:00:00Z")
    _trip(engine, uid, "Trip", [111, -5, -6])
    other = _trip(engine, uid, "Other", [222, -7])
    with Session(engine) as sess:
        version_before = sess.get(DBProject, other).lock_version

    _delete_trip(uid, "Trip")

    assert _rows(engine) == {222, -7}
    with Session(engine) as sess:
        assert sess.get(DBActivity, 222).name == "Ride (1/2)"
        assert sess.get(DBProject, other).lock_version == version_before


def test_deleting_a_trip_after_removing_the_head_deletes_the_head_too(engine):
    """The head left the timeline but stayed while its tails named it. The
    trip's items name only the tails; its deletion takes the head as well,
    leaving no row and no prepared row behind (U3R1-1)."""
    uid = _user(engine, "owner")
    _split_family(engine, uid)
    _trip(engine, uid, "Trip", [111, -5, -6])

    _remove(uid, "Trip", 0)
    assert _rows(engine) == {111, -5, -6}

    _delete_trip(uid, "Trip")

    assert _rows(engine) == set()
    assert _prepared(engine) == set()


def test_deleting_a_trip_frees_a_departed_companions_split_family(engine):
    """Imported and split by a companion who has since left: the trip's
    tails are its own to delete, whoever cut them (plan R3-4)."""
    owner = _user(engine, "owner")
    companion = _user(engine, "companion")
    _split_family(engine, companion)
    trip = _trip(engine, owner, "Trip", [111, -5, -6], members=[companion])
    _leave(engine, trip, companion)

    _delete_trip(owner, "Trip")

    assert _rows(engine) == set()
    assert _prepared(engine) == set()


def test_a_root_kept_only_by_unreferenced_tails_is_logged(engine, caplog):
    """Tail -9 names the root but sits in no trip — as a split committed while
    the trip was being deleted would (plan R3-3). The root stays, and says so."""
    uid = _user(engine, "owner")
    _split_family(engine, uid)
    _activity(engine, -9, uid, name="Ride (4/4)", split_root_id=111,
              split_parent_id=111, start_date="2026-06-10T12:00:00Z")
    _trip(engine, uid, "Trip", [111, -5, -6])

    with caplog.at_level(logging.WARNING, logger="src.project.repo_activities"):
        _delete_trip(uid, "Trip")

    assert _rows(engine) == {111, -9}
    warnings = [r.getMessage() for r in caplog.records
                if r.name == "src.project.repo_activities" and r.levelno == logging.WARNING]
    assert warnings == ["activity 111 kept only by split tails no trip holds: [-9]"]


def test_deleting_a_trip_deletes_its_gpx_rows(engine):
    """Deleting a trip deletes its rows, whatever they came from (plan
    Decision 9)."""
    uid = _user(engine, "owner")
    _activity(engine, -40, uid, source="gpx")
    _trip(engine, uid, "Trip", [-40])

    _delete_trip(uid, "Trip")

    assert _rows(engine) == set()
    assert _prepared(engine) == set()


def test_deleting_a_trip_deletes_exactly_its_rows(engine):
    """Strava activity 900 is in both trips, as rows 1 and 2; the trip also
    holds a companion's activity and a GPX row, and an unreferenced row sits
    alongside. Deleting the trip deletes its three rows and their prepared
    geometry, and nothing else (#592, plan Decision 9)."""
    owner = _user(engine, "owner")
    companion = _user(engine, "companion")
    _activity(engine, 1, owner, strava_id=900, strava_user_id=owner)
    _activity(engine, 2, owner, strava_id=900, strava_user_id=owner)
    _activity(engine, 3, owner, strava_id=901, strava_user_id=companion)
    _activity(engine, -40, owner, source="gpx")
    _activity(engine, 4, owner, strava_id=902, strava_user_id=owner)
    _trip(engine, owner, "Trip", [1, 3, -40], members=[companion])
    other = _trip(engine, owner, "Other", [2])
    with Session(engine) as sess:
        version_before = sess.get(DBProject, other).lock_version

    _delete_trip(owner, "Trip")

    assert _rows(engine) == {2, 4}
    assert _prepared(engine) == {2, 4}
    with Session(engine) as sess:
        assert sess.get(DBProject, other).lock_version == version_before


# ── Strava ─────────────────────────────────────────────────────────────────────

def _raw_strava_activity(act_id: int) -> dict:
    return {
        "id": act_id, "name": "Ride", "type": "Ride",
        "distance": 1000.0, "moving_time": 100, "elapsed_time": 120,
        "total_elevation_gain": 0.0,
        "start_date": "2026-06-10T09:00:00Z", "start_date_local": "2026-06-10T09:00:00Z",
        "map": {"summary_polyline": polyline_lib.encode(_TRACK)},
    }


def test_a_refresh_that_outlives_its_row_warns_and_recreates_nothing(engine, caplog):
    """Guard U6-R1-1: the background re-fetch finds the row gone — the
    activity left its trip while Strava was answering. A row created now
    would belong to no trip, so none is."""
    from api.project_shared import _repo
    from src.models.activity import Activity

    uid = _user(engine, "owner")
    act = Activity.from_strava_api(_raw_strava_activity(900))

    with caplog.at_level(logging.WARNING, logger="src.project.repo_activities"):
        with Session(engine) as sess:
            _repo.force_update_activity(sess, uid, act)

    assert (f"refresh dropped for activity=900 user={uid}: row deleted while the "
            "re-fetch was in flight") in caplog.text
    assert _rows(engine) == set()


def test_a_disconnect_deletes_no_activity_rows(engine):
    """An activity stays in its trip when its importer disconnects Strava,
    and one no trip holds is harmless (plan Decision 9, review R1-9)."""
    uid = _user(engine, "owner")
    _activity(engine, 1, uid, strava_id=900, strava_user_id=uid)
    _activity(engine, 2, uid, strava_id=901, strava_user_id=uid)
    _trip(engine, uid, "Trip", [1])

    resp = _as(uid).delete("/api/strava/disconnect")
    assert resp.status_code == 204, resp.text

    assert _rows(engine) == {1, 2}
