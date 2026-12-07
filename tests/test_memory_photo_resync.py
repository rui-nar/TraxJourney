"""Re-sync a memory's photos from Polarsteps (issue #565).

``POST /api/memories/{id}/photos/resync`` prepares a memory imported from a
Polarsteps step, then the app queues the step's photos again through
``POST /photos/from-url``:

  * ``merge`` hashes the photos that have no hash yet, and the downloads that
    follow carry ``rerank``: a photo the memory has moves to its rank, one it
    lacks is placed, a hand-added one stays after them;
  * ``replace`` (trip owner only) empties the list, bumps the epoch and
    deletes the listed photos' files with the storage counter following,
    unless there is nothing to download or the owner's storage is full;
  * without ``rerank`` a duplicate download still changes nothing.

Fetching is faked; the database is a file-backed SQLite, since one test runs
downloads on several threads.
"""
from __future__ import annotations

import hashlib
import json
import threading
import traceback
import uuid as uuid_lib
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

import api.memories as mem_mod
import models.db as db_module
from api.deps import get_current_user
from api.memories import router as memories_router
from api.photo_order import load_state
from api.router import _quota_handler
from models.billing import UserUsage
from models.project_db import DBMemory, DBProject, DBProjectMember
from models.user import UserInfo
from src.exceptions.errors import QuotaExceeded

