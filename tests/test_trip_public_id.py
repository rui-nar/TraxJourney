"""Every trip has a permanent ``public_id``, ``trip_id`` on the wire (#681, U1).

Covers the column (random 32-hex, distinct, kept by a rename), the migration
that backfills trips created before it, ``resolve_trip``'s access semantics,
and the responses that hand out a trip: the list, create, rename, import and
invite accept carry ``trip_id``; ``/meta`` and ``GET /{trip_id}`` carry the
owner's ``owner_id``.
"""
from __future__ import annotations

import io
import json
import re
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

import api.project_shared as project_shared_mod
import models.db as db_module
import src.admin.storage as storage_mod
from api.deps import get_current_user
from api.project_access import resolve_trip
from models.project_db import DBProject, DBProjectMember
from models.user import UserInfo
from src.project.project_io import ProjectIO

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_PREV_REV = "c5a1e8d27f40"
_REV = "d7f2a4c9e1b6"


@pytest.fixture
def env(monkeypatch, tmp_path):
    """The real app, four accounts, a file-backed DB."""
    import api.router as router

    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(project_shared_mod, "_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(storage_mod, "_DATA_DIR", str(tmp_path))
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_PROJECTS", "FREE_MAX_STORAGE_MB"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        users = {n: UserInfo(display_name=n, email=f"{n}@e.com")
                 for n in ("owner", "editor", "viewer", "stranger")}
        for u in users.values():
            sess.add(u)
        sess.commit()
        ids = {n: u.id for n, u in users.items()}

    current = {"uid": ids["owner"]}
    router.app.dependency_overrides[get_current_user] = lambda: {"sub": str(current["uid"])}

    def act_as(who: str) -> None:
        current["uid"] = ids[who]

    try:
        yield TestClient(router.app, raise_server_exceptions=False), engine, ids, act_as
    finally:
        router.app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _create(client, name: str) -> dict:
    r = client.post("/api/projects/", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


def _row(engine, uid: int, name: str) -> DBProject:
    with Session(engine) as sess:
        return sess.exec(select(DBProject).where(
            DBProject.user_info_id == uid, DBProject.name == name)).one()


def _add_member(engine, project_id: int, uid: int, role: str, invited_by: int) -> None:
    with Session(engine) as sess:
        sess.add(DBProjectMember(project_id=project_id, user_info_id=uid, role=role,
                                 invited_by=invited_by))
        sess.commit()


def _traxj() -> bytes:
    return json.dumps({"version": 1, "name": "x", "items": [], "activities": []}).encode()


def _import(client, name: str, on_conflict: str | None = None):
    params = {"on_conflict": on_conflict} if on_conflict else {}
    return client.post(
        "/api/projects/import", params=params,
        files={"file": (f"{name}{ProjectIO.EXTENSION}", _traxj(), "application/json")})


def _import_zip(client, name: str, on_conflict: str | None = None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{name}{ProjectIO.EXTENSION}", _traxj())
    params = {"on_conflict": on_conflict} if on_conflict else {}
    return client.post(
        "/api/projects/import-zip", params=params,
        files={"file": (f"{name}.zip", buf.getvalue(), "application/zip")})


# ── The column ────────────────────────────────────────────────────────────────

def test_a_created_trip_has_a_32_hex_public_id(env):
    client, engine, ids, _ = env
    body = _create(client, "Alps")
    row = _row(engine, ids["owner"], "Alps")
    assert _HEX32.match(row.public_id)
    assert body["trip_id"] == row.public_id


def test_two_trips_get_different_ids(env):
    client, _, _, _ = env
    assert _create(client, "Alps")["trip_id"] != _create(client, "Coast")["trip_id"]


def test_a_rename_keeps_the_id(env):
    client, engine, ids, _ = env
    trip_id = _create(client, "Alps")["trip_id"]
    r = client.put(f"/api/projects/{trip_id}", json={"new_name": "Pyrenees"})
    assert r.status_code == 200, r.text
    assert r.json() == {"trip_id": trip_id, "name": "Pyrenees", "trip_start": None}
    assert _row(engine, ids["owner"], "Pyrenees").public_id == trip_id


def test_a_renamed_trip_still_answers_on_its_trip_id(env):
    """The project routes reach a renamed trip by the same id (U6); a
    stranger gets 404."""
    client, _, _, act_as = env
    trip_id = _create(client, "Alps")["trip_id"]
    assert client.put(f"/api/projects/{trip_id}",
                      json={"new_name": "Pyrenees"}).status_code == 200

    r = client.get(f"/api/projects/{trip_id}/meta")
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Pyrenees"
    act_as("stranger")
    assert client.get(f"/api/projects/{trip_id}/meta").status_code == 404


# ── The migration─────────────────────────────────────────────────────────────

@pytest.fixture
def migration_db(tmp_path, monkeypatch):
    db_path = tmp_path / "trip_public_id.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    cfg = Config(str(_PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    return cfg, db_path


def _insert_project(conn, pid: int, uid: int, name: str, public_id=None) -> None:
    cols = ("id, user_info_id, name, version, lock_version, filter_state_json,"
            " created_at, updated_at, track_color, track_width,"
            " alternating_track_colors, elevation_chart_show_line, color_by_type,"
            " type_styles_json")
    vals = ":id, :uid, :name, 1, 0, '{}', 0, 0, '#F97316', 2.5, 0, 1, 0, '{}'"
    params = {"id": pid, "uid": uid, "name": name}
    if public_id is not None or "public_id" in _columns(conn):
        cols += ", public_id"
        vals += ", :pid"
        params["pid"] = public_id
    conn.execute(f"INSERT INTO project ({cols}) VALUES ({vals})", params)
    conn.commit()


def _columns(conn) -> set[str]:
    return {r[1] for r in conn.execute("PRAGMA table_info(project)")}


def test_the_migration_backfills_existing_trips(migration_db):
    cfg, db_path = migration_db
    command.upgrade(cfg, _PREV_REV)
    with closing(sqlite3.connect(db_path)) as conn:
        assert "public_id" not in _columns(conn)
        _insert_project(conn, 1, 1, "Alps")
        _insert_project(conn, 2, 1, "Coast")
        _insert_project(conn, 3, 2, "Alps")

    command.upgrade(cfg, _REV)

    with closing(sqlite3.connect(db_path)) as conn:
        ids = dict(conn.execute("SELECT id, public_id FROM project").fetchall())
        assert set(ids) == {1, 2, 3}
        assert all(_HEX32.match(pid) for pid in ids.values())
        assert len(set(ids.values())) == 3
        # NOT NULL and unique from here on.
        with pytest.raises(sqlite3.IntegrityError):
            _insert_project(conn, 4, 1, "Null", public_id=None)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_project(conn, 5, 1, "Dup", public_id=ids[1])
        # The per-owner name rule survives the table rebuild (D8).
        with pytest.raises(sqlite3.IntegrityError):
            _insert_project(conn, 6, 1, "Alps", public_id="f" * 32)


def test_the_migration_downgrade_drops_the_column(migration_db):
    cfg, db_path = migration_db
    command.upgrade(cfg, _REV)
    command.downgrade(cfg, _PREV_REV)
    with closing(sqlite3.connect(db_path)) as conn:
        assert "public_id" not in _columns(conn)


# ── resolve_trip ──────────────────────────────────────────────────────────────

@pytest.fixture
def shared_trip(env):
    client, engine, ids, act_as = env
    trip_id = _create(client, "Alps")["trip_id"]
    project_id = _row(engine, ids["owner"], "Alps").id
    _add_member(engine, project_id, ids["editor"], "editor", ids["owner"])
    _add_member(engine, project_id, ids["viewer"], "viewer", ids["owner"])
    return env, trip_id, project_id


def _resolve(engine, uid: int, trip_id: str, **kw) -> DBProject:
    with Session(engine) as sess:
        return resolve_trip(sess, uid, trip_id, **kw)


def test_resolve_trip_finds_the_trip_for_its_owner_and_members(shared_trip):
    (_, engine, ids, _), trip_id, project_id = shared_trip
    assert _resolve(engine, ids["owner"], trip_id, min_role="owner").id == project_id
    assert _resolve(engine, ids["editor"], trip_id, min_role="editor").id == project_id
    assert _resolve(engine, ids["viewer"], trip_id).id == project_id


@pytest.mark.parametrize("who, trip_id", [
    ("stranger", None),                    # the trip exists, no access
    ("owner", "0" * 32),                   # well-formed, unknown
    ("owner", "Alps"),                     # the name is not an id
    ("owner", "not a trip id/../x"),       # malformed
    ("owner", ""),
])
def test_resolve_trip_404s_alike(shared_trip, who, trip_id):
    (_, engine, ids, _), real_id, _ = shared_trip
    with pytest.raises(HTTPException) as exc:
        _resolve(engine, ids[who], trip_id if trip_id is not None else real_id)
    assert exc.value.status_code == 404
    assert exc.value.detail == "Project not found"


@pytest.mark.parametrize("who, min_role", [
    ("viewer", "editor"),
    ("editor", "co-owner"),
    ("editor", "owner"),
])
def test_resolve_trip_403s_below_min_role(shared_trip, who, min_role):
    (_, engine, ids, _), trip_id, _ = shared_trip
    with pytest.raises(HTTPException) as exc:
        _resolve(engine, ids[who], trip_id, min_role=min_role)
    assert exc.value.status_code == 403


# ── Responses ─────────────────────────────────────────────────────────────────

def test_the_list_carries_trip_id_for_own_and_shared_trips(shared_trip):
    (client, _, _, act_as), trip_id, _ = shared_trip
    act_as("owner")
    own = client.get("/api/projects/").json()
    assert [(e["trip_id"], e["name"], e["role"]) for e in own] == [(trip_id, "Alps", "owner")]
    act_as("editor")
    shared = client.get("/api/projects/").json()
    assert [(e["trip_id"], e["name"], e["role"]) for e in shared] == [(trip_id, "Alps", "editor")]


def test_create_answers_with_trip_id(env):
    client, engine, ids, _ = env
    body = _create(client, "  Alps  ")
    assert body == {"trip_id": _row(engine, ids["owner"], "Alps").public_id,
                    "name": "Alps", "filename": f"Alps{ProjectIO.EXTENSION}"}


@pytest.mark.parametrize("do_import", [_import, _import_zip], ids=["traxj", "zip"])
def test_import_answers_with_trip_id(env, do_import):
    client, engine, ids, _ = env

    r = do_import(client, "Alps")
    assert r.status_code == 201, r.text
    created = r.json()
    assert created == {"trip_id": _row(engine, ids["owner"], "Alps").public_id,
                       "name": "Alps", "outcome": "created"}

    r = do_import(client, "Alps", on_conflict="copy")
    assert r.status_code == 201, r.text
    copied = r.json()
    assert copied["outcome"] == "copied"
    assert copied["trip_id"] == _row(engine, ids["owner"], copied["name"]).public_id
    assert copied["trip_id"] != created["trip_id"]

    # A replace keeps the trip, and so its id.
    r = do_import(client, "Alps", on_conflict="replace")
    assert r.status_code == 201, r.text
    assert r.json() == {"trip_id": created["trip_id"], "name": "Alps", "outcome": "replaced"}


def test_invite_accept_answers_with_trip_id(env):
    client, _, ids, act_as = env
    trip_id = _create(client, "Alps")["trip_id"]
    token = client.post(f"/api/projects/{trip_id}/members/invite").json()["token"]
    act_as("editor")
    r = client.post(f"/api/invites/{token}/accept")
    assert r.status_code == 200, r.text
    assert r.json() == {"trip_id": trip_id, "name": "Alps", "owner_id": ids["owner"]}


@pytest.mark.parametrize("path", ["/api/projects/{}/meta", "/api/projects/{}"])
@pytest.mark.parametrize("who", ["owner", "editor"])
def test_meta_and_details_carry_the_owners_id(shared_trip, path, who):
    (client, _, ids, act_as), trip_id, _ = shared_trip
    act_as(who)
    r = client.get(path.format(trip_id))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["owner_id"] == ids["owner"]
    assert body["caller_role"] == who
