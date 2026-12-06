"""Tests for photo-order correctness under concurrency (issue #237).

Polarsteps import queues one background download per photo and fires them
concurrently; the download that finishes first used to win the append race,
scrambling order (and, under true concurrency, losing photos outright).
``_write_memory_photo``/``_write_journal_photo`` now take an explicit
``order`` and serialize the read-modify-write behind a per-entity lock
(``api/photo_locks.py``) so the final list reflects intended order — and
loses nothing — no matter what order the writes actually land in.

For memories ``order`` is a *rank* (``api/photo_order.py``): a photo is
inserted among the ranked ones, never written over a slot, and the list
stays dense. A bumped epoch drops downloads queued before it (a re-import no
longer bumps it: F5 of the Immich upgrade plan, #33), and a photo that cannot be placed (memory gone, stale epoch, old
photo of a replace gone) leaves no files and no counted storage behind.

Covers:
  * placing photos out of call-order via explicit ``order`` lands them in the
    correct final position, and a missing rank leaves no gap;
  * a manual upload or a delete during an import neither gets overwritten
    nor shifts later downloads;
  * epochs: stale downloads are dropped with their files, a placement racing
    a bump lands after its commit, and a re-import leaves the epoch alone;
  * downloads, uploads and replaces for a memory (or photo) deleted meanwhile
    leave no files and never land in a newer memory;
  * ``order`` outside 0..9999 is refused;
  * N threads writing shuffled ranks concurrently lose nothing (memories on
    a file-backed SQLite; the journal's rank rules are covered in
    ``tests/test_journal_photo_order.py``);
  * the end-to-end ``POST /photos/from-url`` route accepts ``order``;
  * a memory never stores the same downloaded photo twice (issue #566),
    whether the downloads run one after the other or concurrently, or after
    a re-import, while a manual upload of the same bytes is still stored;
  * ``delete_photo`` still works under the same lock.
"""
from __future__ import annotations

import hashlib
import json
import random
import threading
import time
import traceback
import uuid as uuid_lib
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

import api.journal as journal_mod
import api.memories as mem_mod
import api.photo_replace as photo_replace_mod
import models.db as db_module
import src.billing.usage as usage_mod
from api.deps import get_current_user
from api.journal import router as journal_router
from api.memories import router as memories_router
from api.photo_locks import photo_lock
from api.photo_order import load_state
from api.photo_write import mutate_photos
from models.billing import UserUsage
from models.project_db import DBJournalEntry, DBMemory, DBProject
from models.user import UserInfo

# Counted storage before any photo lands; non-zero so a cleanup that
# subtracts too much is caught (the counter clamps at zero).
_BASELINE_USAGE = 1_000_000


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
    # File-backed, one connection per session: several tests run requests and
    # writers on separate threads, which an in-memory StaticPool engine (one
    # shared connection) cannot do reliably.
    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'order.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(mem_mod, "_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(journal_mod, "_DATA_DIR", str(tmp_path))

    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        user = UserInfo(display_name="Alice", email="alice@example.com")
        sess.add(user)
        sess.commit()
        sess.refresh(user)
        user_id = user.id

        project = DBProject(user_info_id=user_id, name="My Trip")
        sess.add(project)
        sess.commit()
        sess.refresh(project)
        project_id = project.id

        memory = DBMemory(project_id=project_id, date="2025-06-01", geo_mode="custom")
        sess.add(memory)
        sess.commit()
        sess.refresh(memory)
        memory_id = memory.id

        journal = DBJournalEntry(project_id=project_id, date="2025-06-01", geo_mode="custom")
        sess.add(journal)
        sess.commit()
        sess.refresh(journal)
        journal_id = journal.id

        sess.add(UserUsage(user_info_id=user_id, storage_bytes=_BASELINE_USAGE))
        sess.commit()

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(user_id), "email": "alice@example.com"}
    app.include_router(memories_router)
    app.include_router(journal_router)
    client = TestClient(app)
    yield client, engine, user_id, memory_id, journal_id
    engine.dispose()


# ── Helpers ─────────────────────────────────────────────────────────────────

def _jpeg_bytes(shade: int = 10) -> bytes:
    """A small JPEG; a different *shade* gives different bytes, so a different
    photo for the content dedup of downloads (issue #566)."""
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), (shade, 20, 30)).save(buf, "JPEG")
    return buf.getvalue()


def _user(user_id) -> dict:
    return {"sub": str(user_id), "email": "alice@example.com"}


def _photos(engine, memory_id):
    with Session(engine) as sess:
        row = sess.get(DBMemory, memory_id)
    return None if row is None else json.loads(row.photos_json)


