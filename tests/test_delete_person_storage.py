"""Deleting a person, or their avatar, gives the avatar's bytes back (#767).

The avatar's files used to be unlinked, and the storage counter updated in a
second session, while the request's own transaction still held SQLite's write
lock (after flushing the encounter deletes). The counter update then waited
for the busy timeout and was lost. The in-memory test engines share one
connection and hide this; a file-backed database shows it.
"""
from __future__ import annotations

import time
import uuid as uuid_lib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, select

import api.people as people_mod
import models.db as db_module
from api.deps import get_current_user
from api.people import router as people_router
from models.billing import UserUsage
from models.project_db import (DBEncounter, DBPerson, DBProject,
                               DBProjectItem)
from models.user import UserInfo

FULL = b"\xff\xd8full-size-avatar" * 50
THUMB = b"\xff\xd8thumb" * 10
START = 100_000


@pytest.fixture
def env(monkeypatch, tmp_path):
    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'people.db').as_posix()}")
    db_module._configure_sqlite(engine)

    # Production waits 30 s on a held lock; fail fast here instead.
    @event.listens_for(engine, "connect")
    def _short_busy_timeout(dbapi_conn, _record):
        dbapi_conn.execute("PRAGMA busy_timeout=1000")

    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)
    data_dir = tmp_path / "data"
    monkeypatch.setattr(people_mod, "_DATA_DIR", str(data_dir))

    with Session(engine) as sess:
        owner = UserInfo(display_name="owner", email="owner@e.com")
        sess.add(owner); sess.commit(); sess.refresh(owner)
        proj = DBProject(user_info_id=owner.id, name="Trip")
        sess.add(proj); sess.commit(); sess.refresh(proj)
        name = str(uuid_lib.uuid4())
        person = DBPerson(project_id=proj.id, name="Alice", avatar_photo=name)
        sess.add(person); sess.commit(); sess.refresh(person)
        enc = DBEncounter(project_id=proj.id, person_id=person.id, date="2024-06-01")
        sess.add(enc); sess.commit(); sess.refresh(enc)
        sess.add(DBProjectItem(project_id=proj.id, position=0,
                               item_type="encounter", encounter_id=enc.id))
        sess.add(UserUsage(user_info_id=owner.id, storage_bytes=START))
        sess.commit()
        ids = {"owner": owner.id, "person": person.id, "name": name}

    folder = data_dir / "users" / str(ids["owner"]) / "people" / str(ids["person"])
    folder.mkdir(parents=True)
    (folder / f"{name}.jpg").write_bytes(FULL)
    (folder / f"{name}_thumb.jpg").write_bytes(THUMB)

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": str(ids["owner"]), "email": "owner@e.com"}
    app.include_router(people_router)
    try:
        yield TestClient(app), engine, ids, folder
    finally:
        engine.dispose()


def _usage(engine, uid) -> int:
    with Session(engine) as sess:
        return sess.exec(select(UserUsage.storage_bytes)
                         .where(UserUsage.user_info_id == uid)).one()


@pytest.mark.parametrize("path", ["", "/avatar"], ids=["person", "avatar"])
def test_delete_gives_the_avatar_bytes_back_without_waiting(env, path):
    client, engine, ids, folder = env
    started = time.monotonic()
    r = client.delete(f"/api/people/{ids['person']}{path}")
    elapsed = time.monotonic() - started

    assert r.status_code == 204, r.text
    assert not any(folder.iterdir())
    assert _usage(engine, ids["owner"]) == START - len(FULL) - len(THUMB)
    assert elapsed < 1.0, f"the request waited {elapsed:.1f} s on a lock"
