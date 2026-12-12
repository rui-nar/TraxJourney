"""Deleting a trip deletes its photo files (#726, plan
docs/plans/JOURNAL_OWNER_STORAGE_PLAN.md, Decision 8, unit U6).

A trip's memory and journal photos all live in the trip owner's tree
(``users/<owner>/memories/<id>/`` and ``users/<owner>/journal/<id>/``), a
companion's journal photos included. Deleting the trip removes those folders
after the commit and gives the bytes back to the owner; nothing outside them
is ever touched.
"""
from __future__ import annotations

import io
import threading
import uuid

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import event
from sqlmodel import Session, SQLModel, select

import api.journal as journal_mod
import api.memories as memories_mod
import api.projects as projects_mod
import models.db as db_module
from api.deps import get_current_user
from api.photo_locks import photo_lock
from api.router import app
from models.billing import UserUsage
from models.project_db import DBJournalEntry, DBMemory, DBProject, DBProjectMember
from models.user import UserInfo
from src.billing.usage import record_written

OWNER, COMPANION = 1, 2
TRIP, OTHER_TRIP = 1, 2


def _jpeg(color=(10, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), color).save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def env(monkeypatch, tmp_path):
    """User 1 owns "Trip" and "Other"; user 2 is an editor of "Trip"."""
    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(journal_mod, "_DATA_DIR", str(data))
    monkeypatch.setattr(memories_mod, "_DATA_DIR", str(data))
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_PROJECTS", "FREE_MAX_STORAGE_MB", "TRIAL_PLAN", "TRIAL_DAYS"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        for uid, name in ((OWNER, "owner"), (COMPANION, "mate")):
            sess.add(UserInfo(id=uid, email=f"{name}@example.com", display_name=name))
        sess.add(DBProject(id=TRIP, user_info_id=OWNER, name="Trip"))
        sess.add(DBProject(id=OTHER_TRIP, user_info_id=OWNER, name="Other"))
        sess.commit()
        sess.add(DBProjectMember(project_id=TRIP, user_info_id=COMPANION, role="editor",
                                 invited_by=OWNER, created_at=0.0))
        sess.commit()

    current = {"uid": OWNER}
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(current["uid"])}

    def act_as(uid: int) -> None:
        current["uid"] = uid

    try:
        yield TestClient(app), engine, act_as, data
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _trip_id(project_id: int) -> str:
    with Session(db_module.engine) as sess:
        return sess.get(DBProject, project_id).public_id


def _usage(engine, user_id) -> int:
    with Session(engine) as sess:
        row = sess.exec(select(UserUsage).where(UserUsage.user_info_id == user_id)).first()
        return row.storage_bytes if row else 0