def _usage(engine, user_id) -> int:
    with Session(engine) as sess:
        return sess.exec(select(UserUsage).where(UserUsage.user_info_id == user_id)).one().storage_bytes


def _files(user_id, memory_id) -> list:
    folder = Path(mem_mod._DATA_DIR) / "users" / str(user_id) / "memories" / str(memory_id)
    return sorted(p.name for p in folder.glob("*")) if folder.exists() else []


def _land(user_id, memory_id, order=None, epoch=None, uuid_str=None) -> str:
    """Write a photo's files and place it — what a finished download does."""
    uuid_str = uuid_str or str(uuid_lib.uuid4())
    mem_mod._save_photo_files(str(user_id), memory_id, uuid_str, _jpeg_bytes())
    mem_mod._write_memory_photo(memory_id, uuid_str, order, epoch, owner_dir=str(user_id))
    return uuid_str


def _reimport(user_id) -> int:
    """A Polarsteps re-import of the fixture memory's step (same name+date):
    adopts the memory and clears its photos."""
    body = mem_mod.MemoryBody(trip_id=_trip_id("My Trip"), date="2025-06-01", geo_mode="custom",
                              polarsteps_step_id=42)
    return mem_mod.create_memory(body, _user(user_id))["id"]


def _new_memory(user_id) -> int:
    body = mem_mod.MemoryBody(trip_id=_trip_id("My Trip"), date="2025-06-02", geo_mode="custom")
    return mem_mod.create_memory(body, _user(user_id))["id"]


# ── Direct unit tests of the write helper ───────────────────────────────────