# Counted storage before any photo lands; non-zero so a cleanup that
# subtracts too much is caught (the counter clamps at zero).
_BASELINE_USAGE = 1_000_000
_STEP_ID = 220373126


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Owner Alice, editor Bob, a trip with a memory imported from a step and
    one with no step id. Yields a namespace; ``env.act_as(user_id)`` switches
    the caller."""
    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'resync.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(mem_mod, "_DATA_DIR", str(tmp_path))
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY", "FREE_MAX_STORAGE_MB"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        owner = UserInfo(display_name="Alice", email="alice@example.com")
        editor = UserInfo(display_name="Bob", email="bob@example.com")
        sess.add(owner)
        sess.add(editor)
        sess.commit()
        project = DBProject(user_info_id=owner.id, name="My Trip")
        sess.add(project)
        sess.commit()
        sess.add(DBProjectMember(project_id=project.id, user_info_id=editor.id, role="editor",
                                 invited_by=owner.id))
        memory = DBMemory(project_id=project.id, date="2025-06-01", geo_mode="custom",
                          polarsteps_step_id=_STEP_ID)
        no_step = DBMemory(project_id=project.id, date="2025-06-02", geo_mode="custom")
        sess.add(memory)
        sess.add(no_step)
        sess.add(UserUsage(user_info_id=owner.id, storage_bytes=_BASELINE_USAGE))
        sess.commit()
        ids = owner.id, editor.id, memory.id, no_step.id

    current = {"uid": ids[0]}
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(current["uid"]), "email": "x@e.com"}
    app.include_router(memories_router)
    app.add_exception_handler(QuotaExceeded, _quota_handler)

    class Env:
        client = TestClient(app)
        owner_id, editor_id, memory_id, no_step_id = ids

        @staticmethod
        def act_as(user_id):
            current["uid"] = user_id

    Env.engine = engine
    yield Env
    engine.dispose()


# ── Helpers ─────────────────────────────────────────────────────────────────

def _jpeg_bytes(shade: int) -> bytes:
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), (shade, 20, 30)).save(buf, "JPEG")
    return buf.getvalue()


_STEP = {f"http://ps/{i}.jpg": _jpeg_bytes(shade=40 * i + 10) for i in range(4)}


def _url(i: int) -> str:
    return f"http://ps/{i}.jpg"


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def fake_fetch(monkeypatch):
    fetched = []

    def fetch(url, **kwargs):
        fetched.append(url)
        return _STEP[url]

    monkeypatch.setattr(mem_mod, "fetch_bytes", fetch)
    return fetched


def _seed(env, photos: list, state: dict | None = None) -> None:
    """Store each ``(uuid, raw)`` of *photos* as a counted photo of the step
    memory, listed in that order with *state* (no hashes, no ranks: an import
    from before #237 and #566)."""
    owner = str(env.owner_id)
    for photo_uuid, raw in photos:
        mem_mod._save_photo_files(owner, env.memory_id, photo_uuid, raw)
    with Session(env.engine) as sess:
        row = sess.get(DBMemory, env.memory_id)
        row.photos_json = json.dumps([u for u, _ in photos])
        row.photo_order_json = json.dumps(state or {"epoch": 0, "ranks": {}, "hashes": {}, "sources": {}})
        sess.add(row)
        sess.commit()


def _photos(env, memory_id=None) -> list:
    with Session(env.engine) as sess:
        return json.loads(sess.get(DBMemory, memory_id or env.memory_id).photos_json or "[]")


def _state(env) -> dict:
    with Session(env.engine) as sess:
        return load_state(sess.get(DBMemory, env.memory_id).photo_order_json)


def _usage(env) -> int:
    with Session(env.engine) as sess:
        return sess.exec(select(UserUsage).where(UserUsage.user_info_id == env.owner_id)).one().storage_bytes


def _folder(env) -> Path:
    return Path(mem_mod._DATA_DIR) / "users" / str(env.owner_id) / "memories" / str(env.memory_id)


def _files(env) -> list:
    folder = _folder(env)
    return sorted(p.name for p in folder.glob("*")) if folder.exists() else []


def _files_of(*uuids) -> list:
    return sorted(n for u in uuids for n in (f"{u}.jpg", f"{u}_thumb.jpg"))


def _resync(env, mode, memory_id=None, **extra):
    return env.client.post(f"/api/memories/{memory_id or env.memory_id}/photos/resync",
                           json={"mode": mode, **extra})


def _queue(env, i: int, rerank: bool):
    body = {"url": _url(i), "order": i}
    if rerank:
        body["rerank"] = True
    resp = env.client.post(f"/api/memories/{env.memory_id}/photos/from-url", json=body)
    assert resp.status_code == 202, resp.text


def _new_uuids(n: int) -> list:
    return [str(uuid_lib.uuid4()) for _ in range(n)]


# ── merge ───────────────────────────────────────────────────────────────────

class TestMerge:
    def test_a_resync_puts_the_step_order_back_and_adds_nothing_twice(self, env, fake_fetch):
        # (a) An import from before #237 and #566: no hashes, no ranks, wrong
        # order, and a photo added by hand among them.
        p0, p1, p2, hand = _new_uuids(4)
        _seed(env, [(p2, _STEP[_url(2)]), (p0, _STEP[_url(0)]), (hand, _jpeg_bytes(250)),
                    (p1, _STEP[_url(1)])])
        usage = _usage(env)

        resp = _resync(env, "merge")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"ok": True}
        assert _state(env)["hashes"] == {p0: _sha(_STEP[_url(0)]), p1: _sha(_STEP[_url(1)]),
                                         p2: _sha(_STEP[_url(2)]), hand: _sha(_jpeg_bytes(250))}
        assert _photos(env) == [p2, p0, hand, p1]   # merge itself moves nothing
        for i in (2, 0, 1):
            _queue(env, i, rerank=True)

        assert _photos(env) == [p0, p1, p2, hand]
        state = _state(env)
        assert state["ranks"] == {p0: 0, p1: 1, p2: 2}
        assert state["epoch"] == 0
        assert _files(env) == _files_of(p0, p1, p2, hand)
        assert _usage(env) == usage

    def test_a_missing_photo_is_added_at_its_rank(self, env, fake_fetch):
        # (b)
        p0, p2 = _new_uuids(2)
        _seed(env, [(p2, _STEP[_url(2)]), (p0, _STEP[_url(0)])])
        assert _resync(env, "merge").status_code == 200
        usage = _usage(env)

        for i in range(3):
            _queue(env, i, rerank=True)

        first, added, last = _photos(env)
        assert (first, last) == (p0, p2)
        assert added not in (p0, p2)
        assert _state(env)["hashes"][added] == _sha(_STEP[_url(1)])
        assert _state(env)["ranks"] == {p0: 0, added: 1, p2: 2}
        assert _files(env) == _files_of(p0, added, p2)
        assert _usage(env) == usage + sum(p.stat().st_size for p in _folder(env).glob(f"{added}*"))

    def test_without_rerank_a_duplicate_download_changes_nothing(self, env, fake_fetch):
        # (c) Today's behaviour, which a normal import keeps.
        p0, p1 = _new_uuids(2)
        _seed(env, [(p1, _STEP[_url(1)]), (p0, _STEP[_url(0)])])
        assert _resync(env, "merge").status_code == 200
        state = _state(env)

        for i in range(2):
            _queue(env, i, rerank=False)

        assert _photos(env) == [p1, p0]
        assert _state(env) == state
        assert _files(env) == _files_of(p0, p1)

    def test_rerank_without_order_stores_nothing_and_moves_nothing(self, env, fake_fetch):
        p0, p1 = _new_uuids(2)
        _seed(env, [(p1, _STEP[_url(1)]), (p0, _STEP[_url(0)])])
        assert _resync(env, "merge").status_code == 200
        state = _state(env)

        resp = env.client.post(f"/api/memories/{env.memory_id}/photos/from-url",
                               json={"url": _url(0), "rerank": True})
        assert resp.status_code == 202, resp.text

        assert _photos(env) == [p1, p0]
        assert _state(env) == state

    def test_a_rerank_queued_under_an_older_epoch_changes_nothing(self, env, fake_fetch):
        # (g) A replace (here: its epoch bump alone) since the re-rank was queued.
        p0, p1 = _new_uuids(2)
        _seed(env, [(p1, _STEP[_url(1)]), (p0, _STEP[_url(0)])],
              {"epoch": 3, "ranks": {}, "hashes": {}, "sources": {}})
        assert _resync(env, "merge").status_code == 200
        with Session(env.engine) as sess:
            row = sess.get(DBMemory, env.memory_id)
            bumped = load_state(row.photo_order_json)
            bumped["epoch"] = 4
            row.photo_order_json = json.dumps(bumped)
            sess.add(row)
            sess.commit()
        usage = _usage(env)

        mem_mod._download_photo_from_url(env.memory_id, _url(0), str(env.owner_id), None, 0, 3, True)
        # A photo the memory lacks, queued under the old epoch, is dropped too.
        mem_mod._download_photo_from_url(env.memory_id, _url(2), str(env.owner_id), None, 2, 3, True)

        assert _photos(env) == [p1, p0]
        assert _state(env) == bumped
        assert _files(env) == _files_of(p0, p1)
        assert _usage(env) == usage

    def test_a_photo_deleted_after_the_early_check_is_placed_again(self, env, fake_fetch, monkeypatch):
        # The check inside the lock decides: the photo is gone, so the
        # download is placed as one the memory lacks.
        p0, p1 = _new_uuids(2)
        _seed(env, [(p0, _STEP[_url(0)]), (p1, _STEP[_url(1)])],
              {"epoch": 0, "ranks": {p0: 0, p1: 1}, "hashes": {}, "sources": {}})
        assert _resync(env, "merge").status_code == 200
        original = mem_mod._rerank_memory_photo

        def delete_then_rerank(*args, **kwargs):
            assert env.client.delete(f"/api/memories/{env.memory_id}/photos/{p1}").status_code == 204
            return original(*args, **kwargs)

        monkeypatch.setattr(mem_mod, "_rerank_memory_photo", delete_then_rerank)
        mem_mod._download_photo_from_url(env.memory_id, _url(1), str(env.owner_id), None, 1, 0, True)

        first, again = _photos(env)
        assert first == p0 and again != p1
        assert _state(env)["hashes"][again] == _sha(_STEP[_url(1)])
        assert _files(env) == _files_of(p0, again)

    def test_an_editor_may_merge(self, env, fake_fetch):
        env.act_as(env.editor_id)
        assert _resync(env, "merge").status_code == 200

    def test_two_resyncs_at_once_leave_each_photo_once_in_step_order(self, env, fake_fetch):
        p0, p1, p2, hand = _new_uuids(4)
        _seed(env, [(p2, _STEP[_url(2)]), (hand, _jpeg_bytes(250)), (p0, _STEP[_url(0)])])
        assert _resync(env, "merge").status_code == 200
        errors = []

        def run(order):
            try:
                for i in order:
                    mem_mod._download_photo_from_url(
                        env.memory_id, _url(i), str(env.owner_id), None, i, 0, True)
            except BaseException:
                errors.append(traceback.format_exc())

        threads = [threading.Thread(target=run, args=(order,))
                   for order in ((0, 1, 2, 3), (3, 2, 1, 0), (1, 3, 0, 2))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=180)

        assert not any(t.is_alive() for t in threads), "a re-sync never finished"
        assert not errors, "\n".join(errors)
        photos = _photos(env)
        assert len(photos) == len(set(photos)) == 5
        assert all(photos)
        hashes = _state(env)["hashes"]
        assert [hashes[u] for u in photos[:4]] == [_sha(_STEP[_url(i)]) for i in range(4)]
        assert photos[:1] == [p0] and photos[2] == p2 and photos[4] == hand
        assert _files(env) == _files_of(*photos)