def _memory(client, project_id) -> int:
    r = client.post("/api/memories/", json={
        "trip_id": _trip_id(project_id), "date": "2026-06-01", "geo_mode": "custom",
        "lat": 1.0, "lon": 2.0, "name": "Moment"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _journal(client, project_id) -> int:
    r = client.post("/api/journal/", json={
        "trip_id": _trip_id(project_id), "date": "2026-06-01", "geo_mode": "custom",
        "lat": 1.0, "lon": 2.0, "description": "entry"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _upload(client, kind, content_id):
    r = client.post(f"/api/{kind}/{content_id}/photos",
                    files={"file": ("p.jpg", _jpeg(), "image/jpeg")})
    assert r.status_code == 201, r.text
    return r.json()["uuid"]


def _folder(data, user_id, folder_name, content_id):
    return data / "users" / str(user_id) / folder_name / str(content_id)


def _place_counted(folder, name, owner=OWNER):
    """Write a photo and its thumbnail straight into *folder*, counted for
    *owner*, as a writer does before placing the name in a row."""
    folder.mkdir(parents=True, exist_ok=True)
    paths = [folder / f"{name}.jpg", folder / f"{name}_thumb.jpg"]
    for p in paths:
        p.write_bytes(_jpeg())
    record_written(owner, *paths)
    return paths


def _delete(client, project_id):
    return client.delete(f"/api/projects/{_trip_id(project_id)}")


def _other_trip_photos(client, data):
    """A memory photo and a journal photo of "Other", the owner's other trip."""
    memory_id = _memory(client, OTHER_TRIP)
    _upload(client, "memories", memory_id)
    journal_id = _journal(client, OTHER_TRIP)
    _upload(client, "journal", journal_id)
    return [_folder(data, OWNER, "memories", memory_id),
            _folder(data, OWNER, "journal", journal_id)]


# ── The trip's folders go, the counter drops, nothing else moves ─────────────

def test_deleting_a_trip_removes_its_photo_folders_and_gives_the_bytes_back(env):
    client, engine, act_as, data = env
    other_folders = _other_trip_photos(client, data)
    other_files = sorted(p for f in other_folders for p in f.iterdir())
    before = _usage(engine, OWNER)

    memory_id = _memory(client, TRIP)
    _upload(client, "memories", memory_id)
    own_entry = _journal(client, TRIP)
    _upload(client, "journal", own_entry)
    act_as(COMPANION)
    companion_entry = _journal(client, TRIP)
    act_as(OWNER)
    # The companion's photo, placed directly in the owner's journal folder.
    _place_counted(_folder(data, OWNER, "journal", companion_entry), str(uuid.uuid4()))
    # And a photo on disk that no list names yet: a placement in flight.
    memory_folder = _folder(data, OWNER, "memories", memory_id)
    _place_counted(memory_folder, str(uuid.uuid4()))
    assert _usage(engine, OWNER) > before

    r = _delete(client, TRIP)

    assert r.status_code == 204, r.text
    assert not memory_folder.exists()
    assert not _folder(data, OWNER, "journal", own_entry).exists()
    assert not _folder(data, OWNER, "journal", companion_entry).exists()
    assert _usage(engine, OWNER) == before
    assert _usage(engine, COMPANION) == 0
    # The other trip's photos and rows are untouched.
    assert sorted(p for f in other_folders for p in f.iterdir()) == other_files
    with Session(engine) as sess:
        assert sess.get(DBProject, OTHER_TRIP) is not None
        assert len(sess.exec(select(DBMemory).where(DBMemory.project_id == OTHER_TRIP)).all()) == 1
        assert len(sess.exec(select(DBJournalEntry)
                             .where(DBJournalEntry.project_id == OTHER_TRIP)).all()) == 1


def test_a_share_copy_and_a_temp_file_go_with_the_folder_uncounted(env):
    client, engine, _act_as, data = env
    memory_id = _memory(client, TRIP)
    name = _upload(client, "memories", memory_id)
    folder = _folder(data, OWNER, "memories", memory_id)
    counted = _usage(engine, OWNER)
    # Neither is counted when written (api/memories.stripped_photo_response).
    (folder / f"{name}_share.jpg").write_bytes(_jpeg())
    (folder / f"{name}.abc.tmp").write_bytes(b"partial")

    r = _delete(client, TRIP)

    assert r.status_code == 204, r.text
    assert not folder.exists()
    assert counted > 0 and _usage(engine, OWNER) == 0


def test_the_ids_are_read_under_the_write_lock(env):
    """The trip's lock is advanced before the memory and journal ids are read:
    a row committed after that read would go with the trip and leave its
    folder behind."""
    client, engine, _act_as, _data = env
    _memory(client, TRIP)
    statements = []

    def record(_conn, _cursor, statement, *_args):
        statements.append(" ".join(statement.split()).lower())

    event.listen(engine, "before_cursor_execute", record)
    try:
        r = _delete(client, TRIP)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert r.status_code == 204, r.text
    bump = next(i for i, s in enumerate(statements)
                if s.startswith("update project set lock_version"))
    reads = [i for i, s in enumerate(statements)
             if s.startswith("select") and (" from memory" in s or " from journalentry" in s)]
    assert reads and bump < min(reads)


# ── A failure leaves the trip deleted ─────────────────────────────────────────

def test_a_failing_unlink_still_deletes_the_trip(env, monkeypatch):
    client, engine, _act_as, data = env
    memory_id = _memory(client, TRIP)
    _upload(client, "memories", memory_id)
    entry_id = _journal(client, TRIP)
    _upload(client, "journal", entry_id)

    def broken(*_args, **_kwargs):
        raise PermissionError("read-only disk")

    monkeypatch.setattr(projects_mod, "unlink_and_record", broken)
    trip_id = _trip_id(TRIP)

    r = client.delete(f"/api/projects/{trip_id}")

    assert r.status_code == 204, r.text
    assert r.content == b""
    with Session(engine) as sess:
        assert sess.get(DBProject, TRIP) is None
        assert sess.exec(select(DBMemory).where(DBMemory.project_id == TRIP)).all() == []
        assert sess.exec(select(DBJournalEntry).where(DBJournalEntry.project_id == TRIP)).all() == []
    assert client.delete(f"/api/projects/{trip_id}").status_code == 404


# ── A writer holding an entry's photo lock ────────────────────────────────────

def test_the_deletion_commits_while_a_photo_lock_is_held_and_removes_the_folder_after(env):
    """The route never waits for a photo lock while its transaction is open
    (ledger R2-1): the rows are gone while a writer holds the lock, and the
    folder goes once the writer lets go."""
    client, engine, _act_as, data = env
    entry_id = _journal(client, TRIP)
    _upload(client, "journal", entry_id)
    folder = _folder(data, OWNER, "journal", entry_id)
    trip_id = _trip_id(TRIP)
    result = {}

    lock = photo_lock("journal", entry_id)
    lock.acquire()
    try:
        worker = threading.Thread(
            target=lambda: result.setdefault("r", client.delete(f"/api/projects/{trip_id}")))
        worker.start()
        deadline = threading.Event()
        for _ in range(200):
            with Session(engine) as sess:
                if sess.get(DBProject, TRIP) is None:
                    break
            deadline.wait(0.05)
        with Session(engine) as sess:
            assert sess.get(DBProject, TRIP) is None
            assert sess.get(DBJournalEntry, entry_id) is None
        assert folder.exists()
    finally:
        lock.release()
    worker.join(timeout=30)

    assert not worker.is_alive()
    assert result["r"].status_code == 204
    assert not folder.exists()
    assert _usage(engine, OWNER) == 0


# ── Containment: nothing outside the trip's own folders ───────────────────────

def test_a_crafted_id_reaches_nothing(env):
    _client, engine, _act_as, data = env
    owner_tree = data / "users" / str(OWNER)
    kept = [
        *_place_counted(owner_tree / "journal" / "7", str(uuid.uuid4())),
        *_place_counted(owner_tree / "memories" / "7", str(uuid.uuid4())),
        *_place_counted(data / "users" / str(COMPANION) / "journal" / "5",
                        str(uuid.uuid4()), owner=COMPANION),
    ]
    outside = data.parent / "outside"
    outside.mkdir()
    (outside / "keep.jpg").write_bytes(b"x")
    usage = _usage(engine, OWNER)

    crafted = ["..", "../..", "../../2/journal/5", "7/..", "../../../outside",
               "7", 0, -1, True, None, 7.0]
    projects_mod._remove_trip_photo_files(TRIP, OWNER, crafted, crafted)

    assert all(p.is_file() for p in kept)
    assert (outside / "keep.jpg").is_file()
    assert _usage(engine, OWNER) == usage


def test_a_folder_that_links_elsewhere_is_left_alone(env):
    _client, engine, _act_as, data = env
    target = data / "users" / str(COMPANION) / "journal" / "5"
    kept = _place_counted(target, str(uuid.uuid4()), owner=COMPANION)
    link = data / "users" / str(OWNER) / "journal" / "9"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")

    projects_mod._remove_trip_photo_files(TRIP, OWNER, [], [9])

    assert all(p.is_file() for p in kept)
    assert link.is_symlink()
    assert _usage(engine, COMPANION) > 0