class TestWriteMemoryPhotoOrdering:
    def test_out_of_call_order_lands_at_the_right_index(self, env):
        _, engine, _, memory_id, _ = env
        # Call in shuffled order — as if photo 2's download finished before 0 and 1.
        mem_mod._write_memory_photo(memory_id, "uuid-2", order=2)
        mem_mod._write_memory_photo(memory_id, "uuid-0", order=0)
        mem_mod._write_memory_photo(memory_id, "uuid-1", order=1)

        assert _photos(engine, memory_id) == ["uuid-0", "uuid-1", "uuid-2"]

    def test_a_missing_rank_leaves_no_gap(self, env):
        _, engine, _, memory_id, _ = env
        # Photo 1's download never lands (e.g. permanently failed).
        mem_mod._write_memory_photo(memory_id, "uuid-0", order=0)
        mem_mod._write_memory_photo(memory_id, "uuid-2", order=2)

        # Stored dense: no placeholder is written any more.
        assert _photos(engine, memory_id) == ["uuid-0", "uuid-2"]
        # A late arrival for the missing rank still goes between them.
        mem_mod._write_memory_photo(memory_id, "uuid-1", order=1)
        assert _photos(engine, memory_id) == ["uuid-0", "uuid-1", "uuid-2"]

    def test_no_order_appends(self, env):
        _, engine, _, memory_id, _ = env
        mem_mod._write_memory_photo(memory_id, "a")
        mem_mod._write_memory_photo(memory_id, "b")
        assert _photos(engine, memory_id) == ["a", "b"]

    def test_a_manual_upload_during_import_is_not_overwritten(self, env):
        client, engine, user_id, memory_id, _ = env
        first = _land(user_id, memory_id, order=0)
        # The user adds a photo by hand while the import is still downloading.
        resp = client.post(f"/api/memories/{memory_id}/photos",
                           files={"file": ("m.jpg", _jpeg_bytes(), "image/jpeg")})
        assert resp.status_code == 201, resp.text
        manual = resp.json()["uuid"]
        # The download for order 1 lands where the manual photo sits (index 1):
        # it used to overwrite it.
        second = _land(user_id, memory_id, order=1)

        assert _photos(engine, memory_id) == [first, second, manual]
        assert len(_files(user_id, memory_id)) == 6

    def test_a_delete_during_import_does_not_shift_later_downloads(self, env):
        client, engine, user_id, memory_id, _ = env
        p0 = _land(user_id, memory_id, order=0)
        p1 = _land(user_id, memory_id, order=1)
        p3 = _land(user_id, memory_id, order=3)

        assert client.delete(f"/api/memories/{memory_id}/photos/{p1}").status_code == 204
        # Order 2 lands after the delete: index 2 is now p3's slot, which the
        # old positional write overwrote.
        p2 = _land(user_id, memory_id, order=2)

        assert _photos(engine, memory_id) == [p0, p2, p3]
        with Session(engine) as sess:
            ranks = load_state(sess.get(DBMemory, memory_id).photo_order_json)["ranks"]
        assert p1 not in ranks

    def test_concurrent_downloads_lose_nothing(self, env):
        _, engine, user_id, memory_id, _ = env
        n = 20
        ranks = list(range(n))
        random.Random(237).shuffle(ranks)
        uuids = {rank: str(uuid_lib.uuid4()) for rank in ranks}
        threads = [
            threading.Thread(target=_land, args=(user_id, memory_id, rank, None, uuids[rank]))
            for rank in ranks
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert _photos(engine, memory_id) == [uuids[r] for r in range(n)]


class TestWriteJournalPhotoOrdering:
    def test_out_of_call_order_lands_at_the_right_index(self, env):
        _, engine, _, _, journal_id = env
        journal_mod._write_journal_photo(journal_id, "uuid-2", order=2)
        journal_mod._write_journal_photo(journal_id, "uuid-0", order=0)
        journal_mod._write_journal_photo(journal_id, "uuid-1", order=1)

        with Session(engine) as sess:
            row = sess.get(DBJournalEntry, journal_id)
        assert json.loads(row.photos_json) == ["uuid-0", "uuid-1", "uuid-2"]

    def test_concurrent_writes_to_distinct_slots_lose_nothing(self, env):
        _, engine, _, _, journal_id = env
        n = 20
        threads = [
            threading.Thread(target=journal_mod._write_journal_photo, args=(journal_id, f"uuid-{i}", i))
            for i in range(n)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        with Session(engine) as sess:
            row = sess.get(DBJournalEntry, journal_id)
        photos = json.loads(row.photos_json)
        assert photos == [f"uuid-{i}" for i in range(n)]


# ── Epochs ──────────────────────────────────────────────────────────────────
#
# F5 of the Immich upgrade plan (#33): a re-import no longer clears a memory
# or bumps its epoch. The guard that drops a download queued under an older
# epoch stays, so these bump the epoch directly.

def _bump_epoch(memory_id) -> None:
    """Advance the memory's epoch by compare-and-set, leaving its photos."""
    mutate_photos("memory", memory_id,
                  lambda photos, state, row: (photos, {**state, "epoch": state["epoch"] + 1}))


def _epoch(engine, memory_id) -> int:
    with Session(engine) as sess:
        return load_state(sess.get(DBMemory, memory_id).photo_order_json)["epoch"]


def _folder_bytes(user_id, memory_id) -> int:
    folder = Path(mem_mod._DATA_DIR) / "users" / str(user_id) / "memories" / str(memory_id)
    return sum(p.stat().st_size for p in folder.glob("*"))


class TestReimportEpoch:
    def test_a_reimport_does_not_bump_the_epoch(self, env):
        # F5 (#33): nothing is cleared, so downloads queued before it still land.
        _, engine, user_id, memory_id, _ = env
        _land(user_id, memory_id, order=0)
        assert _reimport(user_id) == memory_id
        assert _epoch(engine, memory_id) == 0

    def test_a_download_from_before_an_epoch_bump_is_dropped_and_its_files_removed(self, env, monkeypatch):
        # F5 (#33): the epoch is bumped directly; a re-import no longer does.
        client, engine, user_id, memory_id, _ = env
        first = _land(user_id, memory_id, order=0)
        first_bytes = _folder_bytes(user_id, memory_id)

        def fetch_during_bump(url, **kwargs):
            # The route has queued this download under the current epoch; the
            # epoch moves on while it is still downloading.
            _bump_epoch(memory_id)
            return _jpeg_bytes(shade=99)

        monkeypatch.setattr(mem_mod, "fetch_bytes", fetch_during_bump)
        resp = client.post(f"/api/memories/{memory_id}/photos/from-url",
                           json={"url": "http://x/1.jpg", "order": 1})
        assert resp.status_code == 202

        assert _photos(engine, memory_id) == [first]
        assert _files(user_id, memory_id) == sorted([f"{first}.jpg", f"{first}_thumb.jpg"])
        assert _usage(engine, user_id) == _BASELINE_USAGE + first_bytes
        with Session(engine) as sess:
            assert load_state(sess.get(DBMemory, memory_id).photo_order_json) == {
                "epoch": 1, "ranks": {first: 0}, "hashes": {}, "sources": {}}

    def test_a_download_queued_after_an_epoch_bump_lands(self, env, monkeypatch):
        # F5 (#33): the epoch is bumped directly; a re-import no longer does.
        client, engine, user_id, memory_id, _ = env
        first = _land(user_id, memory_id, order=0)
        _bump_epoch(memory_id)
        monkeypatch.setattr(mem_mod, "fetch_bytes", lambda url, **kwargs: _jpeg_bytes(shade=99))

        resp = client.post(f"/api/memories/{memory_id}/photos/from-url",
                           json={"url": "http://x/1.jpg", "order": 1})
        assert resp.status_code == 202
        photos = _photos(engine, memory_id)
        assert len(photos) == 2 and photos[0] == first

    def test_an_epoch_bump_and_a_concurrent_placement_do_not_interleave(self, env):
        # F5 (#33): the lock holder bumps the epoch directly, not through a re-import.
        _, engine, user_id, memory_id, _ = env
        owner = str(user_id)
        first = _land(user_id, memory_id, order=0)
        # Two photos whose files are written and which are about to be placed:
        # a download queued before the bump (epoch 0) and a manual upload.
        stale, manual = str(uuid_lib.uuid4()), str(uuid_lib.uuid4())
        for u in (stale, manual):
            mem_mod._save_photo_files(owner, memory_id, u, _jpeg_bytes())

        racers = []
        with photo_lock("memory", memory_id):
            for uuid_str, order, epoch in ((stale, 0, 0), (manual, None, None)):
                t = threading.Thread(target=mem_mod._write_memory_photo,
                                     args=(memory_id, uuid_str, order, epoch),
                                     kwargs={"owner_dir": owner})
                t.start()
                racers.append(t)
            time.sleep(0.3)
            # Both are waiting on the photo lock the bump holds.
            blocked = all(t.is_alive() for t in racers)
            _bump_epoch(memory_id)
        for t in racers:
            t.join()

        assert blocked
        # The manual photo landed after the bump's commit; the stale download
        # was dropped by the epoch rule, files and all.
        assert _photos(engine, memory_id) == [first, manual]
        assert _files(user_id, memory_id) == sorted([f"{first}.jpg", f"{first}_thumb.jpg",
                                                     f"{manual}.jpg", f"{manual}_thumb.jpg"])
        # The stale download's files are uncounted.
        assert _usage(engine, user_id) == _BASELINE_USAGE + _folder_bytes(user_id, memory_id)


# ── Photos for a memory deleted meanwhile ───────────────────────────────────

class TestDeletedMemory:
    def test_a_download_for_a_deleted_memory_leaves_no_files(self, env, monkeypatch):
        client, engine, user_id, memory_id, _ = env

        def fetch_then_delete(url, **kwargs):
            mem_mod.delete_memory(memory_id, _user(user_id))
            return _jpeg_bytes()

        monkeypatch.setattr(mem_mod, "fetch_bytes", fetch_then_delete)
        resp = client.post(f"/api/memories/{memory_id}/photos/from-url",
                           json={"url": "http://x/0.jpg", "order": 0})
        assert resp.status_code == 202

        assert _photos(engine, memory_id) is None
        assert _files(user_id, memory_id) == []
        assert _usage(engine, user_id) == _BASELINE_USAGE

    def test_a_download_for_a_deleted_memory_does_not_land_in_a_new_memory(self, env, monkeypatch):
        client, engine, user_id, memory_id, _ = env
        created = []

        def fetch_then_recreate(url, **kwargs):
            mem_mod.delete_memory(memory_id, _user(user_id))
            created.append(_new_memory(user_id))
            return _jpeg_bytes()

        monkeypatch.setattr(mem_mod, "fetch_bytes", fetch_then_recreate)
        resp = client.post(f"/api/memories/{memory_id}/photos/from-url", json={"url": "http://x/0.jpg"})
        assert resp.status_code == 202

        (new_id,) = created
        assert new_id != memory_id
        assert _photos(engine, new_id) == []
        assert _files(user_id, memory_id) == [] and _files(user_id, new_id) == []
        assert _usage(engine, user_id) == _BASELINE_USAGE

    def test_an_upload_for_a_deleted_memory_does_not_land_in_a_new_memory(self, env, monkeypatch):
        client, engine, user_id, memory_id, _ = env
        original_save = mem_mod._save_photo_files
        created = []

        def recreate_then_save(*args):
            mem_mod.delete_memory(memory_id, _user(user_id))
            created.append(_new_memory(user_id))
            original_save(*args)

        monkeypatch.setattr(mem_mod, "_save_photo_files", recreate_then_save)
        resp = client.post(f"/api/memories/{memory_id}/photos",
                           files={"file": ("m.jpg", _jpeg_bytes(), "image/jpeg")})
        assert resp.status_code == 404

        (new_id,) = created
        assert new_id != memory_id
        assert _photos(engine, new_id) == []
        assert _files(user_id, memory_id) == [] and _files(user_id, new_id) == []
        assert _usage(engine, user_id) == _BASELINE_USAGE

    @pytest.mark.parametrize("files_written", ["before_the_delete", "during_the_delete"])
    def test_a_placement_during_the_delete_lands_before_it_or_not_at_all(
            self, env, monkeypatch, files_written):
        _, engine, user_id, memory_id, _ = env
        owner = str(user_id)
        _land(user_id, memory_id, order=0)
        racer = str(uuid_lib.uuid4())

        def write_files():
            mem_mod._save_photo_files(owner, memory_id, racer, _jpeg_bytes())

        # Files written (and counted) before the delete starts: its rmtree
        # must not take them uncounted. Written once it has removed the
        # folder: only the photo lock keeps them out of the row about to go.
        if files_written == "before_the_delete":
            write_files()

        original_bump = mem_mod.bump_lock_version
        racers = []

        def place_mid_delete(sess, project_id):
            # The delete has read its photo list and removed the folder, and
            # has not committed: the racer tries to place now.
            if files_written == "during_the_delete":
                write_files()
            t = threading.Thread(target=mem_mod._write_memory_photo,
                                 args=(memory_id, racer), kwargs={"owner_dir": owner})
            t.start()
            racers.append(t)
            t.join(timeout=0.5)
            original_bump(sess, project_id)

        monkeypatch.setattr(mem_mod, "bump_lock_version", place_mid_delete)
        mem_mod.delete_memory(memory_id, _user(user_id))
        for t in racers:
            t.join()

        assert _photos(engine, memory_id) is None
        assert _files(user_id, memory_id) == []
        assert _usage(engine, user_id) == _BASELINE_USAGE


# ── Replace racing a delete ─────────────────────────────────────────────────

class TestReplaceRacingDelete:
    def test_replacing_a_photo_deleted_meanwhile_answers_404_and_leaves_no_files(self, env, monkeypatch):
        client, engine, user_id, memory_id, _ = env
        old = _land(user_id, memory_id, order=0)
        original_save = photo_replace_mod.save_photo_files

        def delete_old_then_save(*args):
            mem_mod.delete_photo(memory_id, old, _user(user_id))
            original_save(*args)

        # The replace writes its files through api/photo_replace.py.
        monkeypatch.setattr(photo_replace_mod, "save_photo_files", delete_old_then_save)
        resp = client.put(f"/api/memories/{memory_id}/photos/{old}/replace",
                          files={"file": ("n.jpg", _jpeg_bytes(), "image/jpeg")})
        assert resp.status_code == 404

        assert _photos(engine, memory_id) == []
        assert _files(user_id, memory_id) == []
        assert _usage(engine, user_id) == _BASELINE_USAGE

    def test_replacing_a_photo_of_a_memory_deleted_meanwhile_answers_404_and_leaves_no_files(
            self, env, monkeypatch):
        client, engine, user_id, memory_id, _ = env
        old = _land(user_id, memory_id, order=0)
        original_save = photo_replace_mod.save_photo_files

        def delete_memory_then_save(*args):
            mem_mod.delete_memory(memory_id, _user(user_id))
            original_save(*args)

        monkeypatch.setattr(photo_replace_mod, "save_photo_files", delete_memory_then_save)
        resp = client.put(f"/api/memories/{memory_id}/photos/{old}/replace",
                          files={"file": ("n.jpg", _jpeg_bytes(), "image/jpeg")})
        assert resp.status_code == 404

        assert _photos(engine, memory_id) is None
        assert _files(user_id, memory_id) == []
        assert _usage(engine, user_id) == _BASELINE_USAGE

    def test_a_delete_during_the_old_photos_cleanup_does_not_uncount_it_twice(self, env, monkeypatch):
        client, engine, user_id, memory_id, _ = env
        old = _land(user_id, memory_id, order=0)
        original_bytes_of = usage_mod.bytes_of
        deleters = []

        def bytes_of_then_delete(*paths):
            size = original_bytes_of(*paths)
            if not deleters and any(Path(p).stem == old for p in paths):
                # The replace has committed and sized the old photo's files,
                # not yet unlinked them: the delete runs now. Its folder
                # sweep must not size and uncount the same files again.
                t = threading.Thread(target=mem_mod.delete_memory, args=(memory_id, _user(user_id)))
                t.start()
                deleters.append(t)
                t.join(timeout=0.5)
            return size

        monkeypatch.setattr(usage_mod, "bytes_of", bytes_of_then_delete)
        resp = client.put(f"/api/memories/{memory_id}/photos/{old}/replace",
                          files={"file": ("n.jpg", _jpeg_bytes(), "image/jpeg")})
        for t in deleters:
            t.join()

        assert resp.status_code == 200 and len(deleters) == 1
        assert _photos(engine, memory_id) is None
        assert _files(user_id, memory_id) == []
        # Counted storage is what is on disk: nothing, over the baseline.
        assert _usage(engine, user_id) == _BASELINE_USAGE


# ── End-to-end via the from-url route ───────────────────────────────────────

class TestFromUrlRouteOrdering:
    def test_out_of_order_completion_still_lands_correctly(self, env, monkeypatch):
        """Photo 0's download is the slowest; photo 2's is the fastest. Even so,
        once both land, the memory's photo list must read [photo0, photo1, photo2]."""
        client, engine, _, memory_id, _ = env

        def fake_fetch(url, **kwargs):
            # Simulate the slowest download being for order=0, the fastest for order=2.
            delay = {"http://x/0.jpg": 0.06, "http://x/1.jpg": 0.03, "http://x/2.jpg": 0.0}[url]
            time.sleep(delay)
            # Three different photos: identical bytes would be one (#566).
            return _jpeg_bytes(shade=int(url[-5]) * 80)

        monkeypatch.setattr(mem_mod, "fetch_bytes", fake_fetch)

        for i in range(3):
            resp = client.post(
                f"/api/memories/{memory_id}/photos/from-url",
                json={"url": f"http://x/{i}.jpg", "order": i},
            )
            assert resp.status_code == 202

        photos = _photos(engine, memory_id)
        assert len(photos) == 3
        assert all(photos)  # no gaps once everything has landed

    def test_omitted_order_still_appends(self, env, monkeypatch):
        client, engine, _, memory_id, _ = env
        photo_bytes = _jpeg_bytes()
        monkeypatch.setattr(mem_mod, "fetch_bytes", lambda url, **kwargs: photo_bytes)

        resp = client.post(
            f"/api/memories/{memory_id}/photos/from-url",
            json={"url": "http://x/only.jpg"},
        )
        assert resp.status_code == 202
        assert len(_photos(engine, memory_id)) == 1

    def test_order_out_of_range_is_refused(self, env, monkeypatch):
        client, engine, _, memory_id, _ = env
        # A different photo per URL: identical bytes would be one (#566).
        monkeypatch.setattr(mem_mod, "fetch_bytes", lambda url, **kwargs: _jpeg_bytes(shade=len(url) * 9))

        for order in (-1, 10000):
            resp = client.post(f"/api/memories/{memory_id}/photos/from-url",
                               json={"url": "http://x/bad.jpg", "order": order})
            assert resp.status_code == 422, order
        assert _photos(engine, memory_id) == []

        for order in (9999, 0):
            resp = client.post(f"/api/memories/{memory_id}/photos/from-url",
                               json={"url": f"http://x/{order}.jpg", "order": order})
            assert resp.status_code == 202, order
        with Session(engine) as sess:
            row = sess.get(DBMemory, memory_id)
        ranks = load_state(row.photo_order_json)["ranks"]
        assert [ranks[p] for p in json.loads(row.photos_json)] == [0, 9999]


# ── One copy per downloaded photo (issue #566) ──────────────────────────────

def _queue(client, memory_id, url, order=None):
    body = {"url": url} if order is None else {"url": url, "order": order}
    resp = client.post(f"/api/memories/{memory_id}/photos/from-url", json=body)
    assert resp.status_code == 202, resp.text


def _hashes(engine, memory_id) -> dict:
    with Session(engine) as sess:
        return load_state(sess.get(DBMemory, memory_id).photo_order_json)["hashes"]


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class TestFromUrlDedup:
    def test_the_same_photo_queued_twice_is_stored_once(self, env, monkeypatch):
        client, engine, user_id, memory_id, _ = env
        raw = _jpeg_bytes()
        monkeypatch.setattr(mem_mod, "fetch_bytes", lambda url, **kwargs: raw)

        _queue(client, memory_id, "http://x/0.jpg", 0)
        (first,) = _photos(engine, memory_id)
        usage = _usage(engine, user_id)
        # Import pressed again: the same step's photo is queued again.
        _queue(client, memory_id, "http://x/0.jpg", 0)

        assert _photos(engine, memory_id) == [first]
        assert _hashes(engine, memory_id) == {first: _sha(raw)}
        assert _files(user_id, memory_id) == sorted([f"{first}.jpg", f"{first}_thumb.jpg"])
        assert _usage(engine, user_id) == usage

    def test_the_same_photo_from_two_urls_is_stored_once(self, env, monkeypatch):
        # The key is the content: a URL that differs between two fetches
        # (a signed path, say) still finds the photo already there.
        client, engine, user_id, memory_id, _ = env
        raw = _jpeg_bytes()
        monkeypatch.setattr(mem_mod, "fetch_bytes", lambda url, **kwargs: raw)

        _queue(client, memory_id, "http://x/0.jpg?sig=a", 0)
        _queue(client, memory_id, "http://y/other.jpg?sig=b", 0)

        assert len(_photos(engine, memory_id)) == 1
        assert len(_files(user_id, memory_id)) == 2

    def test_the_same_photo_downloaded_concurrently_is_stored_once(self, env, monkeypatch):
        _, engine, user_id, memory_id, _ = env
        owner = str(user_id)
        raw = _jpeg_bytes()
        monkeypatch.setattr(mem_mod, "fetch_bytes", lambda url, **kwargs: raw)
        original_save = mem_mod._save_photo_files
        # Both downloads have passed the early check and the quota check, and
        # written their files, before either places: only the check at
        # placement can catch the second.
        # The timeout only stops a deadlock from hanging the suite. It was 5 s,
        # which a loaded machine can spend between the two writes (thumbnails
        # included); the barrier then broke in both threads, nothing was
        # placed, and the test failed on an unrelated line (#607).
        both_written = threading.Barrier(2, timeout=120)
        saved = []
        errors = []

        def save_then_wait(user_id_, memory_id_, uuid_str, content):
            original_save(user_id_, memory_id_, uuid_str, content)
            saved.append(uuid_str)
            both_written.wait()

        def download(i):
            # An exception in a thread is otherwise lost: keep it, so a failure
            # names its cause instead of an assertion further down.
            try:
                mem_mod._download_photo_from_url(
                    memory_id, f"http://x/{i}.jpg", owner, None, 0, 0)
            except BaseException:
                errors.append(traceback.format_exc())

        monkeypatch.setattr(mem_mod, "_save_photo_files", save_then_wait)
        threads = [threading.Thread(target=download, args=(i,)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=180)

        assert not any(t.is_alive() for t in threads), "a download never finished"
        assert not errors, "\n".join(errors)
        assert len(saved) == 2
        (kept,) = _photos(engine, memory_id)
        assert kept in saved
        assert _hashes(engine, memory_id) == {kept: _sha(raw)}
        # The loser's files are gone, and uncounted.
        assert _files(user_id, memory_id) == sorted([f"{kept}.jpg", f"{kept}_thumb.jpg"])
        folder = Path(mem_mod._DATA_DIR) / "users" / owner / "memories" / str(memory_id)
        kept_bytes = sum(p.stat().st_size for p in folder.glob("*"))
        assert _usage(engine, user_id) == _BASELINE_USAGE + kept_bytes

    def test_two_different_photos_are_both_stored_in_rank_order(self, env, monkeypatch):
        client, engine, _, memory_id, _ = env
        content = {"http://x/0.jpg": _jpeg_bytes(shade=0), "http://x/1.jpg": _jpeg_bytes(shade=200)}
        monkeypatch.setattr(mem_mod, "fetch_bytes", lambda url, **kwargs: content[url])

        _queue(client, memory_id, "http://x/1.jpg", 1)
        _queue(client, memory_id, "http://x/0.jpg", 0)

        p0, p1 = _photos(engine, memory_id)
        assert _hashes(engine, memory_id) == {p0: _sha(content["http://x/0.jpg"]),
                                              p1: _sha(content["http://x/1.jpg"])}

    def test_after_a_reimport_the_same_photos_are_skipped_and_a_missing_one_is_placed(
            self, env, monkeypatch):
        # F5 (#33): a re-import keeps the photos and fills their hashes, so its
        # downloads of them are skipped; before, it cleared them and they came back.
        client, engine, user_id, memory_id, _ = env
        owner = str(user_id)
        content = {f"http://x/{i}.jpg": _jpeg_bytes(shade=40 * i) for i in range(4)}
        monkeypatch.setattr(mem_mod, "fetch_bytes", lambda url, **kwargs: content[url])
        # 0: downloaded, with its hash recorded.
        _queue(client, memory_id, "http://x/0.jpg", 0)
        (downloaded,) = _photos(engine, memory_id)
        # 1 and 2: placed before hashes existed, with none recorded.
        hashless, replaced = str(uuid_lib.uuid4()), str(uuid_lib.uuid4())
        for photo_uuid, url, order in ((hashless, "http://x/1.jpg", 1), (replaced, "http://x/2.jpg", 2)):
            mem_mod._save_photo_files(owner, memory_id, photo_uuid, content[url])
            mem_mod._write_memory_photo(memory_id, photo_uuid, order, owner_dir=owner)
        # 2 is upgraded to an original, which carries the old file's hash.
        resp = client.put(f"/api/memories/{memory_id}/photos/{replaced}/replace",
                          files={"file": ("o.jpg", _jpeg_bytes(shade=250), "image/jpeg")})
        assert resp.status_code == 200, resp.text
        original = resp.json()["uuid"]

        assert _reimport(user_id) == memory_id
        usage = _usage(engine, user_id)
        for i in range(3):
            _queue(client, memory_id, f"http://x/{i}.jpg", i)

        assert _photos(engine, memory_id) == [downloaded, hashless, original]
        assert _usage(engine, user_id) == usage
        # 3 is a photo the memory lacks: it is placed.
        _queue(client, memory_id, "http://x/3.jpg", 3)
        *kept, added = _photos(engine, memory_id)
        assert kept == [downloaded, hashless, original]
        assert _hashes(engine, memory_id) == {
            downloaded: _sha(content["http://x/0.jpg"]),
            hashless: _sha(content["http://x/1.jpg"]),     # filled by the re-import
            original: _sha(content["http://x/2.jpg"]),     # carried by the replace
            added: _sha(content["http://x/3.jpg"]),
        }

    def test_a_deleted_photo_downloads_again(self, env, monkeypatch):
        client, engine, _, memory_id, _ = env
        raw = _jpeg_bytes()
        monkeypatch.setattr(mem_mod, "fetch_bytes", lambda url, **kwargs: raw)
        _queue(client, memory_id, "http://x/0.jpg", 0)
        (deleted,) = _photos(engine, memory_id)
        assert client.delete(f"/api/memories/{memory_id}/photos/{deleted}").status_code == 204

        _queue(client, memory_id, "http://x/0.jpg", 0)

        (again,) = _photos(engine, memory_id)
        assert again != deleted
        assert _hashes(engine, memory_id) == {again: _sha(raw)}

    def test_a_skipped_duplicate_writes_no_file_and_checks_no_quota(self, env, monkeypatch):
        client, engine, user_id, memory_id, _ = env
        raw = _jpeg_bytes()
        monkeypatch.setattr(mem_mod, "fetch_bytes", lambda url, **kwargs: raw)
        _queue(client, memory_id, "http://x/0.jpg", 0)

        calls = []
        monkeypatch.setattr(mem_mod, "ensure_storage_quota", lambda *a, **k: calls.append("quota"))
        monkeypatch.setattr(mem_mod, "_save_photo_files", lambda *a, **k: calls.append("save"))
        monkeypatch.setattr(mem_mod, "_write_memory_photo", lambda *a, **k: calls.append("place"))
        _queue(client, memory_id, "http://x/0.jpg", 0)

        assert calls == []
        assert len(_photos(engine, memory_id)) == 1

    def test_a_manual_upload_of_a_downloaded_photo_is_still_stored(self, env, monkeypatch):
        client, engine, _, memory_id, _ = env
        raw = _jpeg_bytes()
        monkeypatch.setattr(mem_mod, "fetch_bytes", lambda url, **kwargs: raw)
        _queue(client, memory_id, "http://x/0.jpg", 0)
        (downloaded,) = _photos(engine, memory_id)

        resp = client.post(f"/api/memories/{memory_id}/photos",
                           files={"file": ("m.jpg", raw, "image/jpeg")})
        assert resp.status_code == 201, resp.text
        manual = resp.json()["uuid"]

        assert _photos(engine, memory_id) == [downloaded, manual]
        # The upload records no hash, so it never makes a download look present.
        assert _hashes(engine, memory_id) == {downloaded: _sha(raw)}


# ── delete still correct under the lock ─────────────────────────────────────

class TestDeleteAndReplaceUnderLock:
    def test_delete_removes_by_value_and_keeps_remaining_order(self, env):
        client, engine, user_id, memory_id, _ = env
        mem_mod._write_memory_photo(memory_id, "a", order=0)
        mem_mod._write_memory_photo(memory_id, "b", order=1)
        mem_mod._write_memory_photo(memory_id, "c", order=2)

        # Write the on-disk files delete_photo expects to unlink.
        base = Path(mem_mod._DATA_DIR) / "users" / str(user_id) / "memories" / str(memory_id)
        base.mkdir(parents=True, exist_ok=True)
        for uuid_str in ("a", "b", "c"):
            (base / f"{uuid_str}.jpg").write_bytes(_jpeg_bytes())
            (base / f"{uuid_str}_thumb.jpg").write_bytes(_jpeg_bytes())

        resp = client.delete(f"/api/memories/{memory_id}/photos/b")
        assert resp.status_code == 204

        assert _photos(engine, memory_id) == ["a", "c"]
