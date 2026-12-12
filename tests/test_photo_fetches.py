"""Background photo fetches are recorded and reported (#716, Decisions 3, 4).

``POST /api/memories/{id}/photos/from-url`` writes a ``photo_fetch`` row for
(memory, URL) — ``queued``, replacing whatever that URL had — and the
background download finishes it: deleted when the photo is stored, is a
duplicate or fails, ``left_out`` with the photo's size when storage refuses
it. A refusal by the route itself is recorded as ``left_out`` too, and the 402
does not undo it. ``GET /api/projects/{trip_id}/photo-fetches`` reports the
trip's ``pending`` and ``left_out``, per memory as well, and the plan refusal
that still applies as ``quota``.

The real app on a file-backed SQLite (several tests run downloads on threads).
The route's background download is replaced by a recorder; a test runs the
real one with the recorded arguments, fetching from a fake.

Free is 1 trip and 1 MB here.
"""
from __future__ import annotations

import io
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session, SQLModel, select

import api.journal as journal_mod
import api.memories as mem_mod
import api.project_shared as project_shared_mod
import api.router as router_mod
import models.db as db_module
import src.admin.storage as storage_mod
import src.auth.account_deletion as deletion_mod
from api.deps import get_current_user
from api.router import app
from models.billing import UserUsage
from models.project_db import DBMemory, DBPhotoFetch, DBProject, DBProjectMember
from models.user import UserInfo
from src.auth.account_deletion import delete_user_and_data
from src.utils import photo_fetches
from src.utils.photo_store import prepare_photo

_MB = 1024 * 1024
_LIMIT_BYTES = 1 * _MB
_STEP_ID = 716
_OWNER, _EDITOR, _VIEWER, _STRANGER = 1, 2, 3, 4


def _jpeg(shade: int = 10) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), (shade, 120, 200)).save(buf, "JPEG")
    return buf.getvalue()


# ── Fixture ───────────────────────────────────────────────────────────────────

@pytest.fixture
def env(monkeypatch, tmp_path):
    """User 1 owns "Trip 1" with two memories (the first imported from a
    Polarsteps step); user 2 is an editor of it, user 3 a viewer, user 4 a
    stranger. Quotas are enforced; storage starts empty.

    ``env.post(url)`` posts a fetch for the first memory; the download it
    queues lands in ``env.queued``, and ``env.run(i)`` runs the real one with
    those arguments. ``env.photos[url]`` is what the fake fetch answers; an
    absent URL fails to download.
    """
    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    for mod in (mem_mod, journal_mod, project_shared_mod, storage_mod):
        monkeypatch.setattr(mod, "_DATA_DIR", str(tmp_path))
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "TRIAL_PLAN", "TRIAL_DAYS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("FREE_MAX_PROJECTS", "1")
    monkeypatch.setenv("FREE_MAX_STORAGE_MB", "1")
    monkeypatch.setenv("FREE_MAX_TRIP_DAYS", "100")
    monkeypatch.setenv("BILLING_ENABLED", "1")
    monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
    # Account deletion must never call out.
    monkeypatch.setattr(deletion_mod, "deauthorize_strava", lambda *a, **k: False)
    monkeypatch.setattr(deletion_mod.apple, "revoke", lambda *a, **k: False)
    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        for uid, name in ((_OWNER, "Owner"), (_EDITOR, "Mate"), (_VIEWER, "Viewer"),
                          (_STRANGER, "Stranger")):
            sess.add(UserInfo(id=uid, email=f"u{uid}@example.com", display_name=name))
        sess.add(DBProject(id=1, user_info_id=_OWNER, name="Trip 1"))
        sess.commit()
        sess.add(DBProjectMember(project_id=1, user_info_id=_EDITOR, role="editor",
                                 invited_by=_OWNER))
        sess.add(DBProjectMember(project_id=1, user_info_id=_VIEWER, role="viewer",
                                 invited_by=_OWNER))
        first = DBMemory(project_id=1, date="2026-06-01", geo_mode="custom",
                         photos_json="[]", polarsteps_step_id=_STEP_ID)
        second = DBMemory(project_id=1, date="2026-06-02", geo_mode="custom", photos_json="[]")
        sess.add_all([first, second])
        sess.add(UserUsage(user_info_id=_OWNER, storage_bytes=0))
        sess.commit()
        memory, other_memory = first.id, second.id
        trip_id = sess.get(DBProject, 1).public_id

    real_download = mem_mod._download_photo_from_url
    queued: list = []
    monkeypatch.setattr(mem_mod, "_download_photo_from_url",
                        lambda *a, **k: queued.append((a, k)))
    photos: dict = {}

    def fetch(url, **kwargs):
        if url not in photos:
            raise OSError("unreachable")
        return photos[url]

    monkeypatch.setattr(mem_mod, "fetch_bytes", fetch)

    current = {"uid": str(_OWNER)}
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": current["uid"], "email": "x@example.com"}
    client = TestClient(app)

    def act_as(uid: int):
        current["uid"] = str(uid)

    def post(url, memory_id=None):
        return client.post(f"/api/memories/{memory_id or memory}/photos/from-url",
                           json={"url": url})

    def run(i):
        args, kwargs = queued[i]
        real_download(*args, **kwargs)

    def summary(uid=_OWNER):
        act_as(uid)
        try:
            resp = client.get(f"/api/projects/{trip_id}/photo-fetches")
        finally:
            act_as(_OWNER)
        assert resp.status_code == 200, resp.text
        return resp.json()

    try:
        yield SimpleNamespace(client=client, engine=engine, memory=memory,
                              other_memory=other_memory, trip_id=trip_id, queued=queued,
                              photos=photos, act_as=act_as, post=post, run=run,
                              summary=summary)
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _set_usage(engine, used: int):
    with Session(engine) as sess:
        row = sess.exec(select(UserUsage).where(UserUsage.user_info_id == _OWNER)).one()
        row.storage_bytes = used
        sess.add(row)
        sess.commit()


