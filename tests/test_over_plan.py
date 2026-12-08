"""An account over its plan cannot add data (#718, Decision 6).

Every route that creates trip or account data asks ``over_plan.ensure_can_add``
first. With quotas enforced, an owner holding more trips, more bytes, or (for
the trip being added to) a longer trip than the plan covers gets a 402 naming
what it already holds (``needed == used``), and nothing is written or queued.
Reading, editing, deleting and sharing go on as before: deleting is how an
account gets back inside its plan.

Free is 1 trip, 1 MB and 10 days per trip here. "Trip 1" spans exactly 10
days, so an owner with one trip and its storage at the limit is exactly on
every limit; a second trip puts it over.
"""
from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session, SQLModel, select

import api.activities as activities_mod
import api.journal as journal_mod
import api.memories as mem_mod
import api.people as people_mod
import api.project_shared as project_shared_mod
import api.project_transfer as transfer_mod
import api.strava as strava_mod
import models.db as db_module
import src.admin.storage as storage_mod
from api.deps import get_current_user
from api.router import app
from models.billing import StoreSubscription, UserUsage
from models.project_db import (
    DBJournalEntry,
    DBMemory,
    DBPerson,
    DBProject,
    DBProjectMember,
)
from models.user import StravaToken, UserInfo
from src.billing import over_plan
from src.billing.plans import TIER_3
from src.exceptions.errors import QuotaExceeded
from src.project.project_io import ProjectIO

_MB = 1024 * 1024
_LIMIT_BYTES = 1 * _MB
_STEP_ID = 718


# ── Fixture ───────────────────────────────────────────────────────────────────

@pytest.fixture
def env(monkeypatch, tmp_path):
    """The real app, a file-backed DB, files under tmp_path.

    User 1 owns "Trip 1" (2026-06-01 .. 2026-06-10: a memory imported from a
    Polarsteps step at each end, a journal entry, a person); user 2 is an
    editor of it. The from-URL downloads, Strava enrichment and Strava fetch
    are recorders, so a test can tell whether anything was queued or fetched.
    """
    engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    db_module._configure_sqlite(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    for mod in (mem_mod, journal_mod, people_mod, project_shared_mod, transfer_mod,
                storage_mod):
        monkeypatch.setattr(mod, "_DATA_DIR", str(tmp_path))
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "TRIAL_PLAN", "TRIAL_DAYS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("FREE_MAX_PROJECTS", "1")
    monkeypatch.setenv("FREE_MAX_STORAGE_MB", "1")
    monkeypatch.setenv("FREE_MAX_TRIP_DAYS", "10")
    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        sess.add(UserInfo(id=1, email="owner@example.com", display_name="Owner"))
        sess.add(UserInfo(id=2, email="mate@example.com", display_name="Mate"))
        sess.add(DBProject(id=1, user_info_id=1, name="Trip 1"))
        sess.commit()
        sess.add(DBProjectMember(project_id=1, user_info_id=2, role="editor", invited_by=1))
        first = DBMemory(project_id=1, date="2026-06-01", geo_mode="custom",
                         photos_json="[]", polarsteps_step_id=_STEP_ID)
        last = DBMemory(project_id=1, date="2026-06-10", geo_mode="custom", photos_json="[]")
        journal = DBJournalEntry(project_id=1, user_info_id=1, date="2026-06-02",
                                 geo_mode="custom", photos_json="[]")
        person = DBPerson(project_id=1, name="Ana")
        sess.add_all([first, last, journal, person])
        sess.add(UserUsage(user_info_id=1, storage_bytes=0))
        sess.add(StravaToken(user_info_id=1, access_token="tok", refresh_token="ref",
                             expires_at=9e9))
        sess.commit()
        ids = SimpleNamespace(memory=first.id, journal=journal.id, person=person.id)

    calls: list = []
    monkeypatch.setattr(mem_mod, "_download_photo_from_url",
                        lambda *a, **k: calls.append(("memory_download", a)))
    monkeypatch.setattr(journal_mod, "_download_photo_from_url",
                        lambda *a, **k: calls.append(("journal_download", a)))
    monkeypatch.setattr(activities_mod, "_enrich_activities_background",
                        lambda *a, **k: calls.append(("enrich", a)))
    monkeypatch.setattr(strava_mod, "_strava_client_for_token",
                        lambda token_row: SimpleNamespace(token_data={}))

    def fetch(client, after=None, before=None):
        calls.append(("strava_fetch",))
        return [_raw_strava_activity(9001, "2026-06-05T10:00:00Z")]

    monkeypatch.setattr(strava_mod, "_fetch_all_strava", fetch)

    current = {"uid": "1"}
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": current["uid"], "email": "x@example.com"}

    def act_as(uid: int):
        current["uid"] = str(uid)

    try:
        yield SimpleNamespace(client=TestClient(app), engine=engine, data=tmp_path,
                              ids=ids, calls=calls, act_as=act_as)
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _enforcing(monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "1")
    monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")


# ── Account state ─────────────────────────────────────────────────────────────

def _second_trip(engine, user_id=1, project_id=2):
    """One trip past the Free limit."""
    with Session(engine) as sess:
        sess.add(DBProject(id=project_id, user_info_id=user_id, name=f"Trip {project_id}"))
        sess.commit()


def _set_usage(engine, used: int, user_id=1):
    with Session(engine) as sess:
        row = sess.exec(select(UserUsage).where(UserUsage.user_info_id == user_id)).one()
        row.storage_bytes = used
        sess.add(row)
        sess.commit()


def _stretch_trip(engine, last_day="2026-06-15"):
    """Make "Trip 1" longer than the plan: 15 days by default."""
    with Session(engine) as sess:
        sess.add(DBMemory(project_id=1, date=last_day, geo_mode="custom", photos_json="[]"))
        sess.commit()


def _trip_id(name: str) -> str:
    with db_module.get_session() as sess:
        return sess.exec(select(DBProject.public_id).where(DBProject.name == name)).one()


def _rows(engine) -> dict:
    """Every row of every table, so a refusal can be shown to write nothing."""
    out = {}
    with engine.connect() as conn:
        for table in SQLModel.metadata.sorted_tables:
            out[table.name] = sorted(repr(tuple(r)) for r in conn.execute(table.select()))
    return out


def _files(data) -> set:
    return {p for p in data.rglob("*") if p.is_file() and not p.name.startswith("app.db")}


# ── Payloads ──────────────────────────────────────────────────────────────────

def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), (10, 120, 200)).save(buf, "JPEG")
    return buf.getvalue()


