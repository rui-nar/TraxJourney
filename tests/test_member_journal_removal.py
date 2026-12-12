"""A companion's journal is deleted when they leave, are removed, delete their
account, or the owner asks (#726, plan docs/plans/JOURNAL_OWNER_STORAGE_PLAN.md,
unit U2).

Rows go in the departure's transaction; the photo files, which are in the
trip owner's folder (U1), go after its commit and their bytes go back to the
owner. Races with the photo writers are driven with hooks and events, never
with timing.
"""
from __future__ import annotations

import io
import threading

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session, SQLModel, select

import api.journal as journal_mod
import api.members as members_mod
import models.db as db_module
import src.admin.storage as storage_mod
import src.project.member_journal as member_journal_mod
from api.deps import get_current_user
from api.photo_locks import photo_lock
from api.router import app
from models.billing import UserUsage
from models.project_db import DBJournalEntry, DBProject, DBProjectItem, DBProjectMember
from models.user import UserInfo
from src.auth.account_deletion import delete_user_and_data, purge_user_files

OWNER, COMPANION, OTHER, COOWNER, STRANGER = 1, 2, 3, 4, 5


def _jpeg(color=(10, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), color).save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def env(monkeypatch, tmp_path):
    """User 1 owns "Trip"; 2 and 3 are editors, 4 a co-owner, 5 is no member.
    Files under tmp_path."""
    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(journal_mod, "_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(storage_mod, "_DATA_DIR", str(tmp_path))
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_PROJECTS", "FREE_MAX_STORAGE_MB", "TRIAL_PLAN", "TRIAL_DAYS"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        for uid, name in ((OWNER, "owner"), (COMPANION, "mate"), (OTHER, "other"),
                          (COOWNER, "co"), (STRANGER, "stranger")):
            sess.add(UserInfo(id=uid, email=f"{name}@example.com", display_name=name))
        sess.add(DBProject(id=1, user_info_id=OWNER, name="Trip"))
        sess.commit()
        for uid, role in ((COMPANION, "editor"), (OTHER, "editor"), (COOWNER, "co-owner")):
            sess.add(DBProjectMember(project_id=1, user_info_id=uid, role=role,
                                     invited_by=OWNER, created_at=0.0))
        sess.commit()
        trip_id = sess.get(DBProject, 1).public_id

    current = {"uid": OWNER}
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(current["uid"])}

    def act_as(uid: int) -> None:
        current["uid"] = uid

    try:
        yield TestClient(app), engine, act_as, tmp_path, trip_id
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _entry(client, trip_id) -> int:
    r = client.post("/api/journal/", json={
        "trip_id": trip_id, "date": "2026-06-01", "geo_mode": "custom",
        "lat": 1.0, "lon": 2.0, "description": "mine"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _entry_with_photo(client, trip_id) -> int:
    entry_id = _entry(client, trip_id)
    r = client.post(f"/api/journal/{entry_id}/photos",
                    files={"file": ("p.jpg", _jpeg(), "image/jpeg")})
    assert r.status_code == 201, r.text
    return entry_id


def _folder(data, entry_id):
    return data / "users" / str(OWNER) / "journal" / str(entry_id)


def _usage(engine, user_id) -> int:
    with Session(engine) as sess:
        row = sess.exec(select(UserUsage).where(UserUsage.user_info_id == user_id)).first()
        return row.storage_bytes if row else 0


def _lock_version(engine) -> int:
    with Session(engine) as sess:
        return sess.get(DBProject, 1).lock_version


def _is_member(engine, uid) -> bool:
    with Session(engine) as sess:
        return sess.exec(select(DBProjectMember).where(
            DBProjectMember.project_id == 1,
            DBProjectMember.user_info_id == uid)).first() is not None


def _journal_of(engine, uid) -> list:
    with Session(engine) as sess:
        return sess.exec(select(DBJournalEntry.id).where(
            DBJournalEntry.project_id == 1, DBJournalEntry.user_info_id == uid)).all()


def _items_naming(engine, entry_ids) -> list:
    with Session(engine) as sess:
        return sess.exec(select(DBProjectItem).where(
            DBProjectItem.journal_id.in_(entry_ids))).all()


def _setup_journals(env) -> dict:
    """The owner's and OTHER's entries with a photo, then two of COMPANION's.
    Returns their ids and the owner's counter before COMPANION's uploads."""
    client, engine, act_as, data, trip_id = env
    act_as(OWNER)
    owner_entry = _entry_with_photo(client, trip_id)
    act_as(OTHER)
    other_entry = _entry_with_photo(client, trip_id)
    before = _usage(engine, OWNER)
    act_as(COMPANION)
    mine = [_entry_with_photo(client, trip_id), _entry_with_photo(client, trip_id)]
    assert _usage(engine, OWNER) > before
    assert all(any(_folder(data, e).iterdir()) for e in mine)
    return {"owner": owner_entry, "other": other_entry, "mine": mine, "usage_before": before}


def _assert_only_companion_journal_gone(env, ids, lock_before) -> None:
    client, engine, act_as, data, trip_id = env
    assert _journal_of(engine, COMPANION) == []
    assert _items_naming(engine, ids["mine"]) == []
    assert not any(_folder(data, e).exists() for e in ids["mine"])
    assert _usage(engine, OWNER) == ids["usage_before"]
    assert _lock_version(engine) > lock_before
    # The owner's and another companion's entries, items and files stay.
    for uid, entry_id in ((OWNER, ids["owner"]), (OTHER, ids["other"])):
        assert _journal_of(engine, uid) == [entry_id]
        assert len(_items_naming(engine, [entry_id])) == 1
        assert len(list(_folder(data, entry_id).iterdir())) == 2


# ── Leaving and being removed ─────────────────────────────────────────────────

@pytest.mark.parametrize("remover", [COMPANION, OWNER, COOWNER],
                         ids=["leaves", "owner-removes", "co-owner-removes-editor"])
def test_leaving_or_being_removed_deletes_the_journal_and_its_photos(env, remover):
    client, engine, act_as, data, trip_id = env
    ids = _setup_journals(env)
    lock_before = _lock_version(engine)

    act_as(remover)
    r = client.delete(f"/api/projects/{trip_id}/members/{COMPANION}")

    assert r.status_code == 204, r.text
    assert not _is_member(engine, COMPANION)
    _assert_only_companion_journal_gone(env, ids, lock_before)


def test_a_removal_whose_unlink_raises_still_removes_membership_and_rows(env, monkeypatch):
    client, engine, act_as, data, trip_id = env
    ids = _setup_journals(env)

    def boom(*args, **kwargs):
        raise OSError("disk gone")
    monkeypatch.setattr(member_journal_mod, "unlink_and_record", boom)

    act_as(OWNER)
    r = client.delete(f"/api/projects/{trip_id}/members/{COMPANION}")

    assert r.status_code == 204, r.text
    assert not _is_member(engine, COMPANION)
    assert _journal_of(engine, COMPANION) == []
    assert _items_naming(engine, ids["mine"]) == []


# ── The owner's route ─────────────────────────────────────────────────────────

def test_the_owner_deletes_a_member_s_journal_and_the_membership_stays(env):
    client, engine, act_as, data, trip_id = env
    ids = _setup_journals(env)
    lock_before = _lock_version(engine)

    act_as(OWNER)
    r = client.delete(f"/api/projects/{trip_id}/members/{COMPANION}/journal")

    assert r.status_code == 200, r.text
    assert r.json() == {"deleted": 2}
    assert _is_member(engine, COMPANION)
    _assert_only_companion_journal_gone(env, ids, lock_before)


@pytest.mark.parametrize("caller", [COOWNER, OTHER, COMPANION],
                         ids=["co-owner", "editor", "the-companion-themself"])
def test_only_the_strict_owner_may_delete_a_member_s_journal(env, caller):
    client, engine, act_as, data, trip_id = env
    act_as(COMPANION)
    entry_id = _entry_with_photo(client, trip_id)

    act_as(caller)
    r = client.delete(f"/api/projects/{trip_id}/members/{COMPANION}/journal")

    assert r.status_code == 403, r.text
    assert _journal_of(engine, COMPANION) == [entry_id]
    assert _folder(data, entry_id).exists()


def test_the_owner_route_refuses_a_non_member_and_the_owner_s_own_id(env):
    client, engine, act_as, data, trip_id = env
    act_as(OWNER)
    own = _entry_with_photo(client, trip_id)

    assert client.delete(
        f"/api/projects/{trip_id}/members/{STRANGER}/journal").status_code == 404
    assert client.delete(
        f"/api/projects/{trip_id}/members/{OWNER}/journal").status_code == 400
    assert _journal_of(engine, OWNER) == [own]
    assert _folder(data, own).exists()


# ── Account deletion ──────────────────────────────────────────────────────────

def test_deleting_a_companion_s_account_removes_their_photos_from_the_owner_s_folder(env):
    client, engine, act_as, data, trip_id = env
    ids = _setup_journals(env)
    lock_before = _lock_version(engine)

    with Session(engine) as sess:
        delete_user_and_data(sess, COMPANION)
    purge_user_files(COMPANION)

    _assert_only_companion_journal_gone(env, ids, lock_before)


# ── Races with a writer ──────────────────────────────────────────────────────

def test_a_create_whose_author_is_removed_meanwhile_writes_nothing(env, monkeypatch):
    """The removal commits between create_journal's access check and its
    insert (R1-2): the create must not leave an entry of a non-member."""
    client, engine, act_as, data, trip_id = env
    real_resolve = journal_mod.resolve_trip

    def resolve_then_removed(sess, *args, **kwargs):
        row = real_resolve(sess, *args, **kwargs)
        with Session(engine) as other:
            member = other.exec(select(DBProjectMember).where(
                DBProjectMember.project_id == 1,
                DBProjectMember.user_info_id == COMPANION)).one()
            other.delete(member)
            other.commit()
        return row
    monkeypatch.setattr(journal_mod, "resolve_trip", resolve_then_removed)

    act_as(COMPANION)
    r = client.post("/api/journal/", json={
        "trip_id": trip_id, "date": "2026-06-01", "geo_mode": "custom",
        "lat": 1.0, "lon": 2.0, "description": "late"})

    assert r.status_code == 404, r.text
    with Session(engine) as sess:
        assert sess.exec(select(DBJournalEntry)).all() == []
        assert sess.exec(select(DBProjectItem)).all() == []


def test_a_removal_committed_just_before_the_create_s_bump_is_seen(env, monkeypatch):
    """Guard U2R1-1: the membership is deleted right before create_journal's
    bump, the write that takes the lock. Only a re-check placed after the
    bump sees it."""
    client, engine, act_as, data, trip_id = env
    real_bump = journal_mod.bump_lock_version

    def removed_then_bump(sess, project_id):
        with Session(engine) as other:
            member = other.exec(select(DBProjectMember).where(
                DBProjectMember.project_id == 1,
                DBProjectMember.user_info_id == COMPANION)).one()
            other.delete(member)
            other.commit()
        real_bump(sess, project_id)
    monkeypatch.setattr(journal_mod, "bump_lock_version", removed_then_bump)

    act_as(COMPANION)
    r = client.post("/api/journal/", json={
        "trip_id": trip_id, "date": "2026-06-01", "geo_mode": "custom",
        "lat": 1.0, "lon": 2.0, "description": "late"})

    assert r.status_code == 404, r.text
    with Session(engine) as sess:
        assert sess.exec(select(DBJournalEntry).where(
            DBJournalEntry.user_info_id == COMPANION)).all() == []
        assert sess.exec(select(DBProjectItem)).all() == []


def test_a_write_committed_just_before_the_helper_s_bump_goes_too(env, monkeypatch):
    """Guard U2R1-1: right before the helper's bump, a writer commits a new
    photo on one of the author's entries and a new entry with a photo. Only
    a read placed after the bump finds the new entry."""
    client, engine, act_as, data, trip_id = env
    act_as(COMPANION)
    entry_id = _entry_with_photo(client, trip_id)
    late = "0f0f0f0f-0f0f-4f0f-8f0f-0f0f0f0f0f0f"
    newer = "1e1e1e1e-1e1e-4e1e-8e1e-1e1e1e1e1e1e"
    created = {}
    real_bump = member_journal_mod.bump_lock_version

    def writes_then_bump(sess, project_id):
        journal_mod._save_photo_files(str(OWNER), entry_id, late, _jpeg((200, 10, 10)))
        assert journal_mod._write_journal_photo(entry_id, late, owner_dir=str(OWNER))
        with Session(engine) as other:
            row = DBJournalEntry(project_id=1, user_info_id=COMPANION, date="2026-06-02",
                                 geo_mode="custom", photos_json="[]")
            other.add(row)
            other.commit()
            other.refresh(row)
            other.add(DBProjectItem(project_id=1, position=99, item_type="journal",
                                    journal_id=row.id))
            other.commit()
            created["id"] = row.id
        journal_mod._save_photo_files(str(OWNER), created["id"], newer, _jpeg((10, 200, 10)))
        assert journal_mod._write_journal_photo(created["id"], newer, owner_dir=str(OWNER))
        real_bump(sess, project_id)
    monkeypatch.setattr(member_journal_mod, "bump_lock_version", writes_then_bump)

    act_as(OWNER)
    r = client.delete(f"/api/projects/{trip_id}/members/{COMPANION}")

    assert r.status_code == 204, r.text
    assert _journal_of(engine, COMPANION) == []
    assert _items_naming(engine, [entry_id, created["id"]]) == []
    assert not (_folder(data, entry_id) / f"{late}.jpg").exists()
    assert not (_folder(data, created["id"]) / f"{newer}.jpg").exists()
    assert not _folder(data, entry_id).exists()
    assert not _folder(data, created["id"]).exists()
    assert _usage(engine, OWNER) == 0


def test_a_photo_committed_after_the_access_check_and_a_stray_file_go_too(env, monkeypatch):
    """A photo writer commits a new name after remove_member's access check
    and before the helper's bump (R1-3), and a file no list names sits in the
    folder: the folder is removed as found on disk."""
    client, engine, act_as, data, trip_id = env
    act_as(COMPANION)
    entry_id = _entry_with_photo(client, trip_id)
    folder = _folder(data, entry_id)
    (folder / "stray.bin").write_bytes(b"x" * 10)
    late = "0f0f0f0f-0f0f-4f0f-8f0f-0f0f0f0f0f0f"
    real_resolve = members_mod.resolve_trip

    def resolve_then_photo_lands(sess, *args, **kwargs):
        row = real_resolve(sess, *args, **kwargs)
        journal_mod._save_photo_files(str(OWNER), entry_id, late, _jpeg((200, 10, 10)))
        assert journal_mod._write_journal_photo(entry_id, late, owner_dir=str(OWNER))
        return row
    monkeypatch.setattr(members_mod, "resolve_trip", resolve_then_photo_lands)

    act_as(OWNER)
    r = client.delete(f"/api/projects/{trip_id}/members/{COMPANION}")

    assert r.status_code == 204, r.text
    assert _journal_of(engine, COMPANION) == []
    assert not folder.exists()


def test_the_removal_commits_without_waiting_for_a_held_photo_lock(env, monkeypatch):
    """The helper never takes photo_lock inside its transaction (R2-1): with
    the lock held elsewhere the rows are committed, and the folder goes once
    the lock is released."""
    client, engine, act_as, data, trip_id = env
    act_as(COMPANION)
    entry_id = _entry_with_photo(client, trip_id)
    folder = _folder(data, entry_id)

    asked = threading.Event()

    def watched_lock(kind, entity_id):
        asked.set()
        return photo_lock(kind, entity_id)
    monkeypatch.setattr(member_journal_mod, "photo_lock", watched_lock)

    act_as(OWNER)
    result = {}

    def remove():
        result["status"] = client.delete(
            f"/api/projects/{trip_id}/members/{COMPANION}").status_code

    held = photo_lock("journal", entry_id)
    held.acquire()
    try:
        worker = threading.Thread(target=remove)
        worker.start()
        assert asked.wait(timeout=30), "the helper never asked for the photo lock"
        # Asked for the lock: by then the rows must be committed.
        assert not _is_member(engine, COMPANION)
        assert _journal_of(engine, COMPANION) == []
        assert folder.exists()
    finally:
        held.release()
    worker.join(timeout=30)

    assert not worker.is_alive()
    assert result["status"] == 204
    assert not folder.exists()
    assert _usage(engine, OWNER) == 0