def _usage(engine) -> int:
    with Session(engine) as sess:
        return sess.exec(select(UserUsage).where(UserUsage.user_info_id == _OWNER)).one().storage_bytes


def _second_trip(engine):
    """One trip past the Free limit."""
    with Session(engine) as sess:
        sess.add(DBProject(id=2, user_info_id=_OWNER, name="Trip 2"))
        sess.commit()


def _drop_second_trip(engine):
    with Session(engine) as sess:
        sess.delete(sess.get(DBProject, 2))
        sess.commit()


def _rows(engine) -> list:
    with Session(engine) as sess:
        return sess.exec(select(DBPhotoFetch).order_by(DBPhotoFetch.id)).all()


def _fetch_id(env, i) -> int:
    args, kwargs = env.queued[i]
    return kwargs.get("fetch_id", args[7] if len(args) > 7 else None)


def _counts(s) -> tuple:
    return s["pending"], s["left_out"]


def _full_but_one_byte(env):
    """The owner's storage has room for one byte, not for a photo."""
    _set_usage(env.engine, _LIMIT_BYTES - 1)


# ── What a fetch leaves ───────────────────────────────────────────────────────

def test_a_queued_fetch_is_pending(env):
    assert env.post("http://ps/0.jpg").status_code == 202

    s = env.summary()

    assert _counts(s) == (1, 0)
    assert s["memories"] == {str(env.memory): {"pending": 1, "left_out": 0}}
    assert "quota" not in s


def test_a_stored_photo_leaves_no_record(env):
    env.photos["http://ps/0.jpg"] = _jpeg()
    env.post("http://ps/0.jpg")

    env.run(0)

    assert _rows(env.engine) == []
    assert env.summary() == {"pending": 0, "left_out": 0, "memories": {}}
    with Session(env.engine) as sess:
        assert sess.get(DBMemory, env.memory).photos_json != "[]"


def test_a_duplicate_leaves_no_record(env):
    env.photos["http://ps/0.jpg"] = env.photos["http://ps/copy.jpg"] = _jpeg()
    env.post("http://ps/0.jpg")
    env.run(0)
    env.post("http://ps/copy.jpg")

    env.run(1)

    assert _rows(env.engine) == []