def _raw_strava_activity(act_id, start):
    return {
        "id": act_id, "name": "Ride", "type": "Ride",
        "distance": 1000.0, "moving_time": 100, "elapsed_time": 120,
        "total_elevation_gain": 0.0,
        "start_date": start, "start_date_local": start,
    }


_GPX = (
    b'<?xml version="1.0"?><gpx version="1.1" creator="x" '
    b'xmlns="http://www.topografix.com/GPX/1/1"><trk><name>Walk</name><trkseg>'
    b'<trkpt lat="45.0" lon="6.0"><time>2026-06-05T07:00:00Z</time></trkpt>'
    b'<trkpt lat="45.001" lon="6.001"><time>2026-06-05T07:10:00Z</time></trkpt>'
    b'<trkpt lat="45.002" lon="6.002"><time>2026-06-05T07:20:00Z</time></trkpt>'
    b'</trkseg></trk></gpx>')


# ── The routes of U3 step 2 ───────────────────────────────────────────────────
# Each: (name, call, success status, stores photo bytes). ``call`` takes the env.

def _memory_body(date="2026-06-05"):
    return {"trip_id": _trip_id("Trip 1"), "date": date, "geo_mode": "custom",
            "name": "A day", "lat": 1.0, "lon": 2.0}


ROUTES = [
    ("memory", lambda e: e.client.post("/api/memories/", json=_memory_body()), 201, False),
    ("memory_photo", lambda e: e.client.post(
        f"/api/memories/{e.ids.memory}/photos",
        files={"file": ("p.jpg", _jpeg(), "image/jpeg")}), 201, True),
    ("memory_photo_from_url", lambda e: e.client.post(
        f"/api/memories/{e.ids.memory}/photos/from-url",
        json={"url": "https://example.com/p.jpg"}), 202, False),
    ("memory_photo_resync", lambda e: e.client.post(
        f"/api/memories/{e.ids.memory}/photos/resync", json={"mode": "merge"}), 200, False),
    ("journal", lambda e: e.client.post("/api/journal/", json={
        "trip_id": _trip_id("Trip 1"), "date": "2026-06-05", "geo_mode": "custom",
        "description": "notes", "lat": 1.0, "lon": 2.0}), 201, False),
    ("journal_photo", lambda e: e.client.post(
        f"/api/journal/{e.ids.journal}/photos",
        files={"file": ("p.jpg", _jpeg(), "image/jpeg")}), 201, True),
    ("journal_photo_from_url", lambda e: e.client.post(
        f"/api/journal/{e.ids.journal}/photos/from-url",
        json={"url": "https://example.com/p.jpg"}), 202, False),
    ("activities", lambda e: e.client.post(
        f"/api/projects/{_trip_id('Trip 1')}/activities",
        json={"activities": [_raw_strava_activity(1, "2026-06-05T10:00:00Z")]}), 200, False),
    ("import_gpx", lambda e: e.client.post(
        f"/api/projects/{_trip_id('Trip 1')}/activities/import-gpx",
        files={"file": ("walk.gpx", _GPX, "application/gpx+xml")}), 200, False),
    ("import_gpx_tracks", lambda e: e.client.post(
        f"/api/projects/{_trip_id('Trip 1')}/activities/import-gpx-tracks",
        files={"file": ("walk.gpx", _GPX, "application/gpx+xml")}), 200, False),
    ("strava_sync", lambda e: e.client.post(
        f"/api/projects/{_trip_id('Trip 1')}/strava/sync"), 200, False),
    ("segment", lambda e: e.client.post(
        f"/api/projects/{_trip_id('Trip 1')}/segments",
        json={"segment_type": "flight", "date": "2026-06-05", "start_lat": 1.0,
              "start_lon": 2.0, "end_lat": 3.0, "end_lon": 4.0}), 201, False),
    ("person", lambda e: e.client.post(
        "/api/people/", json={"trip_id": _trip_id("Trip 1"), "name": "Bo"}), 201, False),
    ("person_avatar", lambda e: e.client.post(
        f"/api/people/{e.ids.person}/avatar",
        files={"file": ("a.jpg", _jpeg(), "image/jpeg")}), 201, True),
    ("encounter", lambda e: e.client.post("/api/encounters/", json={
        "trip_id": _trip_id("Trip 1"), "person_id": e.ids.person, "date": "2026-06-05",
        "geo_mode": "custom", "lat": 1.0, "lon": 2.0}), 201, False),
]

