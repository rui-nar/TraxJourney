"""Journal photos are stored in, and counted against, the trip owner's folder
(#726, plan docs/plans/JOURNAL_OWNER_STORAGE_PLAN.md, unit U1).

A journal stays private to its author, but the trip and its storage are the
owner's: a companion's journal photo lands in ``users/<owner>/journal/<id>/``,
the owner's storage counter grows, and the storage check names the owner, the
same rule as memory photos.
"""
from __future__ import annotations

import io
import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session, SQLModel, select

import api.journal as journal_mod
import models.db as db_module
from api.deps import get_current_user
from api.router import app
from models.billing import UserUsage
from models.project_db import DBJournalEntry, DBProject, DBProjectItem, DBProjectMember
from models.user import UserInfo

_MB = 1024 * 1024
OWNER, COMPANION, OTHER = 1, 2, 3


def _jpeg(size=(40, 40), color=(10, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


def _noisy_jpeg(side: int) -> bytes:
    """A JPEG that does not compress away, so a bigger side means more bytes."""
    buf = io.BytesIO()
    Image.frombytes("RGB", (side, side), bytes((i * 7919) % 251 for i in range(side * side * 3))
                    ).save(buf, "JPEG", quality=95)
    return buf.getvalue()


@pytest.fixture
def env(monkeypatch, tmp_path):
    """User 1 owns "Trip"; users 2 and 3 are editors of it. Files under tmp_path."""
    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(journal_mod, "_DATA_DIR", str(tmp_path))
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_PROJECTS", "FREE_MAX_STORAGE_MB", "TRIAL_PLAN", "TRIAL_DAYS"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        for uid, name in ((OWNER, "owner"), (COMPANION, "mate"), (OTHER, "other")):
            sess.add(UserInfo(id=uid, email=f"{name}@example.com", display_name=name))
        sess.add(DBProject(id=1, user_info_id=OWNER, name="Trip"))
        sess.commit()
        for uid in (COMPANION, OTHER):
            sess.add(DBProjectMember(project_id=1, user_info_id=uid, role="editor",
                                     invited_by=OWNER, created_at=0.0))
        sess.commit()

    current = {"uid": OWNER}
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(current["uid"])}

    def act_as(uid: int) -> None:
        current["uid"] = uid

    try:
        yield TestClient(app), engine, act_as, tmp_path
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _enforcing(monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "1")
    monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
    monkeypatch.setenv("FREE_MAX_STORAGE_MB", "1")


def _seed_usage(engine, user_id, used_bytes):
    with Session(engine) as sess:
        row = sess.exec(select(UserUsage).where(UserUsage.user_info_id == user_id)).first()
        if row is None:
            row = UserUsage(user_info_id=user_id)
        row.storage_bytes = used_bytes
        sess.add(row)
        sess.commit()


def _usage(engine, user_id) -> int:
    with Session(engine) as sess:
        row = sess.exec(select(UserUsage).where(UserUsage.user_info_id == user_id)).first()
        return row.storage_bytes if row else 0


def _entry(client) -> int:
    """A journal entry of the current user in "Trip"."""
    with Session(db_module.engine) as sess:
        trip_id = sess.get(DBProject, 1).public_id
    r = client.post("/api/journal/", json={
        "trip_id": trip_id, "date": "2026-06-01", "geo_mode": "custom",
        "lat": 1.0, "lon": 2.0, "description": "mine"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _upload(client, entry_id, raw=None):
    return client.post(f"/api/journal/{entry_id}/photos",
                       files={"file": ("p.jpg", raw or _jpeg(), "image/jpeg")})


def _folder(data, user_id, entry_id):
    return data / "users" / str(user_id) / "journal" / str(entry_id)


def _files(folder, uuid):
    return [folder / f"{uuid}.jpg", folder / f"{uuid}_thumb.jpg"]


def _size(paths) -> int:
    return sum(p.stat().st_size for p in paths)


# ── Upload: folder and counter ────────────────────────────────────────────────

def test_a_companion_s_photo_is_stored_and_counted_in_the_owner_s_folder(env):
    client, engine, act_as, data = env
    act_as(COMPANION)
    entry_id = _entry(client)

    r = _upload(client, entry_id)

    assert r.status_code == 201, r.text
    files = _files(_folder(data, OWNER, entry_id), r.json()["uuid"])
    assert all(f.is_file() for f in files)
    assert not (data / "users" / str(COMPANION)).exists()
    assert _usage(engine, OWNER) == _size(files)
    assert _usage(engine, COMPANION) == 0


def test_only_the_author_can_fetch_the_photo_and_its_thumbnail(env):
    client, _, act_as, _ = env
    act_as(COMPANION)
    entry_id = _entry(client)
    uuid = _upload(client, entry_id).json()["uuid"]
    full, thumb = (f"/api/journal/{entry_id}/photos/{uuid}",
                   f"/api/journal/{entry_id}/photos/{uuid}/thumb")

    r = client.get(full)
    assert r.status_code == 200 and r.content
    r = client.get(thumb)
    assert r.status_code == 200 and r.content
    # A journal stays private to its author, wherever its files are.
    for uid in (OWNER, OTHER):
        act_as(uid)
        assert client.get(full).status_code == 403
        assert client.get(thumb).status_code == 403


# ── The storage check names the owner ────────────────────────────────────────

def test_a_full_owner_refuses_a_companion_s_photo_with_the_owner_s_id(env, monkeypatch):
    client, engine, act_as, data = env
    act_as(COMPANION)
    entry_id = _entry(client)
    _enforcing(monkeypatch)
    # Not over the plan, so the over-plan check lets it through; no room left.
    _seed_usage(engine, OWNER, _MB - 10)

    r = _upload(client, entry_id)

    assert r.status_code == 402, r.text
    body = r.json()
    assert (body["resource"], body["account_id"]) == ("storage", OWNER)
    assert list(data.glob("users/*/journal/**/*.jpg")) == []


def test_a_full_companion_still_adds_to_a_trip_whose_owner_has_room(env, monkeypatch):
    client, engine, act_as, data = env
    act_as(COMPANION)
    entry_id = _entry(client)
    _enforcing(monkeypatch)
    _seed_usage(engine, COMPANION, _MB - 10)

    r = _upload(client, entry_id)

    assert r.status_code == 201, r.text
    assert _usage(engine, COMPANION) == _MB - 10
    assert _usage(engine, OWNER) > 0


# ── From a URL ────────────────────────────────────────────────────────────────

def test_a_photo_from_a_url_goes_to_the_owner_s_folder_and_counter(env, monkeypatch):
    client, engine, act_as, data = env
    monkeypatch.setattr(journal_mod, "fetch_bytes", lambda url, **kwargs: _jpeg())
    act_as(COMPANION)
    entry_id = _entry(client)

    r = client.post(f"/api/journal/{entry_id}/photos/from-url",
                    json={"url": "https://example.com/p.jpg"})

    assert r.status_code == 202, r.text
    with Session(engine) as sess:
        (uuid,) = json.loads(sess.get(DBJournalEntry, entry_id).photos_json)
    files = _files(_folder(data, OWNER, entry_id), uuid)
    assert all(f.is_file() for f in files)
    assert not (data / "users" / str(COMPANION)).exists()
    assert _usage(engine, OWNER) == _size(files)
    assert _usage(engine, COMPANION) == 0


def test_a_photo_from_a_url_is_declined_when_the_owner_is_full(env, monkeypatch):
    client, engine, act_as, data = env
    monkeypatch.setattr(journal_mod, "fetch_bytes", lambda url, **kwargs: _jpeg())
    act_as(COMPANION)
    entry_id = _entry(client)
    _enforcing(monkeypatch)
    _seed_usage(engine, OWNER, _MB - 10)

    r = client.post(f"/api/journal/{entry_id}/photos/from-url",
                    json={"url": "https://example.com/p.jpg"})

    assert r.status_code == 202, r.text
    with Session(engine) as sess:
        assert sess.get(DBJournalEntry, entry_id).photos_json == "[]"
    assert list(data.glob("users/*/journal/**/*.jpg")) == []


# ── Replace ───────────────────────────────────────────────────────────────────

def test_a_replace_s_growth_is_counted_for_the_owner(env):
    client, engine, act_as, data = env
    act_as(COMPANION)
    entry_id = _entry(client)
    old = _upload(client, entry_id, _noisy_jpeg(40)).json()["uuid"]

    r = client.put(f"/api/journal/{entry_id}/photos/{old}/replace",
                   files={"file": ("p.jpg", _noisy_jpeg(120), "image/jpeg")})

    assert r.status_code == 200, r.text
    folder = _folder(data, OWNER, entry_id)
    assert not any(f.exists() for f in _files(folder, old))
    assert _usage(engine, OWNER) == _size(_files(folder, r.json()["uuid"]))
    assert _usage(engine, COMPANION) == 0


def test_a_replace_that_grows_is_checked_against_the_owner(env, monkeypatch):
    client, engine, act_as, data = env
    act_as(COMPANION)
    entry_id = _entry(client)
    old = _upload(client, entry_id, _noisy_jpeg(40)).json()["uuid"]
    _enforcing(monkeypatch)
    _seed_usage(engine, OWNER, _MB - 10)

    r = client.put(f"/api/journal/{entry_id}/photos/{old}/replace",
                   files={"file": ("p.jpg", _noisy_jpeg(120), "image/jpeg")})

    assert r.status_code == 402, r.text
    assert (r.json()["resource"], r.json()["account_id"]) == ("storage", OWNER)
    # And a full companion does not stop it while the owner has room.
    _seed_usage(engine, OWNER, 0)
    _seed_usage(engine, COMPANION, _MB - 10)
    r = client.put(f"/api/journal/{entry_id}/photos/{old}/replace",
                   files={"file": ("p.jpg", _noisy_jpeg(120), "image/jpeg")})
    assert r.status_code == 200, r.text


# ── Deleting gives the bytes back to the owner ───────────────────────────────

def test_deleting_the_photo_removes_its_files_and_gives_the_owner_the_bytes_back(env):
    client, engine, act_as, data = env
    act_as(COMPANION)
    entry_id = _entry(client)
    uuid = _upload(client, entry_id).json()["uuid"]
    files = _files(_folder(data, OWNER, entry_id), uuid)
    assert _usage(engine, OWNER) == _size(files) > 0

    assert client.delete(f"/api/journal/{entry_id}/photos/{uuid}").status_code == 204

    assert not any(f.exists() for f in files)
    assert _usage(engine, OWNER) == 0


def test_deleting_the_entry_removes_its_files_and_gives_the_owner_the_bytes_back(env):
    client, engine, act_as, data = env
    act_as(COMPANION)
    entry_id = _entry(client)
    uuid = _upload(client, entry_id).json()["uuid"]
    folder = _folder(data, OWNER, entry_id)
    assert _usage(engine, OWNER) == _size(_files(folder, uuid)) > 0

    assert client.delete(f"/api/journal/{entry_id}").status_code == 204

    assert not folder.exists()
    assert _usage(engine, OWNER) == 0


# ── The owner's own and legacy entries are where they always were ────────────

def _legacy_entry() -> int:
    with Session(db_module.engine) as sess:
        row = DBJournalEntry(project_id=1, date="2026-06-01", geo_mode="custom",
                             photos_json="[]", user_info_id=None)
        sess.add(row)
        sess.commit()
        sess.refresh(row)
        sess.add(DBProjectItem(project_id=1, position=0, item_type="journal",
                               journal_id=row.id))
        sess.commit()
        return row.id


@pytest.mark.parametrize("make", ["own", "legacy"])
def test_the_owner_s_own_and_legacy_entries_keep_their_folder(env, make):
    client, engine, act_as, data = env
    act_as(OWNER)
    entry_id = _entry(client) if make == "own" else _legacy_entry()

    uuid = _upload(client, entry_id).json()["uuid"]

    files = _files(_folder(data, OWNER, entry_id), uuid)
    assert all(f.is_file() for f in files)
    assert _usage(engine, OWNER) == _size(files)
    assert client.get(f"/api/journal/{entry_id}/photos/{uuid}").status_code == 200
    assert client.get(f"/api/journal/{entry_id}/photos/{uuid}/thumb").status_code == 200
    assert client.delete(f"/api/journal/{entry_id}/photos/{uuid}").status_code == 204
    assert _usage(engine, OWNER) == 0