def test_a_failed_download_leaves_no_record(env):
    env.post("http://ps/missing.jpg")

    env.run(0)

    assert _rows(env.engine) == []
    assert _counts(env.summary()) == (0, 0)


def test_the_download_still_works_without_a_record(env):
    env.photos["http://ps/0.jpg"] = _jpeg()
    env.post("http://ps/0.jpg")
    args, _ = env.queued[0]

    mem_mod._download_photo_from_url(*args[:7])  # as an older caller: no row id

    assert len(_rows(env.engine)) == 1  # the route's row, untouched


# ── Left out for storage, in the background ───────────────────────────────────

@pytest.mark.parametrize("asker", [_OWNER, _EDITOR], ids=["owner", "companion"])
def test_a_storage_refusal_in_the_background_is_left_out_with_the_402_it_would_have_had(
        env, asker):
    raw = _jpeg()
    env.photos["http://ps/0.jpg"] = raw
    _full_but_one_byte(env)
    env.act_as(asker)
    assert env.post("http://ps/0.jpg").status_code == 202
    env.act_as(_OWNER)

    env.run(0)

    stored = len(prepare_photo(raw))
    (row,) = _rows(env.engine)
    assert (row.status, row.bytes, row.account_id) == ("left_out", stored, _OWNER)
    s = env.summary(asker)
    assert _counts(s) == (0, 1)
    assert s["memories"] == {str(env.memory): {"pending": 0, "left_out": 1}}
    quota = s["quota"]
    assert quota["resource"] == "storage"
    assert quota["needed"] == _LIMIT_BYTES - 1 + stored
    assert quota["account_id"] == _OWNER
    # What a 402 for that photo carries.
    env.act_as(asker)
    upload = env.client.post(f"/api/memories/{env.memory}/photos",
                             files={"file": ("p.jpg", raw, "image/jpeg")})
    env.act_as(_OWNER)
    assert upload.status_code == 402, upload.text
    refusal = upload.json()
    refusal.pop("request_id", None)
    assert quota == refusal


def test_three_concurrent_refused_fetches_for_one_memory_are_three(env):
    _full_but_one_byte(env)
    for i in range(3):
        env.photos[f"http://ps/{i}.jpg"] = _jpeg(shade=40 * i)
        env.post(f"http://ps/{i}.jpg")
    errors = []

    def run(i):
        try:
            env.run(i)
        except Exception as exc:  # noqa: BLE001 — reported below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert _counts(env.summary()) == (0, 3)
    assert [r.status for r in _rows(env.engine)] == ["left_out"] * 3


def test_the_same_url_refused_again_is_still_one(env):
    _full_but_one_byte(env)
    env.photos["http://ps/0.jpg"] = _jpeg()
    env.post("http://ps/0.jpg")
    env.run(0)

    env.post("http://ps/0.jpg")
    assert _counts(env.summary()) == (1, 0)  # replaced: running again
    env.run(1)

    assert _counts(env.summary()) == (0, 1)
    assert len(_rows(env.engine)) == 1


def test_a_resync_leaves_the_records_alone(env):
    """A re-sync refused by the over-plan check, and one after which no photo
    is posted again, leave what was left out in place."""
    _full_but_one_byte(env)
    env.photos["http://ps/0.jpg"] = _jpeg()
    env.post("http://ps/0.jpg")
    env.run(0)
    before = [(r.id, r.status, r.bytes) for r in _rows(env.engine)]

    _second_trip(env.engine)
    refused = env.client.post(f"/api/memories/{env.memory}/photos/resync", json={"mode": "merge"})
    assert refused.status_code == 402, refused.text
    assert [(r.id, r.status, r.bytes) for r in _rows(env.engine)] == before

    _drop_second_trip(env.engine)
    ok = env.client.post(f"/api/memories/{env.memory}/photos/resync", json={"mode": "merge"})
    assert ok.status_code == 200, ok.text
    assert [(r.id, r.status, r.bytes) for r in _rows(env.engine)] == before
    assert _counts(env.summary()) == (0, 1)