_IDS = [r[0] for r in ROUTES]


# ── Every route ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,call,ok,stores_bytes", ROUTES, ids=_IDS)
def test_an_owner_over_the_trip_limit_is_refused_and_nothing_is_written(
        env, monkeypatch, name, call, ok, stores_bytes):
    _second_trip(env.engine)
    _enforcing(monkeypatch)
    rows, files = _rows(env.engine), _files(env.data)

    r = call(env)

    assert r.status_code == 402, r.text
    body = r.json()
    assert body["code"] == "quota_exceeded"
    assert body["resource"] == "projects"
    assert (body["limit"], body["used"], body["needed"]) == (1, 2, 2)
    assert body["subscribed"] is False
    after = _rows(env.engine)
    if name == "memory_photo_from_url":
        # The one thing written: the refused fetch, recorded as left out (#716).
        fetches = after.pop("photo_fetch")
        rows.pop("photo_fetch")
        assert len(fetches) == 1 and "'left_out'" in fetches[0]
    assert after == rows
    assert _files(env.data) == files
    assert env.calls == []


@pytest.mark.parametrize("name,call,ok,stores_bytes", ROUTES, ids=_IDS)
def test_an_owner_exactly_on_every_limit_can_add(env, monkeypatch, name, call, ok, stores_bytes):
    """One trip of 10 days, and the storage at the limit — or just under it for
    the routes that store a photo, which the storage quota itself governs."""
    _set_usage(env.engine, _LIMIT_BYTES - 100_000 if stores_bytes else _LIMIT_BYTES)
    _enforcing(monkeypatch)

    r = call(env)

    assert r.status_code == ok, r.text


@pytest.mark.parametrize("name,call,ok,stores_bytes", ROUTES, ids=_IDS)
def test_with_quotas_not_enforced_nothing_is_refused(env, monkeypatch, name, call, ok,
                                                     stores_bytes):
    _second_trip(env.engine)
    _set_usage(env.engine, 3 * _MB if not stores_bytes else 0)
    _stretch_trip(env.engine, "2026-06-12")
    monkeypatch.setenv("BILLING_ENABLED", "1")  # measured, not enforced

    r = call(env)

    assert r.status_code == ok, r.text


# ── Whose plan ────────────────────────────────────────────────────────────────

def test_a_companion_adding_to_an_over_plan_owners_trip_is_refused(env, monkeypatch):
    """The trip is the owner's: a companion on the top plan is still refused."""
    _second_trip(env.engine)
    with Session(env.engine) as sess:
        sess.add(StoreSubscription(user_info_id=2, store="stripe", external_id="sub_2",
                                   plan=TIER_3, status="active", current_period_end=9e9))
        sess.commit()
    _enforcing(monkeypatch)
    env.act_as(2)

    r = env.client.post("/api/memories/", json=_memory_body())

    assert r.status_code == 402, r.text
    assert r.json()["resource"] == "projects"
    assert r.json()["plan"] == "free"