# ── replace ─────────────────────────────────────────────────────────────────

class TestReplace:
    def _seed_three(self, env):
        p0, p1, hand = _new_uuids(3)
        _seed(env, [(p1, _STEP[_url(1)]), (p0, _STEP[_url(0)]), (hand, _jpeg_bytes(250))],
              {"epoch": 2, "ranks": {p1: 1, p0: 0}, "hashes": {}, "sources": {}})
        return p0, p1, hand

    def test_replace_empties_the_list_bumps_the_epoch_and_deletes_the_files(self, env, fake_fetch):
        # (d)
        self._seed_three(env)
        assert _usage(env) > _BASELINE_USAGE

        resp = _resync(env, "replace", photo_count=2)

        assert resp.status_code == 200, resp.text
        assert resp.json() == {"ok": True}
        assert _photos(env) == []
        assert _state(env) == {"epoch": 3, "ranks": {}, "hashes": {}, "sources": {}}
        assert _files(env) == []
        assert _usage(env) == _BASELINE_USAGE
        with Session(env.engine) as sess:
            assert sess.get(DBMemory, env.memory_id) is not None   # the memory stays

    def test_a_download_queued_before_the_replace_is_dropped_and_later_ones_land(self, env, fake_fetch):
        # (d)
        self._seed_three(env)
        queued_epoch = _state(env)["epoch"]
        assert _resync(env, "replace", photo_count=2).status_code == 200

        mem_mod._download_photo_from_url(env.memory_id, _url(3), str(env.owner_id), None, 3, queued_epoch)
        assert _photos(env) == [] and _files(env) == []
        assert _usage(env) == _BASELINE_USAGE

        for i in (1, 0):
            _queue(env, i, rerank=False)
        p0, p1 = _photos(env)
        assert _state(env)["hashes"] == {p0: _sha(_STEP[_url(0)]), p1: _sha(_STEP[_url(1)])}

    def test_replace_with_no_photo_to_download_is_refused_and_deletes_nothing(self, env):
        # (d2)
        p0, p1, hand = self._seed_three(env)
        usage = _usage(env)

        resp = _resync(env, "replace", photo_count=0)

        assert resp.status_code == 409
        assert resp.json()["detail"] == "This step has no photos to download."
        assert _photos(env) == [p1, p0, hand]
        assert _state(env)["epoch"] == 2
        assert _files(env) == _files_of(p0, p1, hand)
        assert _usage(env) == usage

    def test_replace_without_a_photo_count_is_refused(self, env):
        self._seed_three(env)
        assert _resync(env, "replace").status_code == 422
        assert len(_photos(env)) == 3

    @pytest.mark.parametrize("extra", [0, 1])
    def test_replace_for_an_owner_at_or_over_their_storage_is_refused(self, env, monkeypatch, extra):
        # (d3)
        p0, p1, hand = self._seed_three(env)
        monkeypatch.setenv("BILLING_ENABLED", "1")
        monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
        monkeypatch.setenv("FREE_MAX_STORAGE_MB", "1")
        with Session(env.engine) as sess:
            row = sess.exec(select(UserUsage).where(UserUsage.user_info_id == env.owner_id)).one()
            row.storage_bytes = 1024 * 1024 + extra
            sess.add(row)
            sess.commit()

        resp = _resync(env, "replace", photo_count=2)

        assert resp.status_code == 402, resp.text
        body = resp.json()
        assert body["code"] == "quota_exceeded" and body["resource"] == "storage"
        assert _photos(env) == [p1, p0, hand]
        assert _files(env) == _files_of(p0, p1, hand)
        assert _usage(env) == 1024 * 1024 + extra

    def test_replace_for_an_owner_over_their_storage_proceeds_when_quotas_are_not_enforced(
            self, env, monkeypatch):
        # Review R2-1: billing on, quotas only counted, not enforced.
        self._seed_three(env)
        monkeypatch.setenv("BILLING_ENABLED", "1")
        monkeypatch.setenv("FREE_MAX_STORAGE_MB", "1")
        with Session(env.engine) as sess:
            row = sess.exec(select(UserUsage).where(UserUsage.user_info_id == env.owner_id)).one()
            row.storage_bytes += 5 * 1024 * 1024
            sess.add(row)
            sess.commit()

        resp = _resync(env, "replace", photo_count=2)

        assert resp.status_code == 200, resp.text
        assert _photos(env) == [] and _files(env) == []

    def test_an_upload_waiting_to_be_placed_is_still_placed_after_a_replace(self, env):
        # (d4) Its files are written and counted, not yet listed: replace
        # deletes the listed photos' files only, no sweep of the directory.
        p0, p1, hand = self._seed_three(env)
        waiting = str(uuid_lib.uuid4())
        mem_mod._save_photo_files(str(env.owner_id), env.memory_id, waiting, _jpeg_bytes(200))
        usage = _usage(env)
        listed_bytes = sum(p.stat().st_size for u in (p0, p1, hand) for p in _folder(env).glob(f"{u}*"))

        assert _resync(env, "replace", photo_count=2).status_code == 200
        assert mem_mod._write_memory_photo(env.memory_id, waiting, owner_dir=str(env.owner_id))

        assert _photos(env) == [waiting]
        assert _files(env) == _files_of(waiting)
        assert _usage(env) == usage - listed_bytes

    def test_a_non_owner_editor_may_not_replace(self, env):
        # (e)
        p0, p1, hand = self._seed_three(env)
        env.act_as(env.editor_id)

        resp = _resync(env, "replace", photo_count=2)

        assert resp.status_code == 403
        assert _photos(env) == [p1, p0, hand]
        assert _files(env) == _files_of(p0, p1, hand)


# ── a memory with no step id ────────────────────────────────────────────────

@pytest.mark.parametrize("extra", [{"mode": "merge"}, {"mode": "replace", "photo_count": 2}])
def test_either_mode_on_a_memory_with_no_step_id_is_refused(env, extra):
    # (f)
    with Session(env.engine) as sess:
        row = sess.get(DBMemory, env.no_step_id)
        row.photos_json = json.dumps(["kept"])
        sess.add(row)
        sess.commit()

    resp = _resync(env, memory_id=env.no_step_id, **extra)

    assert resp.status_code == 409
    assert _photos(env, env.no_step_id) == ["kept"]