def test_a_repost_that_is_stored_removes_the_record(env):
    _full_but_one_byte(env)
    env.photos["http://ps/0.jpg"] = _jpeg()
    env.post("http://ps/0.jpg")
    env.run(0)
    _set_usage(env.engine, 0)

    env.post("http://ps/0.jpg")
    env.run(1)

    assert _rows(env.engine) == []
    assert _counts(env.summary()) == (0, 0)


# ── A left-out photo posted again (review U2R1-1) ─────────────────────────────

def _left_out_once(env, url="http://ps/0.jpg"):
    """*url*'s photo refused for storage in the background; returns its size."""
    _full_but_one_byte(env)
    env.photos[url] = raw = _jpeg()
    env.post(url)
    env.run(len(env.queued) - 1)
    return len(prepare_photo(raw))


def test_a_fresh_retry_is_pending_and_keeps_the_size(env):
    stored = _left_out_once(env)

    env.post("http://ps/0.jpg")

    (row,) = _rows(env.engine)
    assert (row.status, row.bytes) == ("retrying", stored)
    s = env.summary()
    assert _counts(s) == (1, 0)
    assert s["memories"] == {str(env.memory): {"pending": 1, "left_out": 0}}
    assert "quota" not in s


def test_a_retry_whose_download_fails_is_still_left_out(env):
    stored = _left_out_once(env)
    env.post("http://ps/0.jpg")
    del env.photos["http://ps/0.jpg"]  # the CDN fails this time

    env.run(1)

    (row,) = _rows(env.engine)
    assert (row.status, row.bytes) == ("left_out", stored)
    s = env.summary()
    assert _counts(s) == (0, 1)
    assert s["quota"]["resource"] == "storage"
    assert s["quota"]["needed"] == _LIMIT_BYTES - 1 + stored


def test_a_retry_that_never_finishes_reads_as_left_out_and_outlives_the_daily_sweep(env):
    stored = _left_out_once(env)
    env.post("http://ps/0.jpg")  # and the API restarts: the task never runs
    now = time.time()

    with Session(env.engine) as sess:
        s = photo_fetches.summary(sess, 1, now=now + 2 * 3600)
    assert _counts(s) == (0, 1)
    assert s["quota"]["needed"] == _LIMIT_BYTES - 1 + stored

    assert photo_fetches.sweep(now=now + 25 * 3600) == 0
    assert [r.status for r in _rows(env.engine)] == ["retrying"]
    # It expires like a left-out row, after thirty days.
    with Session(env.engine) as sess:
        assert _counts(photo_fetches.summary(sess, 1, now=now + 31 * 86400)) == (0, 0)
    assert photo_fetches.sweep(now=now + 31 * 86400) == 1


def test_a_retry_that_is_stored_leaves_no_record(env):
    _left_out_once(env)
    env.post("http://ps/0.jpg")
    _set_usage(env.engine, 0)

    env.run(1)

    assert _rows(env.engine) == []
    assert _counts(env.summary()) == (0, 0)


def test_a_retry_refused_again_is_left_out_with_the_new_size(env):
    old_size = _left_out_once(env)
    env.photos["http://ps/0.jpg"] = bigger = _jpeg_of_size(80)
    new_size = len(prepare_photo(bigger))
    assert new_size != old_size
    env.post("http://ps/0.jpg")

    env.run(1)

    (row,) = _rows(env.engine)
    assert (row.status, row.bytes) == ("left_out", new_size)
    assert _counts(env.summary()) == (0, 1)


def test_a_refusal_at_the_door_keeps_the_known_size(env):
    stored = _left_out_once(env)
    _second_trip(env.engine)

    assert env.post("http://ps/0.jpg").status_code == 402

    (row,) = _rows(env.engine)
    assert (row.status, row.bytes) == ("left_out", stored)


