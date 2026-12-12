"""Importing over a trip the user already has: "Replace" (issue #452).

``POST /api/projects/import?on_conflict=replace`` overwrites the content of the
existing trip with the file, and keeps the trip itself: its record, its share
links, its companions and invites, and the settings a .traxj import does not
read. What the file carries is rewritten from it:

* the timeline, people, groups and encounters;
* memories, matched to the trip's own by ``public_id`` and updated in place,
  so their photos, comments, likes and deep links survive; memories the file
  no longer has are deleted with their photos, comments, likes, translations
  and shared content;
* the owner's journal entries. A companion's private journal is not in the
  owner's export and is kept.

``lock_version`` advances before any item row is touched, so an editor open
on the old content gets a conflict instead of overwriting the new one.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import api.journal as journal_mod
import api.memories as memories_mod
import api.people as people_mod
import api.project_shared as project_shared_mod
import models.db as db_module
import src.admin.storage as storage_mod
import src.tile_renderer as tile_renderer
from api.deps import get_current_user
from models.billing import UserUsage
from models.project_db import (
    DBActivity,
    DBEncounter,
    DBJournalEntry,
    DBMemory,
    DBMemoryComment,
    DBMemoryLike,
    DBMemoryTranslation,
    DBPerson,
    DBPersonGroup,
    DBPhotoFetch,
    DBProject,
    DBProjectInvite,
    DBProjectItem,
    DBProjectMember,
    DBShareMemoryContent,
)
from models.user import UserInfo
from src.project.project_io import ProjectIO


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
def env(monkeypatch, tmp_path):
    import api.router as router

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", engine)
    # No share-tile pre-render: it reads the database from a pool thread while
    # the test goes on (#735), and on this one shared connection its session's
    # rollback split a request's transaction. Tiles are not under test here.
    monkeypatch.setattr(tile_renderer, "_submit", lambda *a, **k: None)
    for mod in (project_shared_mod, storage_mod, journal_mod, memories_mod, people_mod):
        monkeypatch.setattr(mod, "_DATA_DIR", str(tmp_path))
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_PROJECTS"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        users = {n: UserInfo(display_name=n.title(), email=f"{n}@e.com")
                 for n in ("owner", "companion")}
        for u in users.values():
            sess.add(u)
        sess.commit()
        ids = {n: u.id for n, u in users.items()}

    current = {"uid": ids["owner"]}
    router.app.dependency_overrides[get_current_user] = (
        lambda: {"sub": str(current["uid"])})

    def act_as(who: str) -> None:
        current["uid"] = ids[who]

    try:
        yield (TestClient(router.app, raise_server_exceptions=False),
               engine, ids, act_as, tmp_path)
    finally:
        router.app.dependency_overrides.pop(get_current_user, None)


_POLYLINE = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"


def _activity(aid: int, name: str) -> dict:
    return {"id": aid, "name": name, "type": "Ride",
            "start_date": "2024-06-01T08:00:00Z",
            "start_date_local": "2024-06-01T08:00:00Z",
            "map": {"summary_polyline": _POLYLINE}}


def _memory(name: str, public_id: str, description: str = "", photos=()) -> dict:
    return {"item_type": "memory", "memory": {
        "name": name, "date": "2024-06-01", "description": description,
        "public_id": public_id, "photos": list(photos),
        "geo_mode": "custom", "lat": 45.0, "lon": 6.0}}


def _doc(items: list, *, activities=(), people=(), journal=()) -> bytes:
    items = list(items) + [
        {"item_type": "journal", "journal": {
            "date": "2024-06-01", "description": text,
            "geo_mode": "custom", "lat": 45.0, "lon": 6.0}}
        for text in journal]
    return json.dumps({
        "version": 1, "name": "ignored",
        "filter_state": {"start_date": None, "end_date": None, "activity_types": None},
        "items": items, "activities": list(activities), "people": list(people),
    }).encode("utf-8")


def _import(client, name: str, content: bytes, on_conflict: str | None = None):
    params = {"on_conflict": on_conflict} if on_conflict else {}
    return client.post(
        "/api/projects/import", params=params,
        files={"file": (f"{name}{ProjectIO.EXTENSION}", content, "application/json")})


def _project(engine, uid: int, name: str = "Alps") -> DBProject:
    with Session(engine) as sess:
        row = sess.exec(select(DBProject).where(
            DBProject.user_info_id == uid, DBProject.name == name)).one()
        sess.expunge(row)
        return row


def _rows(engine, model, **where) -> list:
    with Session(engine) as sess:
        q = select(model)
        for col, val in where.items():
            q = q.where(getattr(model, col) == val)
        rows = sess.exec(q).all()
        for r in rows:
            sess.expunge(r)
        return rows


def _item_types(engine, project_id: int) -> list[str]:
    with Session(engine) as sess:
        return [i.item_type for i in sess.exec(
            select(DBProjectItem).where(DBProjectItem.project_id == project_id)
            .order_by(DBProjectItem.position))]


@pytest.fixture
def alps(env):
    """The owner's trip "Alps": one activity, two memories (Lake with a photo
    on disk, a comment, a like, a translation and shared content; Summit),
    one person with an encounter, the owner's journal entry, a companion with
    their own journal entry, a share link, an invite link, and settings the
    import does not read."""
    client, engine, ids, act_as, data_dir = env
    person = {"id": 1, "name": "Ann"}
    r = _import(client, "Alps", _doc(
        [{"item_type": "activity", "activity_id": 1},
         _memory("Lake", "pub-lake", "old text", photos=["00000000-0000-4000-8000-0000000000a1"]),
         _memory("Summit", "pub-summit"),
         {"item_type": "encounter", "encounter": {"person_id": 1, "date": "2024-06-01"}}],
        activities=[_activity(1, "Ride")], people=[person],
        journal=["owner old note"]))
    assert r.status_code == 201, r.text
    project = _project(engine, ids["owner"])

    token = client.post(f"/api/projects/{_trip_id('Alps')}/members/invite").json()["token"]
    act_as("companion")
    assert client.post(f"/api/invites/{token}/accept").status_code == 200
    r = client.post("/api/journal/", json={
        "trip_id": _trip_id("Alps"), "date": "2024-06-01", "geo_mode": "custom",
        "lat": 45.0, "lon": 6.0, "description": "companion private note"})
    assert r.status_code == 201, r.text
    act_as("owner")
    share = client.post(f"/api/projects/{_trip_id('Alps')}/share").json()["share_token"]

    lake = next(m for m in _rows(engine, DBMemory, project_id=project.id)
                if m.name == "Lake")
    photo_dir = Path(data_dir) / "users" / str(ids["owner"]) / "memories" / str(lake.id)
    photo_dir.mkdir(parents=True)
    for suffix in ("", "_thumb"):
        (photo_dir / f"00000000-0000-4000-8000-0000000000a1{suffix}.jpg").write_bytes(b"x" * 1000)
    with Session(engine) as sess:
        # A .traxj carries no photo files, so the import stored no name for
        # one (#469). Its file is on disk now: store the name, as an upload
        # does, so it names a real photo.
        mem = sess.get(DBMemory, lake.id)
        mem.photos_json = json.dumps(["00000000-0000-4000-8000-0000000000a1"])
        sess.add(mem)
        sess.add(UserUsage(user_info_id=ids["owner"], storage_bytes=5000))
        sess.add(DBMemoryComment(memory_id=lake.id, user_info_id=ids["companion"], text="nice"))
        sess.add(DBMemoryLike(memory_id=lake.id, user_info_id=ids["companion"]))
        sess.add(DBMemoryTranslation(memory_id=lake.id, lang_code="fr", name="Lac"))
        sess.add(DBShareMemoryContent(memory_id=lake.id, name_ciphertext="c"))
        row = sess.get(DBProject, project.id)
        row.track_color = "#123456"
        row.trip_end = "2024-06-30"
        sess.add(row)
        sess.commit()
    return env, project, lake, share, photo_dir


def _usage(engine, uid: int) -> int:
    with Session(engine) as sess:
        return sess.exec(select(UserUsage.storage_bytes).where(
            UserUsage.user_info_id == uid)).one()


# ── Replace ─────────────────────────────────────────────────────────────────

def test_replace_rewrites_the_content_and_keeps_the_trip(alps):
    (client, engine, ids, act_as, _), project, lake, share, _dir = alps

    r = _import(client, "Alps", _doc(
        [_memory("New place", "pub-new"), {"item_type": "activity", "activity_id": 1}],
        activities=[_activity(1, "Ride")]), on_conflict="replace")

    assert r.status_code == 201, r.text
    # The trip is kept, and so its id.
    assert r.json() == {"trip_id": project.public_id, "name": "Alps", "outcome": "replaced"}
    after = _project(engine, ids["owner"])
    assert after.id == project.id
    assert after.created_at == project.created_at
    assert after.lock_version > project.lock_version
    assert _item_types(engine, project.id) == ["memory", "activity", "journal"]
    assert [m.name for m in _rows(engine, DBMemory, project_id=project.id)] == ["New place"]
    assert _rows(engine, DBPerson, project_id=project.id) == []
    assert _rows(engine, DBEncounter, project_id=project.id) == []
    # What the trip is, rather than what it holds, is kept.
    assert after.share_token == share
    assert after.track_color == "#123456" and after.trip_end == "2024-06-30"
    assert [m.user_info_id for m in _rows(engine, DBProjectMember, project_id=project.id)] == [
        ids["companion"]]
    assert len(_rows(engine, DBProjectInvite, project_id=project.id)) == 1
    assert "New place" in client.get(f"/api/share/{share}").text


def test_replace_updates_a_matching_memory_in_place(alps):
    (client, engine, ids, act_as, _), project, lake, share, photo_dir = alps

    r = _import(client, "Alps", _doc(
        [_memory("Lake", "pub-lake", "new text", photos=["00000000-0000-4000-8000-0000000000a1"])]), on_conflict="replace")

    assert r.status_code == 201, r.text
    (kept,) = _rows(engine, DBMemory, project_id=project.id)
    assert (kept.id, kept.public_id, kept.description) == (lake.id, "pub-lake", "new text")
    assert (photo_dir / "00000000-0000-4000-8000-0000000000a1.jpg").exists()
    assert len(_rows(engine, DBMemoryComment, memory_id=lake.id)) == 1
    assert len(_rows(engine, DBMemoryLike, memory_id=lake.id)) == 1
    # Derived from the old text, so no longer right.
    assert _rows(engine, DBMemoryTranslation, memory_id=lake.id) == []
    assert _rows(engine, DBShareMemoryContent, memory_id=lake.id) == []


def test_replace_keeps_derived_content_when_the_text_is_unchanged(alps):
    (client, engine, ids, act_as, _), project, lake, share, photo_dir = alps

    r = _import(client, "Alps", _doc(
        [_memory("Lake", "pub-lake", "old text", photos=["00000000-0000-4000-8000-0000000000a1"])]), on_conflict="replace")

    assert r.status_code == 201, r.text
    assert len(_rows(engine, DBMemoryTranslation, memory_id=lake.id)) == 1
    assert len(_rows(engine, DBShareMemoryContent, memory_id=lake.id)) == 1


def test_replace_deletes_a_memory_the_file_no_longer_has_with_all_it_holds(alps):
    (client, engine, ids, act_as, _), project, lake, share, photo_dir = alps
    before = _usage(engine, ids["owner"])

    r = _import(client, "Alps", _doc([_memory("Summit", "pub-summit")]),
                on_conflict="replace")

    assert r.status_code == 201, r.text
    assert [m.name for m in _rows(engine, DBMemory, project_id=project.id)] == ["Summit"]
    for model in (DBMemoryComment, DBMemoryLike, DBMemoryTranslation, DBShareMemoryContent):
        assert _rows(engine, model, memory_id=lake.id) == [], model
    assert not (photo_dir / "00000000-0000-4000-8000-0000000000a1.jpg").exists()
    assert not (photo_dir / "00000000-0000-4000-8000-0000000000a1_thumb.jpg").exists()
    assert _usage(engine, ids["owner"]) == before - 2000


def _left_out(engine, project, memory, owner_id) -> None:
    with Session(engine) as s:
        s.add(DBPhotoFetch(project_id=project.id, memory_id=memory.id, account_id=owner_id,
                           url_hash="0" * 64, status="left_out", bytes=10))
        s.commit()


def test_replace_deletes_the_photo_fetch_records_of_a_dropped_memory(alps):
    """#733: a photo a plan left out of a memory is not owed once the memory
    is gone."""
    (client, engine, ids, act_as, _), project, lake, share, _dir = alps
    _left_out(engine, project, lake, ids["owner"])

    r = _import(client, "Alps", _doc([_memory("Summit", "pub-summit")]),
                on_conflict="replace")

    assert r.status_code == 201, r.text
    assert _rows(engine, DBPhotoFetch, project_id=project.id) == []


def test_replace_keeps_the_photo_fetch_records_of_a_kept_memory(alps):
    """The photo is still missing from a memory the file keeps."""
    (client, engine, ids, act_as, _), project, lake, share, _dir = alps
    _left_out(engine, project, lake, ids["owner"])

    r = _import(client, "Alps", _doc([_memory("Lake, renamed", lake.public_id)]),
                on_conflict="replace")

    assert r.status_code == 201, r.text
    assert [f.memory_id for f in _rows(engine, DBPhotoFetch, project_id=project.id)] == [lake.id]


def test_replace_deletes_a_dropped_memorys_share_copies_too(alps):
    """A viewed share link leaves {uuid}_share.jpg next to the photo, and a
    crashed derivation its temp file (issue #430). Neither is the owner's
    storage, both go with the memory, and the folder goes with them."""
    (client, engine, ids, act_as, _), project, lake, share, photo_dir = alps
    (photo_dir / "00000000-0000-4000-8000-0000000000a1_share.jpg").write_bytes(b"s" * 900)
    (photo_dir / "00000000-0000-4000-8000-0000000000a1.deadbeef.tmp_share.jpg").write_bytes(b"t" * 90)
    before = _usage(engine, ids["owner"])

    r = _import(client, "Alps", _doc([_memory("Summit", "pub-summit")]),
                on_conflict="replace")

    assert r.status_code == 201, r.text
    assert not photo_dir.exists(), sorted(p.name for p in photo_dir.iterdir())
    assert _usage(engine, ids["owner"]) == before - 2000


def test_replace_keeps_a_companions_journal_and_rewrites_the_owners(alps):
    (client, engine, ids, act_as, _), project, lake, share, _dir = alps

    r = _import(client, "Alps", _doc([], journal=["owner new note"]), on_conflict="replace")

    assert r.status_code == 201, r.text
    notes = {(j.user_info_id, j.description)
             for j in _rows(engine, DBJournalEntry, project_id=project.id)}
    assert notes == {(ids["owner"], "owner new note"),
                     (ids["companion"], "companion private note")}
    act_as("companion")
    text = client.get(f"/api/projects/{_trip_id('Alps')}").text
    assert "companion private note" in text and "owner new note" not in text
    act_as("owner")
    text = client.get(f"/api/projects/{_trip_id('Alps')}").text
    assert "owner new note" in text and "companion private note" not in text


def test_replace_refuses_a_stale_editors_save(alps):
    (client, engine, ids, act_as, _), project, lake, share, _dir = alps
    (old_id,) = _trip_activity_ids(engine, project.id)
    seen = client.get(f"/api/projects/{_trip_id('Alps')}/activities/{old_id}/track").json()["lock_version"]

    r = _import(client, "Alps", _doc(
        [{"item_type": "activity", "activity_id": 1}],
        activities=[_activity(1, "Ride")]), on_conflict="replace")
    assert r.status_code == 201, r.text

    # The file's activity is a new row of the trip (#592); the editor's
    # counter is stale whichever row it then writes.
    (new_id,) = _trip_activity_ids(engine, project.id)
    r = client.put(f"/api/projects/{_trip_id('Alps')}/activities/{new_id}/track", json={
        "points": [{"lat": 48.0, "lng": 2.0}, {"lat": 48.1, "lng": 2.1}],
        "lock_version": seen})
    assert r.status_code == 409, r.text


def test_replace_shows_at_once_in_a_cached_view(alps):
    (client, engine, ids, act_as, _), project, lake, share, _dir = alps
    assert "Summit" in client.get(f"/api/projects/{_trip_id('Alps')}/meta").text

    r = _import(client, "Alps", _doc([_memory("Fresh", "pub-fresh")]), on_conflict="replace")
    assert r.status_code == 201, r.text

    meta = client.get(f"/api/projects/{_trip_id('Alps')}/meta").text
    assert "Fresh" in meta and "Summit" not in meta


def test_replace_mints_a_public_id_another_trip_holds(alps):
    (client, engine, ids, act_as, _), project, lake, share, _dir = alps
    assert _import(client, "Other", _doc([_memory("Elsewhere", "pub-other")])).status_code == 201

    r = _import(client, "Alps", _doc([_memory("Mine now", "pub-other")]), on_conflict="replace")

    assert r.status_code == 201, r.text
    (mem,) = _rows(engine, DBMemory, project_id=project.id)
    assert mem.public_id != "pub-other"
    other = _project(engine, ids["owner"], "Other")
    assert [m.public_id for m in _rows(engine, DBMemory, project_id=other.id)] == ["pub-other"]


def test_replace_does_not_count_against_the_trip_limit(alps, monkeypatch):
    (client, engine, ids, act_as, _), project, lake, share, _dir = alps
    monkeypatch.setenv("BILLING_ENABLED", "1")
    monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
    monkeypatch.setenv("FREE_MAX_PROJECTS", "1")

    r = _import(client, "Alps", _doc([]), on_conflict="replace")

    assert r.status_code == 201, r.text


def test_replace_on_a_free_name_just_imports_it(env):
    client, engine, ids, act_as, _ = env

    r = _import(client, "Alps", _doc([_memory("Lake", "pub-lake")]), on_conflict="replace")

    assert r.status_code == 201, r.text
    assert r.json() == {"trip_id": _project(engine, ids["owner"]).public_id,
                        "name": "Alps", "outcome": "created"}


def test_a_malformed_file_never_replaces_anything(alps):
    (client, engine, ids, act_as, _), project, lake, share, _dir = alps

    r = _import(client, "Alps", b"{not json", on_conflict="replace")

    assert r.status_code == 400
    assert len(_rows(engine, DBMemory, project_id=project.id)) == 2


def test_replacing_a_trip_with_its_own_export_loses_nothing(alps):
    (client, engine, ids, act_as, data_dir), project, lake, share, photo_dir = alps
    exported = client.get(f"/api/projects/{_trip_id('Alps')}/export-traxj").content
    memories = {m.public_id: m.id for m in _rows(engine, DBMemory, project_id=project.id)}
    journals = {(j.id, j.user_info_id, j.description)
                for j in _rows(engine, DBJournalEntry, project_id=project.id)}

    r = _import(client, "Alps", exported, on_conflict="replace")

    assert r.status_code == 201, r.text
    assert {m.public_id: m.id for m in _rows(engine, DBMemory, project_id=project.id)} == memories
    assert {(j.id, j.user_info_id, j.description)
            for j in _rows(engine, DBJournalEntry, project_id=project.id)} == journals
    assert (photo_dir / "00000000-0000-4000-8000-0000000000a1.jpg").exists()
    assert len(_rows(engine, DBMemoryComment, memory_id=lake.id)) == 1
    assert len(_rows(engine, DBMemoryTranslation, memory_id=lake.id)) == 1
    assert len(_rows(engine, DBPerson, project_id=project.id)) == 1
    assert len(_rows(engine, DBEncounter, project_id=project.id)) == 1
    assert sorted(_item_types(engine, project.id)) == sorted(
        ["activity", "memory", "memory", "encounter", "journal", "journal"])


def test_replace_deletes_the_photos_a_kept_memory_no_longer_lists(alps):
    (client, engine, ids, act_as, _), project, lake, share, photo_dir = alps
    before = _usage(engine, ids["owner"])

    r = _import(client, "Alps", _doc([_memory("Lake", "pub-lake", "old text")]),
                on_conflict="replace")

    assert r.status_code == 201, r.text
    assert not (photo_dir / "00000000-0000-4000-8000-0000000000a1.jpg").exists()
    assert _usage(engine, ids["owner"]) == before - 2000


# ── Activities: an activity row belongs to the account that created it ─────

def _outsider(engine) -> int:
    with Session(engine) as sess:
        bob = UserInfo(display_name="Bob", email="bob@e.com")
        sess.add(bob)
        sess.commit()
        sess.add(DBActivity(id=9001, user_info_id=bob.id, name="Bob ride",
                            summary_polyline=_POLYLINE))
        sess.commit()
        return bob.id


def _trip_activity_ids(engine, project_id: int) -> set:
    with Session(engine) as sess:
        return {i.activity_id for i in sess.exec(select(DBProjectItem).where(
            DBProjectItem.project_id == project_id,
            DBProjectItem.item_type == "activity"))}


def test_replace_gives_a_file_activity_a_new_row_and_leaves_anothers_alone(alps):
    """Every file activity gets a new row of the trip (#592, plan Decision 8),
    whatever row its id names: here another account's, which is neither
    written nor referenced. An item naming an activity the file does not
    carry names nothing of this trip and is left out."""
    (client, engine, ids, act_as, _), project, lake, share, _dir = alps
    bob = _outsider(engine)

    r = _import(client, "Alps", _doc(
        [{"item_type": "activity", "activity_id": 9001},
         {"item_type": "activity", "activity_id": 9002}],
        activities=[_activity(9001, "Mine now")]), on_conflict="replace")

    assert r.status_code == 201, r.text
    with Session(engine) as sess:
        theirs = sess.get(DBActivity, 9001)
        assert (theirs.user_info_id, theirs.name) == (bob, "Bob ride")
    (copy_id,) = _trip_activity_ids(engine, project.id)
    with Session(engine) as sess:
        mine = sess.get(DBActivity, copy_id)
        assert copy_id != 9001 and copy_id > 0  # a Strava activity: positive (Decision 3)
        assert (mine.user_info_id, mine.name, mine.strava_id) == (ids["owner"], "Mine now", 9001)
    assert "Bob ride" not in client.get(f"/api/projects/{_trip_id('Alps')}").text


def test_replace_keeps_a_companions_strava_connection_and_a_copy_takes_the_importers(alps):
    """A companion's activity in the owner's trip is the trip owner's row
    (#592, plan Decision 4) whose Strava data comes through the companion's
    connection (Decision 5). Replacing the trip with its own export gives it a
    new row (Decision 8) that keeps that connection: the file's activity is
    the one the trip held. A copy is a new trip of the owner's, with no
    companion: its rows are the owner's and come through the owner's."""
    (client, engine, ids, act_as, _), project, lake, share, _dir = alps
    act_as("companion")
    r = client.post(f"/api/projects/{_trip_id('Alps')}/activities",
                    json={"activities": [_activity(7001, "Companion ride")]})
    assert r.json()["added"] == 1, r.text
    act_as("owner")
    before = _trip_activity_ids(engine, project.id)
    exported = client.get(f"/api/projects/{_trip_id('Alps')}/export-traxj").content

    r = _import(client, "Alps", exported, on_conflict="replace")

    assert r.status_code == 201, r.text
    after = _trip_activity_ids(engine, project.id)
    assert len(after) == 2 and not after & before
    with Session(engine) as sess:
        assert all(sess.get(DBActivity, aid) is None for aid in before)
        rows = {sess.get(DBActivity, aid).strava_id: sess.get(DBActivity, aid) for aid in after}
    assert set(rows) == {1, 7001}
    assert (rows[7001].user_info_id, rows[7001].name, rows[7001].strava_user_id) == (
        ids["owner"], "Companion ride", ids["companion"])
    assert (rows[1].user_info_id, rows[1].strava_user_id) == (ids["owner"], ids["owner"])

    r = _import(client, "Alps", exported, on_conflict="copy")
    assert r.status_code == 201, r.text
    copied = _project(engine, ids["owner"], r.json()["name"])
    ids_in_copy = _trip_activity_ids(engine, copied.id)
    assert len(ids_in_copy) == 2 and not ids_in_copy & after
    with Session(engine) as sess:
        copies = [sess.get(DBActivity, aid) for aid in ids_in_copy]
        assert {(c.strava_id, c.user_info_id, c.strava_user_id) for c in copies} == {
            (1, ids["owner"], ids["owner"]), (7001, ids["owner"], ids["owner"])}
        # The replaced trip's rows are its own still.
        assert sess.get(DBActivity, rows[7001].id).strava_user_id == ids["companion"]


def _avatar(client, person_id: int) -> None:
    import io as _io
    from PIL import Image
    buf = _io.BytesIO()
    Image.new("RGB", (8, 8), (30, 30, 200)).save(buf, "JPEG")
    r = client.post(f"/api/people/{person_id}/avatar",
                    files={"file": ("a.jpg", buf.getvalue(), "image/jpeg")})
    assert r.status_code == 201, r.text


def test_replacing_with_its_own_export_keeps_people_groups_and_avatars(alps):
    (client, engine, ids, act_as, data_dir), project, lake, share, _dir = alps
    ann = _rows(engine, DBPerson, project_id=project.id)[0].id
    added = [client.post("/api/people/", json={"trip_id": _trip_id("Alps"), "name": n}).json()["id"]
             for n in ("Ben", "Cleo")]
    group = client.post("/api/groups/", json={"trip_id": _trip_id("Alps"), "name": "Climbers"}).json()["id"]
    assert client.put(f"/api/groups/{group}/members",
                      json={"person_ids": added}).status_code == 204
    for pid in [ann, *added]:
        _avatar(client, pid)
    # A later trip's people take the next ids, so the Alps people's ids can
    # only survive by being kept, not by the database handing them out again.
    assert _import(client, "Later", _doc([], people=[{"id": 1, "name": "Zed"}])).status_code == 201

    def people():
        return {p.id: (p.name, p.avatar_photo, p.group_id)
                for p in _rows(engine, DBPerson, project_id=project.id)}
    before_people = people()
    before_groups = {g.id: g.name for g in _rows(engine, DBPersonGroup, project_id=project.id)}
    before_encounters = {e.person_id for e in _rows(engine, DBEncounter, project_id=project.id)}
    avatar_files = sorted((data_dir / "users" / str(ids["owner"]) / "people").rglob("*.jpg"))
    usage = _usage(engine, ids["owner"])
    exported = client.get(f"/api/projects/{_trip_id('Alps')}/export-traxj").content

    r = _import(client, "Alps", exported, on_conflict="replace")

    assert r.status_code == 201, r.text
    assert people() == before_people
    assert {g.id: g.name for g in _rows(engine, DBPersonGroup, project_id=project.id)} == before_groups
    assert {e.person_id for e in _rows(engine, DBEncounter, project_id=project.id)} == before_encounters
    for pid in before_people:
        assert client.get(f"/api/people/{pid}/avatar").status_code == 200, pid
    assert sorted((data_dir / "users" / str(ids["owner"]) / "people").rglob("*.jpg")) == avatar_files
    assert _usage(engine, ids["owner"]) == usage


def test_replace_deletes_a_person_the_file_no_longer_has_with_their_avatar(alps):
    (client, engine, ids, act_as, data_dir), project, lake, share, _dir = alps
    ann = _rows(engine, DBPerson, project_id=project.id)[0].id
    _avatar(client, ann)
    folder = data_dir / "users" / str(ids["owner"]) / "people" / str(ann)
    assert list(folder.glob("*.jpg"))
    usage = _usage(engine, ids["owner"])

    r = _import(client, "Alps", _doc([]), on_conflict="replace")

    assert r.status_code == 201, r.text
    assert _rows(engine, DBPerson, project_id=project.id) == []
    assert not list(folder.glob("*.jpg"))
    assert _usage(engine, ids["owner"]) < usage


@pytest.mark.parametrize("sep", [
    "/",
    # A path separator only where the OS reads it as one; on POSIX it is an
    # ordinary character, and the name could not leave the folder anyway.
    pytest.param("\\", marks=pytest.mark.skipif(
        sys.platform != "win32", reason=r"\ separates paths only on Windows")),
])
@pytest.mark.parametrize("whose", ["owner", "companion"])
def test_replace_never_deletes_outside_an_entrys_folder(alps, sep, whose):
    """Names stored before they were checked go through the same
    containment as every other photo deletion: not into another account's
    folder, nor into another folder of the owner's own."""
    (client, engine, ids, act_as, data_dir), project, lake, share, _dir = alps
    outside = data_dir / "users" / str(ids[whose]) / "memories" / "7"
    outside.mkdir(parents=True)
    victims = [outside / f"victim{s}.jpg" for s in ("", "_thumb")]
    for v in victims:
        v.write_bytes(b"keep me")
    escape = sep.join(["..", "..", "..", str(ids[whose]), "memories", "7", "victim"])
    ann = _rows(engine, DBPerson, project_id=project.id)[0].id
    with Session(engine) as sess:
        mem = sess.get(DBMemory, lake.id)
        mem.photos_json = json.dumps([escape])
        sess.add(mem)
        person = sess.get(DBPerson, ann)
        person.avatar_photo = escape
        sess.add(person)
        sess.commit()

    r = _import(client, "Alps", _doc([]), on_conflict="replace")

    assert r.status_code == 201, r.text
    assert all(v.read_bytes() == b"keep me" for v in victims)


# ── A person's avatar on replace ─────────────────────────────────────────────

def _person_folder(data_dir, ids, pid) -> Path:
    return data_dir / "users" / str(ids["owner"]) / "people" / str(pid)


def _avatar_of(engine, pid):
    with Session(engine) as sess:
        return sess.get(DBPerson, pid).avatar_photo


def test_replace_keeps_the_current_avatar_when_the_files_one_is_not_on_disk(alps):
    """A .traxj carries no image files: an export names the avatar the person
    had then, which a newer upload has since deleted."""
    (client, engine, ids, act_as, data_dir), project, lake, share, _dir = alps
    ann = _rows(engine, DBPerson, project_id=project.id)[0].id
    _avatar(client, ann)
    exported = client.get(f"/api/projects/{_trip_id('Alps')}/export-traxj").content
    _avatar(client, ann)  # a newer avatar replaces the exported one
    current = _avatar_of(engine, ann)
    files = sorted(_person_folder(data_dir, ids, ann).glob("*.jpg"))

    r = _import(client, "Alps", exported, on_conflict="replace")

    assert r.status_code == 201, r.text
    assert _avatar_of(engine, ann) == current
    assert sorted(_person_folder(data_dir, ids, ann).glob("*.jpg")) == files
    assert client.get(f"/api/people/{ann}/avatar").status_code == 200


def test_replace_switches_to_the_files_avatar_when_it_is_on_disk(alps):
    (client, engine, ids, act_as, data_dir), project, lake, share, _dir = alps
    ann = _rows(engine, DBPerson, project_id=project.id)[0].id
    _avatar(client, ann)
    old = _avatar_of(engine, ann)
    folder = _person_folder(data_dir, ids, ann)
    other = "00000000-0000-4000-8000-0000000000b2"
    for suffix in ("", "_thumb"):
        (folder / f"{other}{suffix}.jpg").write_bytes((folder / f"{old}{suffix}.jpg").read_bytes())

    r = _import(client, "Alps", _doc([], people=[{"id": ann, "name": "Ann",
                                                  "avatar_photo": other}]),
                on_conflict="replace")

    assert r.status_code == 201, r.text
    assert _avatar_of(engine, ann) == other
    assert sorted(p.name for p in folder.glob("*.jpg")) == [
        f"{other}.jpg", f"{other}_thumb.jpg"]


def test_replace_deletes_a_group_the_file_no_longer_has(alps):
    (client, engine, ids, act_as, data_dir), project, lake, share, _dir = alps
    ann = _rows(engine, DBPerson, project_id=project.id)[0].id
    group = client.post("/api/groups/", json={"trip_id": _trip_id("Alps"), "name": "Gone"}).json()["id"]
    assert client.put(f"/api/groups/{group}/members", json={"person_ids": [ann]}).status_code == 204
    exported = json.loads(client.get(f"/api/projects/{_trip_id('Alps')}/export-traxj").content)
    exported["groups"] = []
    for p in exported["people"]:
        p["group_id"] = None

    r = _import(client, "Alps", json.dumps(exported).encode(), on_conflict="replace")

    assert r.status_code == 201, r.text
    assert _rows(engine, DBPersonGroup, project_id=project.id) == []
    with Session(engine) as sess:
        assert sess.get(DBPersonGroup, group) is None
        assert sess.exec(select(DBPerson).where(DBPerson.group_id == group)).all() == []
        assert sess.exec(select(DBEncounter).where(DBEncounter.group_id == group)).all() == []


def test_a_person_replace_recreates_gets_no_avatar_name(alps):
    """A .traxj carries no image files, and a person created from the file
    has a new id, so a new, empty folder: the file's avatar name would name
    nothing there."""
    (client, engine, ids, act_as, data_dir), project, lake, share, _dir = alps
    ann = _rows(engine, DBPerson, project_id=project.id)[0].id
    _avatar(client, ann)
    exported = client.get(f"/api/projects/{_trip_id('Alps')}/export-traxj").content
    assert client.delete(f"/api/people/{ann}").status_code == 204

    r = _import(client, "Alps", exported, on_conflict="replace")

    assert r.status_code == 201, r.text
    (again,) = _rows(engine, DBPerson, project_id=project.id)
    assert again.name == "Ann" and again.avatar_photo is None
    r = client.get(f"/api/people/{again.id}/avatar")
    assert (r.status_code, r.json()["detail"]) == (404, "No avatar")


@pytest.mark.parametrize("on_conflict", [None, "copy"])
def test_an_imported_person_gets_no_avatar_name(env, on_conflict):
    client, engine, ids, act_as, _ = env
    doc = _doc([], people=[{"id": 1, "name": "Ann",
                            "avatar_photo": "00000000-0000-4000-8000-0000000000c3"}])
    assert _import(client, "Alps", doc).status_code == 201

    r = _import(client, "Alps", doc, on_conflict=on_conflict)
    if on_conflict is None:
        r = _import(client, "Other", doc)

    assert r.status_code == 201, r.text
    assert [p.avatar_photo for p in _rows(engine, DBPerson)] == [None, None]