# ── What still works ──────────────────────────────────────────────────────────

def test_reading_editing_deleting_and_sharing_still_work(env, monkeypatch):
    _second_trip(env.engine)
    _enforcing(monkeypatch)
    client = env.client

    assert client.get(f"/api/projects/{_trip_id('Trip 1')}").status_code == 200
    put = client.put(f"/api/memories/{env.ids.memory}", json={
        "date": "2026-06-01", "geo_mode": "custom", "name": "Renamed",
        "lat": 1.0, "lon": 2.0})
    assert put.status_code == 200, put.text
    share = client.post(f"/api/projects/{_trip_id('Trip 1')}/share")
    assert share.status_code == 200, share.text
    assert share.json()["share_token"]

    assert client.post("/api/memories/", json=_memory_body()).status_code == 402
    deleted = client.delete(f"/api/projects/{_trip_id('Trip 2')}")
    assert deleted.status_code == 204, deleted.text
    # Back inside the plan: adding works again.
    assert client.post("/api/memories/", json=_memory_body()).status_code == 201


# ── Each reason ───────────────────────────────────────────────────────────────

def test_storage_over_the_limit_refuses_a_text_only_memory(env, monkeypatch):
    _set_usage(env.engine, 3 * _MB)
    _enforcing(monkeypatch)
    rows = _rows(env.engine)

    r = env.client.post("/api/memories/", json=_memory_body())

    assert r.status_code == 402, r.text
    body = r.json()
    assert body["resource"] == "storage"
    assert (body["limit"], body["used"], body["needed"]) == (_LIMIT_BYTES, 3 * _MB, 3 * _MB)
    assert _rows(env.engine) == rows


def test_a_too_long_trip_refuses_an_activity_inside_its_dates_but_not_a_person(
        env, monkeypatch):
    _stretch_trip(env.engine)  # 2026-06-01 .. 2026-06-15: 15 days
    _enforcing(monkeypatch)

    r = env.client.post(f"/api/projects/{_trip_id('Trip 1')}/activities",
                        json={"activities": [_raw_strava_activity(1, "2026-06-05T10:00:00Z")]})

    assert r.status_code == 402, r.text
    body = r.json()
    assert body["resource"] == "trip_days"
    assert (body["limit"], body["used"], body["needed"]) == (10, 15, 15)
    assert body["detail"].startswith("This trip is 15 days long and your plan covers 10.")
    person = env.client.post("/api/people/", json={"trip_id": _trip_id("Trip 1"), "name": "Bo"})
    assert person.status_code == 201, person.text


def test_the_trips_message(env, monkeypatch):
    _second_trip(env.engine)
    _enforcing(monkeypatch)

    detail = env.client.post("/api/memories/", json=_memory_body()).json()["detail"]

    assert detail == ("This account has 2 trips and your plan covers 1. Everything you "
                      "have stays available. To add more, choose a plan or remove some trips.")


def test_the_storage_message(env, monkeypatch):
    _set_usage(env.engine, 3 * _MB)
    _enforcing(monkeypatch)

    detail = env.client.post("/api/memories/", json=_memory_body()).json()["detail"]

    assert detail == ("This account stores 3 MB of photos and your plan covers 1 MB. "
                      "Everything you have stays available. To add more, choose a plan "
                      "or remove some photos.")
    assert "trips" not in detail


def test_the_trip_length_message(env, monkeypatch):
    _stretch_trip(env.engine)
    _enforcing(monkeypatch)

    detail = env.client.post("/api/memories/", json=_memory_body()).json()["detail"]

    assert detail == ("This trip is 15 days long and your plan covers 10. Everything in "
                      "it stays available. To add to it, choose a plan.")


# ── Trip import: restoring is not adding ──────────────────────────────────────
# Decision 6 exemption (orchestrator default, owner to confirm): an import in
# replace mode onto an existing trip is not refused for an over-plan account;
# the span check and the storage check on incoming bytes still apply. An import
# that creates a new trip is still refused.

def _export(env, fmt: str) -> bytes:
    path = "export-traxj" if fmt == "traxj" else "export-zip"
    r = env.client.get(f"/api/projects/{_trip_id('Trip 1')}/{path}")
    assert r.status_code == 200, r.text
    return r.content


def _import(env, fmt: str, content: bytes, on_conflict: str):
    if fmt == "traxj":
        return env.client.post(
            "/api/projects/import", params={"on_conflict": on_conflict},
            files={"file": (f"Trip 1{ProjectIO.EXTENSION}", content, "application/json")})
    return env.client.post(
        "/api/projects/import-zip", params={"on_conflict": on_conflict},
        files={"file": ("Trip 1.zip", content, "application/zip")})