def test_urls_differing_only_in_query_string_are_two_rows(env):
    """The key is the URL as posted: two photos whose URLs differ only in the
    query string never share a record."""
    env.post("http://ps/0.jpg?id=1")
    env.post("http://ps/0.jpg?id=2")

    assert len(_rows(env.engine)) == 2
    s = env.summary()
    assert _counts(s) == (2, 0)
    assert s["memories"] == {str(env.memory): {"pending": 2, "left_out": 0}}


def _jpeg_of_size(side: int) -> bytes:
    """A noisy JPEG, larger than ``_jpeg()``'s."""
    import random
    rnd = random.Random(side)
    img = Image.new("RGB", (side, side))
    img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
                 for _ in range(side * side)])
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    return buf.getvalue()


@pytest.mark.parametrize("old_outcome", ["refused", "stored"])
def test_an_old_task_whose_row_was_replaced_changes_nothing(env, old_outcome):
    """Also when that row was the only one in the table: the replacement must
    not get its id back. The new task's refusal is still recorded."""
    _full_but_one_byte(env)
    env.photos["http://ps/0.jpg"] = _jpeg()
    env.post("http://ps/0.jpg")
    env.post("http://ps/0.jpg")
    old_id, new_id = _fetch_id(env, 0), _fetch_id(env, 1)
    assert old_id != new_id
    assert [r.id for r in _rows(env.engine)] == [new_id]
    if old_outcome == "stored":
        _set_usage(env.engine, 0)

    env.run(0)

    assert [(r.id, r.status) for r in _rows(env.engine)] == [(new_id, "queued")]
    assert _counts(env.summary()) == (1, 0)

    if old_outcome == "stored":
        _full_but_one_byte(env)
        env.photos["http://ps/0.jpg"] = _jpeg(shade=200)  # a new photo at that URL
    env.run(1)

    assert [(r.id, r.status) for r in _rows(env.engine)] == [(new_id, "left_out")]
    assert _counts(env.summary()) == (0, 1)


# ── Refused at the door ───────────────────────────────────────────────────────

def test_an_over_plan_account_is_refused_and_the_photo_is_left_out(env):
    _second_trip(env.engine)

    r = env.post("http://ps/0.jpg")

    assert r.status_code == 402, r.text
    assert r.json()["resource"] == "projects"
    assert env.queued == []
    (row,) = _rows(env.engine)
    assert (row.status, row.bytes, row.account_id) == ("left_out", None, _OWNER)
    s = env.summary()
    assert _counts(s) == (0, 1)
    refusal = r.json()
    refusal.pop("request_id", None)
    assert s["quota"] == refusal


def test_quota_goes_once_there_is_room_and_left_out_stays(env):
    _full_but_one_byte(env)
    env.photos["http://ps/big.jpg"] = big = _jpeg()
    env.photos["http://ps/small.jpg"] = small = _jpeg(shade=90)
    env.post("http://ps/big.jpg")
    env.post("http://ps/small.jpg")
    env.run(0)
    env.run(1)
    largest = max(len(prepare_photo(big)), len(prepare_photo(small)))

    # Room for the smaller one only: still refused, for the largest.
    _set_usage(env.engine, _LIMIT_BYTES - largest + 1)
    s = env.summary()
    assert s["quota"]["needed"] == _LIMIT_BYTES + 1

    _set_usage(env.engine, _LIMIT_BYTES - largest)
    s = env.summary()
    assert _counts(s) == (0, 2)
    assert "quota" not in s


def test_with_no_size_recorded_one_byte_of_room_is_enough(env):
    _second_trip(env.engine)
    env.post("http://ps/0.jpg")
    _drop_second_trip(env.engine)
    _set_usage(env.engine, _LIMIT_BYTES)

    assert env.summary()["quota"]["resource"] == "storage"
    assert env.summary()["quota"]["needed"] == _LIMIT_BYTES + 1

    _set_usage(env.engine, _LIMIT_BYTES - 1)
    s = env.summary()
    assert _counts(s) == (0, 1)
    assert "quota" not in s


# ── Expiry and the sweep ──────────────────────────────────────────────────────

