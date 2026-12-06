"""API tests for travel-companion membership and invites (issue #106).

Covers the invite lifecycle, the owner/editor/stranger access matrix on
representative routes, member management, the shared-projects list, and the
E2EE mutual-exclusion guards.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import models.db as db_module
from api.deps import get_current_user
from api.encryption import router as encryption_router
from api.members import router as members_router, invites_router
from api.people import router as people_router
from api.projects import router as projects_router
from models.project_db import DBProject, DBProjectInvite, DBProjectMember
from models.user import LocalUser, UserInfo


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
def env(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        owner = UserInfo(display_name="Owner", email="owner@e.com")
        editor = UserInfo(display_name="Editor", email="editor@e.com")
        stranger = UserInfo(display_name="Stranger", email="stranger@e.com")
        sess.add(owner); sess.add(editor); sess.add(stranger); sess.commit()
        sess.refresh(owner); sess.refresh(editor); sess.refresh(stranger)
        proj = DBProject(user_info_id=owner.id, name="Trip")
        sess.add(proj); sess.commit(); sess.refresh(proj)
        ids = {"owner": owner.id, "editor": editor.id, "stranger": stranger.id,
               "project": proj.id}

    # Mutable holder so each test can act as different users.
    current = {"uid": ids["owner"]}
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(current["uid"])}
    app.include_router(members_router)
    app.include_router(invites_router)
    app.include_router(projects_router)
    app.include_router(people_router)
    app.include_router(encryption_router)

    client = TestClient(app)

    def act_as(who: str):
        current["uid"] = ids[who]

    return client, engine, ids, act_as


def _join(client, act_as) -> str:
    """Owner creates an invite, editor accepts it. Returns the token."""
    act_as("owner")
    token = client.post(f"/api/projects/{_trip_id('Trip')}/members/invite").json()["token"]
    act_as("editor")
    r = client.post(f"/api/invites/{token}/accept")
    assert r.status_code == 200, r.text
    return token


# ── Invite lifecycle ──────────────────────────────────────────────────────────

def test_invite_create_is_idempotent(env):
    client, _, _, act_as = env
    act_as("owner")
    t1 = client.post(f"/api/projects/{_trip_id('Trip')}/members/invite").json()["token"]
    t2 = client.post(f"/api/projects/{_trip_id('Trip')}/members/invite").json()["token"]
    assert t1 == t2


def test_invite_preview_shows_project_and_owner(env):
    client, _, _, act_as = env
    act_as("owner")
    token = client.post(f"/api/projects/{_trip_id('Trip')}/members/invite").json()["token"]
    act_as("stranger")
    r = client.get(f"/api/invites/{token}")
    assert r.status_code == 200
    # invited_email is null for the shared link — it isn't addressed to anyone
    # in particular (issue #110).
    assert r.json() == {"project_name": "Trip", "owner_name": "Owner",
                        "role": "editor", "invited_email": None}


def test_accept_creates_membership_and_is_idempotent(env):
    client, engine, ids, act_as = env
    token = _join(client, act_as)
    r = client.post(f"/api/invites/{token}/accept")  # second accept
    assert r.status_code == 200
    with Session(engine) as sess:
        trip_id = sess.get(DBProject, ids["project"]).public_id
    assert r.json() == {"trip_id": trip_id, "name": "Trip", "owner_id": ids["owner"]}
    with Session(engine) as sess:
        rows = sess.exec(select(DBProjectMember)).all()
        assert len(rows) == 1
        assert rows[0].user_info_id == ids["editor"]
        assert rows[0].role == "editor"


def test_owner_accepting_own_invite_conflicts(env):
    client, _, _, act_as = env
    act_as("owner")
    token = client.post(f"/api/projects/{_trip_id('Trip')}/members/invite").json()["token"]
    r = client.post(f"/api/invites/{token}/accept")
    assert r.status_code == 409


def test_revoked_invite_is_gone_but_members_remain(env):
    client, engine, _, act_as = env
    token = _join(client, act_as)
    act_as("owner")
    assert client.delete(f"/api/projects/{_trip_id('Trip')}/members/invite").status_code == 204
    act_as("stranger")
    assert client.get(f"/api/invites/{token}").status_code == 404
    assert client.post(f"/api/invites/{token}/accept").status_code == 404
    with Session(engine) as sess:
        assert len(sess.exec(select(DBProjectMember)).all()) == 1
        assert sess.exec(select(DBProjectInvite)).first() is None


def test_unknown_invite_404s(env):
    client, _, _, act_as = env
    act_as("stranger")
    assert client.get("/api/invites/deadbeef").status_code == 404


def test_editor_cannot_create_or_revoke_invite(env):
    client, _, ids, act_as = env
    _join(client, act_as)
    act_as("editor")
    r = client.post(f"/api/projects/{_trip_id('Trip')}/members/invite")
    assert r.status_code == 403
    r = client.delete(f"/api/projects/{_trip_id('Trip')}/members/invite")
    assert r.status_code == 403


# ── Access matrix on project routes ───────────────────────────────────────────

def test_stranger_gets_404_with_owner_param(env):
    client, _, ids, act_as = env
    act_as("stranger")
    r = client.patch(f"/api/projects/{_trip_id('Trip')}/day-meta",
                     json={"days": {}})
    assert r.status_code == 404


def test_editor_can_write_day_meta(env):
    client, _, ids, act_as = env
    _join(client, act_as)
    act_as("editor")
    r = client.patch(f"/api/projects/{_trip_id('Trip')}/day-meta",
                     json={"days": {}})
    assert r.status_code == 200


def test_editor_can_update_trip_dates_but_not_rename(env):
    client, _, ids, act_as = env
    _join(client, act_as)
    act_as("editor")
    r = client.put(f"/api/projects/{_trip_id('Trip')}",
                   json={"trip_start": "2026-01-01"})
    assert r.status_code == 200
    r = client.put(f"/api/projects/{_trip_id('Trip')}",
                   json={"new_name": "Hijacked"})
    assert r.status_code == 403


def test_editor_cannot_delete_project(env):
    client, _, ids, act_as = env
    _join(client, act_as)
    act_as("editor")
    r = client.delete(f"/api/projects/{_trip_id('Trip')}")
    assert r.status_code == 403


def test_editor_can_create_person_in_shared_project(env):
    client, engine, ids, act_as = env
    _join(client, act_as)
    act_as("editor")
    r = client.post("/api/people/",
                    json={"trip_id": _trip_id("Trip"), "name": "Ana"})
    assert r.status_code == 201, r.text
    person_id = r.json()["id"]
    # …and the owner can edit that person right back.
    act_as("owner")
    r = client.get(f"/api/people/{person_id}")
    assert r.status_code == 200


# ── Member management ─────────────────────────────────────────────────────────

def test_members_list_owner_first_then_editors(env):
    client, _, ids, act_as = env
    _join(client, act_as)
    act_as("owner")
    r = client.get(f"/api/projects/{_trip_id('Trip')}/members")
    assert r.status_code == 200
    members = r.json()["members"]
    assert [m["role"] for m in members] == ["owner", "editor"]
    assert members[0]["user_id"] == ids["owner"]
    assert members[1]["user_id"] == ids["editor"]
    assert members[1]["display_name"] == "Editor"


def test_editor_can_list_members_with_owner_param(env):
    client, _, ids, act_as = env
    _join(client, act_as)
    act_as("editor")
    r = client.get(f"/api/projects/{_trip_id('Trip')}/members")
    assert r.status_code == 200
    assert len(r.json()["members"]) == 2


def test_owner_can_remove_member(env):
    client, engine, ids, act_as = env
    _join(client, act_as)
    act_as("owner")
    r = client.delete(f"/api/projects/{_trip_id('Trip')}/members/{ids['editor']}")
    assert r.status_code == 204
    with Session(engine) as sess:
        assert sess.exec(select(DBProjectMember)).first() is None


def test_editor_can_leave_but_not_remove_others(env):
    client, engine, ids, act_as = env
    _join(client, act_as)
    act_as("editor")
    # Removing someone else (the owner id isn't even a member — but the guard
    # fires before the lookup) is owner-only.
    r = client.delete(f"/api/projects/{_trip_id('Trip')}/members/{ids['stranger']}")
    assert r.status_code == 403
    # Leaving (removing yourself) is allowed.
    r = client.delete(f"/api/projects/{_trip_id('Trip')}/members/{ids['editor']}")
    assert r.status_code == 204
    with Session(engine) as sess:
        assert sess.exec(select(DBProjectMember)).first() is None


def test_remove_unknown_member_404s(env):
    client, _, ids, act_as = env
    act_as("owner")
    r = client.delete(f"/api/projects/{_trip_id('Trip')}/members/{ids['stranger']}")
    assert r.status_code == 404


# ── Project list ──────────────────────────────────────────────────────────────

def test_list_includes_shared_project_with_role_and_owner(env):
    client, _, ids, act_as = env
    _join(client, act_as)
    act_as("editor")
    entries = client.get("/api/projects/").json()
    assert len(entries) == 1
    entry = entries[0]
    assert entry["name"] == "Trip"
    assert entry["role"] == "editor"
    assert entry["owner_id"] == ids["owner"]
    assert entry["owner_name"] == "Owner"

    act_as("owner")
    entries = client.get("/api/projects/").json()
    assert len(entries) == 1
    assert entries[0]["role"] == "owner"
    assert entries[0]["owner_id"] == ids["owner"]


# ── Public names never fall back to the address (issue #507) ─────────────────

def _set_names(engine, ids, **names):
    with Session(engine) as sess:
        for who, name in names.items():
            u = sess.get(UserInfo, ids[who])
            u.display_name = name
            sess.add(u)
        sess.commit()


def _views_naming_others(client, act_as, monkeypatch) -> dict[str, str]:
    """Every response (and the invite email) that names the owner or the
    editor to another user, as raw text. The editor must already be a member.
    """
    import api.members as members_module

    sent: list[str] = []

    async def _record(to_email, project_name, owner_name, role, token):
        sent.append(owner_name)

    monkeypatch.setattr(members_module, "send_invite_email", _record)
    views: dict[str, str] = {}
    act_as("owner")
    views["members (owner)"] = client.get(f"/api/projects/{_trip_id('Trip')}/members").text
    token = client.post(f"/api/projects/{_trip_id('Trip')}/members/invite").json()["token"]
    r = client.post(f"/api/projects/{_trip_id('Trip')}/members/invite",
                    json={"email": "stranger@e.com"})
    assert r.status_code == 200, r.text
    act_as("editor")
    views["members (editor)"] = client.get(
        f"/api/projects/{_trip_id('Trip')}/members").text
    views["shared list"] = client.get("/api/projects/").text
    act_as("stranger")
    views["invite preview"] = client.get(f"/api/invites/{token}").text
    views["pending invites"] = client.get("/api/invites/pending").text
    assert len(sent) == 1
    views["invite email"] = sent[0]
    return views


def _verify(engine, ids, *who):
    with Session(engine) as sess:
        for w in who:
            u = sess.get(UserInfo, ids[w])
            u.email_verified = True
            sess.add(u)
        sess.commit()


def test_blank_names_show_traveller_never_the_address(env, monkeypatch):
    client, engine, ids, act_as = env
    _verify(engine, ids, "owner", "stranger")
    _join(client, act_as)
    _set_names(engine, ids, owner="", editor="   ")

    views = _views_naming_others(client, act_as, monkeypatch)

    for where, text in views.items():
        assert "@" not in text, where
        assert "Traveller" in text, where
    act_as("owner")
    names = [m["display_name"] for m in
             client.get(f"/api/projects/{_trip_id('Trip')}/members").json()["members"]]
    assert names == ["Traveller", "Traveller"]


def test_name_equal_to_sign_in_address_shows_traveller(env, monkeypatch):
    """Rows created by the pre-#507 login auto-create hold the address as the
    name: matched against ``UserInfo.email`` and the linked username, in any
    case."""
    client, engine, ids, act_as = env
    _verify(engine, ids, "owner", "stranger")
    _join(client, act_as)
    with Session(engine) as sess:
        owner = sess.get(UserInfo, ids["owner"])
        owner.display_name = "Owner@E.com"
        legacy = LocalUser(username="legacy.editor@e.com")
        sess.add(legacy); sess.commit(); sess.refresh(legacy)
        editor = sess.get(UserInfo, ids["editor"])
        # What the old auto-create stored: the username as the name, no email.
        editor.local_auth_id = legacy.id
        editor.display_name = "legacy.editor@e.com"
        editor.email = ""
        sess.add(owner); sess.add(editor); sess.commit()

    views = _views_naming_others(client, act_as, monkeypatch)

    for where, text in views.items():
        assert "@" not in text, where
        assert "Traveller" in text, where


def test_account_auto_created_at_login_is_listed_as_traveller(env):
    """A local account with no profile gets one at sign-in. It must not carry
    the username (the address) as its public name (R1-1)."""
    from api.auth import router as auth_router
    client, engine, ids, act_as = env
    with Session(engine) as sess:
        sess.add(LocalUser(username="legacy@e.com",
                           password_hash=LocalUser.hash_password("pw-123456")))
        sess.commit()
    auth_app = FastAPI()
    auth_app.include_router(auth_router)
    r = TestClient(auth_app).post("/api/auth/token",
                                  json={"username": "legacy@e.com",
                                        "password": "pw-123456"})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["display_name"] == ""
    assert r.json()["user"]["email"] == "legacy@e.com"
    new_id = r.json()["user"]["id"]

    ids["legacy"] = new_id
    act_as("owner")
    token = client.post(f"/api/projects/{_trip_id('Trip')}/members/invite").json()["token"]
    act_as("legacy")
    assert client.post(f"/api/invites/{token}/accept").status_code == 200
    act_as("owner")
    r = client.get(f"/api/projects/{_trip_id('Trip')}/members")
    assert "@" not in r.text
    legacy = next(m for m in r.json()["members"] if m["user_id"] == new_id)
    assert legacy["display_name"] == "Traveller"


def _shared_projects_query_count(n_memberships: int, monkeypatch) -> tuple[int, list]:
    """Set up one member shared into *n_memberships* projects (each with its own
    owner), call GET /api/projects/ as that member, and return
    (SELECT query count, response entries).
    """
    from sqlalchemy import event

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)

    owner_ids: list[int] = []
    with Session(engine) as sess:
        member = UserInfo(display_name="Member", email="member@e.com")
        sess.add(member); sess.commit(); sess.refresh(member)
        member_id = member.id

        for i in range(n_memberships):
            # A linked sign-in, so the owner_name check (#507) is counted too.
            local = LocalUser(username=f"owner{i}@e.com")
            sess.add(local); sess.commit(); sess.refresh(local)
            owner = UserInfo(display_name=f"Owner{i}", email=f"owner{i}@e.com",
                             local_auth_id=local.id)
            sess.add(owner); sess.commit(); sess.refresh(owner)
            owner_ids.append(owner.id)
            proj = DBProject(user_info_id=owner.id, name=f"Trip{i}")
            sess.add(proj); sess.commit(); sess.refresh(proj)
            sess.add(DBProjectMember(project_id=proj.id, user_info_id=member_id,
                                      role="editor", invited_by=owner.id))
        sess.commit()

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(member_id)}
    app.include_router(projects_router)
    client = TestClient(app)

    selects: list[str] = []

    def _count(_conn, _cursor, statement, _params, _context, _executemany):
        if statement.strip().upper().startswith("SELECT"):
            selects.append(statement)

    event.listen(engine, "before_cursor_execute", _count)
    try:
        resp = client.get("/api/projects/")
    finally:
        event.remove(engine, "before_cursor_execute", _count)

    assert resp.status_code == 200
    entries = resp.json()
    assert len(entries) == n_memberships
    for i, oid in enumerate(owner_ids):
        entry = next(e for e in entries if e["name"] == f"Trip{i}")
        assert entry["owner_id"] == oid
        assert entry["owner_name"] == f"Owner{i}"
        assert entry["role"] == "editor"
    return len(selects), entries


def test_shared_project_list_query_count_does_not_scale_with_membership_count(monkeypatch):
    """GET /api/projects/ must not issue two extra queries per membership.

    Was ``sess.get(DBProject, ...)`` + ``sess.get(UserInfo, ...)`` inside the
    ``for m in memberships:`` loop — O(2N) queries for N shared projects.
    Batched into one query for the projects and one for their owners, so the
    query count is flat as membership count grows.
    """
    small, _ = _shared_projects_query_count(2, monkeypatch)
    large, _ = _shared_projects_query_count(6, monkeypatch)
    assert small == large, (
        f"query count scales with membership count: {small} (2 memberships) "
        f"vs {large} (6 memberships)"
    )


# ── E2EE mutual exclusion ─────────────────────────────────────────────────────

def _enable_encryption_body() -> dict:
    return {
        "device": {"public_key": "pk", "label": "test",
                   "wrapped_cmk": "cmk", "ephemeral_public_key": "epk"},
        "recovery": {"method": "recovery_key", "wrapped_cmk": "cmk", "salt": "s"},
    }


def test_invite_blocked_for_encrypted_owner(env):
    client, engine, ids, act_as = env
    with Session(engine) as sess:
        owner = sess.get(UserInfo, ids["owner"])
        owner.encryption_enabled = True
        sess.add(owner); sess.commit()
    act_as("owner")
    r = client.post(f"/api/projects/{_trip_id('Trip')}/members/invite")
    assert r.status_code == 409


def test_accept_invite_refused_after_owner_enabled_encryption(env):
    """An invite made before the owner enabled E2EE must not let anyone join
    afterwards (#505)."""
    client, engine, ids, act_as = env
    act_as("owner")
    token = client.post(f"/api/projects/{_trip_id('Trip')}/members/invite").json()["token"]
    with Session(engine) as sess:
        owner = sess.get(UserInfo, ids["owner"])
        owner.encryption_enabled = True
        sess.add(owner); sess.commit()
    act_as("editor")
    r = client.post(f"/api/invites/{token}/accept")
    assert r.status_code == 409
    assert "encrypted" in r.json()["detail"]
    with Session(engine) as sess:
        assert sess.exec(select(DBProjectMember)).all() == []


def test_enable_encryption_blocked_with_members(env):
    client, _, _, act_as = env
    _join(client, act_as)
    act_as("owner")
    r = client.post("/api/encryption/enable", json=_enable_encryption_body())
    assert r.status_code == 409
    assert "companion" in r.json()["detail"]


def test_enable_encryption_ok_without_members(env):
    client, _, _, act_as = env
    act_as("owner")
    r = client.post("/api/encryption/enable", json=_enable_encryption_body())
    assert r.status_code == 201


def test_a_renamed_trip_still_answers_on_its_trip_id(env):
    """The trip id survives a rename (#681); a stranger still gets 404."""
    client, engine = env[0], env[1]
    trip_id = _trip_id("Trip")
    with Session(engine) as sess:
        row = sess.exec(select(DBProject).where(DBProject.public_id == trip_id)).one()
        row.name = "Renamed"
        stranger = UserInfo(display_name="Stranger", email="stranger@e.com")
        sess.add(row); sess.add(stranger); sess.commit(); sess.refresh(stranger)
        stranger_id = stranger.id

    def call():
        return client.get(f"/api/projects/{trip_id}/members")

    r = call()
    assert r.status_code == 200, r.text
    client.app.dependency_overrides[get_current_user] = lambda: {"sub": str(stranger_id)}
    assert call().status_code == 404
