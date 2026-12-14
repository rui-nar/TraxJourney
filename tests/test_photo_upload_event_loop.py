"""The photo upload routes touch the database only in the thread pool (#759).

The upload, replace and avatar routes alike.

``POST /api/memories/{id}/photos`` and ``POST /api/journal/{id}/photos`` are
coroutines: they await the upload. Their access check, plan check and
photo-list write ran on the event loop, so a write waiting for SQLite's lock
stalled every other request to the API. The from-url routes had the same
defect (#729) and became plain functions; these two cannot, so their database
work goes to the thread pool instead.

Every SQL statement the app runs during an upload is checked for the thread
it runs on: none may run on the event loop's.
"""
from __future__ import annotations

import asyncio
import io
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import event
from sqlmodel import Session, SQLModel

import api.journal as journal_mod
import api.memories as mem_mod
import api.people as people_mod
import api.project_shared as project_shared_mod
import models.db as db_module
import src.admin.storage as storage_mod
from api.deps import get_current_user
from api.router import app
from models.project_db import DBJournalEntry, DBMemory, DBPerson, DBProject
from models.user import UserInfo


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), (10, 120, 200)).save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def env(monkeypatch, tmp_path):
    """One owner, one trip with a memory and a journal entry, a file-backed
    DB; ``on_loop`` collects the statements run on an event loop's thread."""
    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    for mod in (mem_mod, journal_mod, people_mod, project_shared_mod, storage_mod):
        monkeypatch.setattr(mod, "_DATA_DIR", str(tmp_path))
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        sess.add(UserInfo(id=1, email="o@example.com", display_name="Owner"))
        sess.add(DBProject(id=1, user_info_id=1, name="Trip"))
        sess.commit()
        mem = DBMemory(project_id=1, date="2026-06-01", geo_mode="custom", photos_json="[]")
        jnl = DBJournalEntry(project_id=1, date="2026-06-01", geo_mode="custom",
                             photos_json="[]")
        person = DBPerson(project_id=1, name="Ana")
        sess.add_all([mem, jnl, person])
        sess.commit()
        ids = {"memories": mem.id, "journal": jnl.id, "people": person.id}

    on_loop: list[str] = []

    def _record(conn, cursor, statement, *args):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return  # a worker thread: where the database belongs
        on_loop.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    app.dependency_overrides[get_current_user] = lambda: {"sub": "1"}
    try:
        yield engine, ids, on_loop
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


@pytest.mark.parametrize("kind", ["memories", "journal"])
def test_an_upload_runs_no_statement_on_the_event_loop(env, kind):
    _engine, ids, on_loop = env
    client = TestClient(app)

    r = client.post(f"/api/{kind}/{ids[kind]}/photos",
                    files={"file": ("p.jpg", _jpeg(), "image/jpeg")})

    assert r.status_code == 201, r.text
    assert on_loop == []


@pytest.mark.parametrize("kind", ["memories", "journal"])
def test_a_photo_replace_runs_no_statement_on_the_event_loop(env, kind):
    _engine, ids, on_loop = env
    client = TestClient(app)
    r = client.post(f"/api/{kind}/{ids[kind]}/photos",
                    files={"file": ("p.jpg", _jpeg(), "image/jpeg")})
    assert r.status_code == 201, r.text
    on_loop.clear()

    r = client.put(f"/api/{kind}/{ids[kind]}/photos/{r.json()['uuid']}/replace",
                   files={"file": ("p.jpg", _jpeg(), "image/jpeg")})

    assert r.status_code == 200, r.text
    assert on_loop == []


def test_an_avatar_upload_runs_no_statement_on_the_event_loop(env):
    _engine, ids, on_loop = env
    client = TestClient(app)

    r = client.post(f"/api/people/{ids['people']}/avatar",
                    files={"file": ("p.jpg", _jpeg(), "image/jpeg")})

    assert r.status_code == 201, r.text
    assert on_loop == []


@pytest.mark.parametrize("kind", ["memories", "journal"])
def test_an_upload_waiting_for_the_write_lock_leaves_the_event_loop_free(
        env, kind, monkeypatch):
    """The photo-list write waits for the lock in its own thread; the event
    loop keeps turning. The files are saved first, untouched by the lock."""
    import anyio
    import httpx

    engine, ids, _on_loop = env
    module = mem_mod if kind == "memories" else journal_mod
    saved = threading.Event()
    real_save = module._save_photo_files

    def _save_then_signal(*args, **kwargs):
        result = real_save(*args, **kwargs)
        saved.set()
        # Still in the thread pool on old and new code alike: the write that
        # follows is the one that meets the lock.
        locked.wait(5)
        return result

    monkeypatch.setattr(module, "_save_photo_files", _save_then_signal)
    blocker = sqlite3.connect(engine.url.database, isolation_level=None,
                              check_same_thread=False)
    released = threading.Event()
    locked = threading.Event()

    def _hold_the_lock_after_the_save():
        saved.wait(5)
        blocker.execute("BEGIN IMMEDIATE")
        locked.set()
        released.wait(5)
        blocker.execute("ROLLBACK")
        blocker.close()

    async def run():
        ticks = 0
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            post = asyncio.ensure_future(c.post(
                f"/api/{kind}/{ids[kind]}/photos",
                files={"file": ("p.jpg", _jpeg(), "image/jpeg")}))
            while not locked.is_set():
                await asyncio.sleep(0.01)
            # The post now waits for the lock; the loop must keep turning.
            for _ in range(20):
                await asyncio.sleep(0.01)
                ticks += 1
            assert not post.done()
            released.set()
            resp = await post
        return ticks, resp.status_code

    # The lock is taken once the files are saved, so the save's own usage
    # write never meets it.
    t = threading.Thread(target=_hold_the_lock_after_the_save)
    t.start()
    try:
        ticks, status = anyio.run(run)
    finally:
        saved.set()
        released.set()
        t.join()
    assert ticks == 20
    assert status == 201