def test_old_records_are_not_counted_and_the_sweep_removes_them(env):
    now = time.time()
    hour, day = 3600, 86400
    ages = {  # url: (status, age, counted, swept)
        "q-fresh": ("queued", 60, True, False),
        "q-2h": ("queued", 2 * hour, False, False),
        "q-25h": ("queued", 25 * hour, False, True),
        "l-29d": ("left_out", 29 * day, True, False),
        "l-31d": ("left_out", 31 * day, False, True),
    }
    with Session(env.engine) as sess:
        for url, (status, age, _, _) in ages.items():
            sess.add(DBPhotoFetch(project_id=1, memory_id=env.memory, account_id=_OWNER,
                                  url_hash=photo_fetches.url_hash(url), status=status,
                                  created_at=now - age))
        sess.commit()

    assert _counts(env.summary()) == (1, 1)

    assert photo_fetches.sweep(now=now) == 2
    left = {r.url_hash for r in _rows(env.engine)}
    assert left == {photo_fetches.url_hash(u) for u, v in ages.items() if not v[3]}


def test_the_from_url_routes_run_in_the_thread_pool():
    """#729: they read and write the database and await nothing. As
    coroutines they did so on the event loop, where a write waiting for
    SQLite's lock stalled every other request. FastAPI sends a plain function
    to the thread pool."""
    import inspect

    for mod in (mem_mod, journal_mod):
        assert not inspect.iscoroutinefunction(mod.queue_photo_from_url), mod.__name__


def test_a_from_url_post_waiting_for_the_write_lock_leaves_the_event_loop_free(env):
    """While another connection holds SQLite's write lock the post waits —
    in its own thread. The event loop still runs."""
    import asyncio

    import anyio
    import httpx

    blocker = sqlite3.connect(env.engine.url.database, isolation_level=None,
                              check_same_thread=False)
    blocker.execute("BEGIN IMMEDIATE")
    released = threading.Event()

    def release_later():
        released.wait(5)
        blocker.execute("ROLLBACK")
        blocker.close()

    async def run():
        ticks = 0
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            post = asyncio.ensure_future(c.post(
                f"/api/memories/{env.memory}/photos/from-url",
                json={"url": "http://ps/0.jpg"}))
            # The loop keeps turning while the post waits for the lock.
            for _ in range(20):
                await asyncio.sleep(0.01)
                ticks += 1
            assert not post.done()
            released.set()
            resp = await post
        return ticks, resp.status_code

    t = threading.Thread(target=release_later)
    t.start()
    try:
        ticks, status = anyio.run(run)
    finally:
        released.set()
        t.join()
    assert ticks == 20
    assert status == 202


def test_the_api_schedules_the_sweep_daily(monkeypatch):
    jobs = {}

    class _Scheduler:
        def add_job(self, func, trigger, **kwargs):
            jobs[kwargs["id"]] = (func, trigger, kwargs)
        def add_listener(self, *a, **k): pass
        def start(self): pass
        def shutdown(self, *a, **k): pass

    monkeypatch.setattr(router_mod, "_IS_API_PROCESS", True)
    monkeypatch.setattr(router_mod.alembic_command, "upgrade", lambda *a, **k: None)
    monkeypatch.setattr(router_mod, "_check_schema_contract", lambda: None)
    monkeypatch.setattr(router_mod, "seed_admin", lambda: None)
    monkeypatch.setattr(router_mod, "sweep_orphaned_jobs", lambda: 0)
    monkeypatch.setattr(router_mod, "sweep_orphaned_poster_jobs", lambda: 0)
    monkeypatch.setattr(router_mod, "move_companion_avatars", lambda: None)
    monkeypatch.setattr(router_mod, "_scheduler", _Scheduler())

    with TestClient(router_mod.app):
        pass
    func, trigger, kwargs = jobs["photo_fetch_sweep"]
    assert func is photo_fetches.sweep and trigger == "cron"
    assert set(kwargs) - {"id", "replace_existing"} == {"hour", "minute"}


# ── Deletion ──────────────────────────────────────────────────────────────────