def _post_memory(env, date: str) -> int:
    r = env.client.post("/api/memories/", json=_memory_body(date))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _go_over(env, monkeypatch, reason: str) -> None:
    """Put the owner over the plan on *reason* only. Trip 1 gets exported
    content first, through the API (an export walks the trip's items): a
    memory at each end, one with a photo, so its ZIP export brings bytes."""
    first = _post_memory(env, "2026-06-01")
    _post_memory(env, "2026-06-10")
    up = env.client.post(f"/api/memories/{first}/photos",
                         files={"file": ("p.jpg", _jpeg(), "image/jpeg")})
    assert up.status_code == 201, up.text
    if reason == "projects":
        _second_trip(env.engine)
    else:
        monkeypatch.setenv("FREE_MAX_PROJECTS", "5")
        if reason == "storage":
            _set_usage(env.engine, 3 * _MB)
        else:
            _post_memory(env, "2026-06-15")  # 15 days


_REASONS = ["projects", "storage", "trip_days"]


@pytest.mark.parametrize("fmt", ["traxj", "zip"])
@pytest.mark.parametrize("reason", _REASONS)
def test_an_over_plan_owner_can_replace_a_trip_from_its_own_export(
        env, monkeypatch, reason, fmt):
    _go_over(env, monkeypatch, reason)
    exported = _export(env, fmt)
    _enforcing(monkeypatch)
    with Session(env.engine) as sess:
        assert over_plan.reasons(sess, 1, project_id=1)[0].resource == reason

    r = _import(env, fmt, exported, "replace")

    assert r.status_code == 201, r.text
    assert r.json()["outcome"] == "replaced"


@pytest.mark.parametrize("fmt,reason", [
    ("traxj", "projects"), ("zip", "projects"),
    ("traxj", "trip_days"), ("zip", "trip_days"),
    # Over on storage, only a file that brings bytes is refused as a new trip:
    # a trip file carries none, and test_import_zip pins that a ZIP without
    # photos is accepted (see the U3 report).
    ("zip", "storage"),
])
def test_an_over_plan_owner_cannot_import_its_export_as_a_new_trip(
        env, monkeypatch, fmt, reason):
    _go_over(env, monkeypatch, reason)
    exported = _export(env, fmt)
    _enforcing(monkeypatch)
    rows, files = _rows(env.engine), _files(env.data)

    r = _import(env, fmt, exported, "copy")

    assert r.status_code == 402, r.text
    assert r.json()["resource"] == reason
    assert _rows(env.engine) == rows
    assert _files(env.data) == files


# ── ensure_can_add itself ─────────────────────────────────────────────────────

def _ensure(env, project_id=None):
    with Session(env.engine) as sess:
        over_plan.ensure_can_add(sess, 1, project_id)


def test_exactly_on_every_limit_passes(env, monkeypatch):
    _set_usage(env.engine, _LIMIT_BYTES)
    _enforcing(monkeypatch)
    _ensure(env)
    _ensure(env, project_id=1)


def test_the_first_reason_is_the_one_refused_for(env, monkeypatch):
    _second_trip(env.engine)
    _set_usage(env.engine, 3 * _MB)
    _stretch_trip(env.engine)
    _enforcing(monkeypatch)

    with pytest.raises(QuotaExceeded) as exc:
        _ensure(env, project_id=1)

    assert exc.value.resource == "projects"


def test_without_a_trip_its_length_is_not_a_reason(env, monkeypatch):
    _stretch_trip(env.engine)
    _enforcing(monkeypatch)

    _ensure(env)
    with pytest.raises(QuotaExceeded) as exc:
        _ensure(env, project_id=1)
    assert exc.value.resource == "trip_days"


def test_a_subscriber_over_their_plan_is_told_they_are_subscribed(env, monkeypatch):
    """A Tier 1 subscriber holding more than Tier 1 covers: the 402 says so,
    so the upgrade sheet offers a plan change, not a second checkout."""
    monkeypatch.setenv("TIER_1_MAX_PROJECTS", "1")
    _second_trip(env.engine)
    with Session(env.engine) as sess:
        sess.add(StoreSubscription(user_info_id=1, store="stripe", external_id="sub_1",
                                   plan="tier_1", status="active", current_period_end=9e9))
        sess.commit()
    _enforcing(monkeypatch)

    with pytest.raises(QuotaExceeded) as exc:
        _ensure(env)

    assert exc.value.plan == "tier_1"
    assert exc.value.subscribed is True
