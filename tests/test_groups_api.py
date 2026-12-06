"""API tests for people groups + membership (issue #50)."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import models.db as db_module
from api.deps import get_current_user
from api.encounters import router as encounters_router
from api.groups import router as groups_router
from api.people import router as people_router
from api.projects import router as projects_router
from models.project_db import DBPerson, DBPersonGroup, DBProject
from models.user import UserInfo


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


def _seed(engine):
    with Session(engine) as sess:
        u = UserInfo(display_name="A", email="a@e.com")
        sess.add(u); sess.commit(); sess.refresh(u)
        proj = DBProject(user_info_id=u.id, name="Trip")
        sess.add(proj); sess.commit(); sess.refresh(proj)
        alice = DBPerson(project_id=proj.id, name="Alice")
        bob = DBPerson(project_id=proj.id, name="Bob")
        sess.add(alice); sess.add(bob); sess.commit()
        sess.refresh(alice); sess.refresh(bob)
        other = UserInfo(display_name="B", email="b@e.com")
        sess.add(other); sess.commit(); sess.refresh(other)
        return u.id, alice.id, bob.id, other.id


@pytest.fixture
def env(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)
    uid, alice, bob, other = _seed(engine)

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {"sub": str(uid), "email": "a@e.com"}
    app.include_router(groups_router)
    app.include_router(people_router)
    app.include_router(projects_router)
    app.include_router(encounters_router)
    return TestClient(app), engine, alice, bob, other


def _create_group(client, **kw):
    body = {"trip_id": _trip_id("Trip")}
    body.update(kw)
    r = client.post("/api/groups/", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _create_encounter(client, **kw):
    body = {"trip_id": _trip_id("Trip"), "date": "2026-01-01"}
    body.update(kw)
    r = client.post("/api/encounters/", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_create_group_appears_in_project(env):
    client, _, _, _, _ = env
    gid = _create_group(client, name="Hostel crew",
                        nationalities=["FR", "DE"],
                        socials=[{"network": "instagram", "handle": "crew"}])
    proj = client.get(f"/api/projects/{_trip_id('Trip')}").json()
    groups = proj["groups"]
    assert len(groups) == 1
    assert groups[0]["id"] == gid
    assert groups[0]["name"] == "Hostel crew"
    assert groups[0]["nationalities"] == ["FR", "DE"]
    assert groups[0]["socials"] == [{"network": "instagram", "handle": "crew"}]


def test_get_group_members_empty_then_set(env):
    client, _, alice, bob, _ = env
    gid = _create_group(client, name="G")
    assert client.get(f"/api/groups/{gid}").json()["members"] == []

    r = client.put(f"/api/groups/{gid}/members", json={"person_ids": [alice, bob]})
    assert r.status_code == 204
    members = client.get(f"/api/groups/{gid}").json()["members"]
    assert sorted(m["id"] for m in members) == sorted([alice, bob])
    # group_id surfaced on the people in the project payload
    people = {p["id"]: p for p in client.get(f"/api/projects/{_trip_id('Trip')}").json()["people"]}
    assert people[alice]["group_id"] == gid
    assert people[bob]["group_id"] == gid


def test_set_members_clears_removed(env):
    client, _, alice, bob, _ = env
    gid = _create_group(client, name="G")
    client.put(f"/api/groups/{gid}/members", json={"person_ids": [alice, bob]})
    # Now set to just alice → bob should be ungrouped.
    client.put(f"/api/groups/{gid}/members", json={"person_ids": [alice]})
    people = {p["id"]: p for p in client.get(f"/api/projects/{_trip_id('Trip')}").json()["people"]}
    assert people[alice]["group_id"] == gid
    assert people[bob]["group_id"] is None


def test_person_moves_between_groups(env):
    client, _, alice, _, _ = env
    g1 = _create_group(client, name="G1")
    g2 = _create_group(client, name="G2")
    client.put(f"/api/groups/{g1}/members", json={"person_ids": [alice]})
    client.put(f"/api/groups/{g2}/members", json={"person_ids": [alice]})
    people = {p["id"]: p for p in client.get(f"/api/projects/{_trip_id('Trip')}").json()["people"]}
    assert people[alice]["group_id"] == g2  # moved, only one group
    assert client.get(f"/api/groups/{g1}").json()["members"] == []


def test_update_group(env):
    client, _, _, _, _ = env
    gid = _create_group(client, name="Old")
    r = client.put(f"/api/groups/{gid}", json={"name": "New", "nationalities": ["IT"]})
    assert r.status_code == 204
    g = client.get(f"/api/groups/{gid}").json()
    assert g["name"] == "New" and g["nationalities"] == ["IT"]


def test_delete_group_ungroups_members(env):
    client, engine, alice, _, _ = env
    gid = _create_group(client, name="G")
    client.put(f"/api/groups/{gid}/members", json={"person_ids": [alice]})
    assert client.delete(f"/api/groups/{gid}").status_code == 204
    with Session(engine) as sess:
        assert sess.get(DBPersonGroup, gid) is None
        assert sess.get(DBPerson, alice) is not None       # person kept
        assert sess.get(DBPerson, alice).group_id is None  # ungrouped


def test_set_members_rejects_foreign_person(env):
    client, engine, _, _, other_uid = env
    gid = _create_group(client, name="G")
    with Session(engine) as sess:
        p2 = DBProject(user_info_id=other_uid, name="Theirs")
        sess.add(p2); sess.commit(); sess.refresh(p2)
        stranger = DBPerson(project_id=p2.id, name="Zoe")
        sess.add(stranger); sess.commit(); sess.refresh(stranger)
        sid = stranger.id
    r = client.put(f"/api/groups/{gid}/members", json={"person_ids": [sid]})
    assert r.status_code == 404


# ── A person inherits their group's encounters (issue #124) ──────────────────

def test_person_inherits_group_encounters(env):
    client, _, alice, bob, _ = env
    gid = _create_group(client, name="Hostel crew")
    client.put(f"/api/groups/{gid}/members", json={"person_ids": [alice]})

    own = _create_encounter(client, person_id=alice, date="2026-01-03",
                            description="coffee")
    shared = _create_encounter(client, group_id=gid, date="2026-01-02",
                               description="karaoke night")

    body = client.get(f"/api/people/{alice}").json()
    assert body["group_id"] == gid
    encounters = body["encounters"]
    # Own + inherited, merged and ordered by date.
    assert [e["id"] for e in encounters] == [shared, own]
    assert encounters[0]["source"] == "group"
    assert encounters[0]["group_id"] == gid
    assert encounters[0]["group_name"] == "Hostel crew"
    assert encounters[0]["description"] == "karaoke night"
    assert encounters[1]["source"] == "person"
    assert encounters[1]["group_id"] is None
    assert encounters[1]["group_name"] is None

    # A non-member sees nothing of it.
    assert client.get(f"/api/people/{bob}").json()["encounters"] == []


def test_person_encounters_carry_the_fields_the_edit_dialog_needs(env):
    """The person sheet edits encounters in place (issue #175), so each row has
    to round-trip into the encounter dialog: it needs the person/group the
    encounter points at, and its geo mode."""
    client, _, alice, _, _ = env
    gid = _create_group(client, name="Hostel crew")
    client.put(f"/api/groups/{gid}/members", json={"person_ids": [alice]})
    _create_encounter(client, person_id=alice, date="2026-01-03")
    _create_encounter(client, group_id=gid, date="2026-01-02")

    inherited, own = client.get(f"/api/people/{alice}").json()["encounters"]

    assert own["person_id"] == alice
    assert own["group_id"] is None
    assert own["geo_mode"] == "start_of_day"

    # Exactly one of person_id/group_id is set — the dialog picks on that.
    assert inherited["person_id"] is None
    assert inherited["group_id"] == gid
    assert inherited["geo_mode"] == "start_of_day"


def test_person_stops_inheriting_once_ungrouped(env):
    client, _, alice, _, _ = env
    gid = _create_group(client, name="Crew")
    client.put(f"/api/groups/{gid}/members", json={"person_ids": [alice]})
    _create_encounter(client, group_id=gid, date="2026-01-02")
    assert len(client.get(f"/api/people/{alice}").json()["encounters"]) == 1

    client.put(f"/api/groups/{gid}/members", json={"person_ids": []})
    body = client.get(f"/api/people/{alice}").json()
    assert body["group_id"] is None
    assert body["encounters"] == []


def test_inherited_encounter_of_unnamed_group_has_no_name(env):
    client, _, alice, _, _ = env
    gid = _create_group(client)  # no name
    client.put(f"/api/groups/{gid}/members", json={"person_ids": [alice]})
    _create_encounter(client, group_id=gid, date="2026-01-02")
    enc = client.get(f"/api/people/{alice}").json()["encounters"][0]
    assert enc["source"] == "group"
    assert enc["group_name"] is None


def test_cannot_access_another_users_group(env):
    client, engine, _, _, other_uid = env
    with Session(engine) as sess:
        p2 = DBProject(user_info_id=other_uid, name="Theirs")
        sess.add(p2); sess.commit(); sess.refresh(p2)
        g = DBPersonGroup(project_id=p2.id, name="Secret")
        sess.add(g); sess.commit(); sess.refresh(g)
        ogid = g.id
    assert client.get(f"/api/groups/{ogid}").status_code == 403
    assert client.put(f"/api/groups/{ogid}", json={"name": "x"}).status_code == 403
    assert client.delete(f"/api/groups/{ogid}").status_code == 403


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
        return client.post("/api/groups/", json={"trip_id": trip_id, "name": "Crew"})

    r = call()
    assert r.status_code == 201, r.text
    client.app.dependency_overrides[get_current_user] = lambda: {"sub": str(stranger_id)}
    assert call().status_code == 404