def test_deleting_the_memory_removes_its_records(env):
    env.post("http://ps/0.jpg")
    env.post("http://ps/1.jpg", memory_id=env.other_memory)

    assert env.client.delete(f"/api/memories/{env.memory}").status_code == 204

    assert [r.memory_id for r in _rows(env.engine)] == [env.other_memory]
    env.run(0)  # its task, still running, finds nothing to record
    assert [r.memory_id for r in _rows(env.engine)] == [env.other_memory]


def test_deleting_the_trip_removes_its_records(env):
    env.post("http://ps/0.jpg")
    env.post("http://ps/1.jpg", memory_id=env.other_memory)

    assert env.client.delete(f"/api/projects/{env.trip_id}").status_code == 204

    assert _rows(env.engine) == []


def test_deleting_the_account_removes_its_records(env):
    env.post("http://ps/0.jpg")
    with Session(env.engine) as sess:
        sess.add(DBProject(id=5, user_info_id=_EDITOR, name="Mate's trip"))
        sess.commit()
        theirs = DBMemory(project_id=5, date="2026-06-01", geo_mode="custom", photos_json="[]")
        sess.add(theirs)
        sess.commit()
        sess.add(DBPhotoFetch(project_id=5, memory_id=theirs.id, account_id=_EDITOR,
                              url_hash=photo_fetches.url_hash("x"), status="left_out"))
        sess.commit()

    with Session(env.engine) as sess:
        delete_user_and_data(sess, _OWNER)

    assert [r.account_id for r in _rows(env.engine)] == [_EDITOR]


# ── Who may read ──────────────────────────────────────────────────────────────

def test_a_viewer_can_read_the_summary(env):
    env.post("http://ps/0.jpg")

    assert _counts(env.summary(_VIEWER)) == (1, 0)


def test_a_stranger_gets_what_reading_the_trip_gives(env):
    env.post("http://ps/0.jpg")
    env.act_as(_STRANGER)

    trip = env.client.get(f"/api/projects/{env.trip_id}")
    fetches = env.client.get(f"/api/projects/{env.trip_id}/photo-fetches")

    assert trip.status_code == 404
    assert (fetches.status_code, fetches.json()["detail"]) == (
        trip.status_code, trip.json()["detail"])


def test_the_summary_is_not_cached(env):
    r = env.client.get(f"/api/projects/{env.trip_id}/photo-fetches")

    assert r.headers["cache-control"] == "no-store"


# ── Migration ─────────────────────────────────────────────────────────────────

_PREV_REV = "d3f7b2a9c541"  # down_revision of d2a7c4e9b815


def test_the_migration_upgrades_downgrades_and_upgrades_again_with_data(tmp_path, monkeypatch):
    db_path = tmp_path / "migrate.db"
    url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)

    def tables(conn):
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    command.upgrade(cfg, "head")
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO userinfo (id, google_sub, display_name, email, avatar_url, "
            "auth_provider, is_admin, email_verified, created_at, encryption_enabled) "
            "VALUES (1, '', 'a', 'a@x.io', '', 'local', 0, 0, 0, 0)")
        conn.execute("INSERT INTO photo_fetch (project_id, memory_id, account_id, url_hash, "
                     "status, bytes, created_at) VALUES (1, 1, 1, 'h', 'left_out', 10, 0)")
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='photo_fetch'").fetchone()[0]
        assert "AUTOINCREMENT" in sql

    command.downgrade(cfg, _PREV_REV)
    with closing(sqlite3.connect(db_path)) as conn:
        assert "photo_fetch" not in tables(conn)
        assert conn.execute("SELECT count(*) FROM userinfo").fetchone()[0] == 1

    command.upgrade(cfg, "head")
    with closing(sqlite3.connect(db_path)) as conn, conn:
        assert "photo_fetch" in tables(conn)
        assert conn.execute("SELECT count(*) FROM photo_fetch").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM userinfo").fetchone()[0] == 1
        conn.execute("INSERT INTO photo_fetch (project_id, memory_id, account_id, url_hash, "
                      "status, created_at) VALUES (1, 1, 1, 'h', 'queued', 0)")
