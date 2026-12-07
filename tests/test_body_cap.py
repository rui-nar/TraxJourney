"""Every request body is bounded before a route runs (integrated review I1-1).

The JSON guard (api/json_guard.py) capped JSON bodies only; a body of any
other type went straight to the route, and FastAPI reads a body before the
route's own checks and its authentication run. An anonymous POST of an
endless ``text/plain`` body to the App Store notifications route, or to the
login, was buffered until the process ran out of memory. Now a body of any
other type is capped at MAX_OTHER_BYTES, or at the file limit of a route that
takes uploads plus room for the multipart envelope, by its declared length
before the route runs or as soon as the bytes that arrive pass it.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import api.json_guard as json_guard
import api.project_shared as project_shared_mod
import api.project_transfer as transfer_mod
import models.db as db_module
import src.admin.storage as storage_mod
from api.deps import get_current_user
from api.project_transfer import router as project_transfer_router
from api.projects import router as projects_router
from models.user import UserInfo

_MB = 1024 * 1024
_TEXT = (b"content-type", b"text/plain")


def _endless(chunk: bytes = b"x" * 65536):
    """A body far past any cap (64 MB), and how many chunks it handed out. It
    does end, so a guard that lets it through fails the test instead of
    hanging it."""
    count = [0]

    async def receive():
        count[0] += 1
        if count[0] > 1024:
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": chunk, "more_body": count[0] < 1024}
    return receive, count


def _call(app, method, path, headers, receive):
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path,
        "raw_path": path.encode(), "root_path": "", "query_string": b"",
        "headers": headers, "client": ("test", 1), "server": ("test", 80),
    }
    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], body, sum(1 for m in sent if m["type"] == "http.response.start")


# ── The unauthenticated routes of the review ─────────────────────────────────

@pytest.fixture
def real_app():
    import api.router as router
    return router.app


@pytest.fixture
def app_store_spy(monkeypatch):
    import api.billing_app_store as app_store_mod
    calls = []

    def _spy():
        calls.append(True)
        raise AssertionError("the route ran")
    monkeypatch.setattr(app_store_mod, "_require_app_store", _spy)
    return calls


@pytest.fixture
def login_spy(monkeypatch):
    import api.auth as auth_mod
    calls = []

    def _spy():
        calls.append(True)
        raise AssertionError("the route ran")
    monkeypatch.setattr(auth_mod, "get_session", _spy)
    return calls


_ENDLESS_LIMIT = json_guard.MAX_OTHER_BYTES // 65536 + 2


@pytest.mark.parametrize("path, spy", [
    ("/api/billing/app-store/notifications", "app_store_spy"),
    ("/api/auth/token", "login_spy"),
    ("/api/auth/register", None),
])
def test_an_endless_text_body_is_cut_off_before_the_route_runs(real_app, request, path, spy):
    calls = request.getfixturevalue(spy) if spy else []
    receive, count = _endless()

    status, body, starts = _call(real_app, "POST", path, [_TEXT], receive)

    assert status == 413
    assert "too large" in json.loads(body)["detail"]
    assert starts == 1                       # the route's own answer is dropped
    assert count[0] <= _ENDLESS_LIMIT, count[0]
    assert calls == []


@pytest.mark.parametrize("path", [
    "/api/billing/app-store/notifications", "/api/auth/token", "/api/auth/apple/callback",
])
def test_a_declared_oversized_text_body_is_refused_unread(real_app, app_store_spy, path):
    receive, count = _endless()
    length = (b"content-length", str(json_guard.MAX_OTHER_BYTES + 1).encode())

    status, _body, _ = _call(real_app, "POST", path, [_TEXT, length], receive)

    assert status == 413
    assert count[0] == 0
    assert app_store_spy == []


def test_the_routes_own_tighter_caps_still_answer_first(real_app):
    """The Apple callback's 128 KB is under the default: it refuses itself."""
    body = b"a=" + b"x" * (200 * 1024)
    form = (b"content-type", b"application/x-www-form-urlencoded")
    sent = iter([{"type": "http.request", "body": body, "more_body": False}])

    async def receive():
        return next(sent, {"type": "http.disconnect"})

    status, payload, _ = _call(real_app, "POST", "/api/auth/apple/callback", [form], receive)

    assert status == 413
    assert json.loads(payload)["detail"] == "Request too large"


def test_the_default_cap_holds_every_routes_own_body_limit():
    import api.auth as auth_mod
    import api.billing as billing_mod
    import api.billing_play as play_mod

    assert json_guard.MAX_OTHER_BYTES >= max(
        auth_mod._APPLE_CALLBACK_BODY_MAX, billing_mod._WEBHOOK_BODY_MAX,
        play_mod._PUSH_BODY_MAX)


# ── The upload routes keep their own limits ──────────────────────────────────

def _guard_alone(method, path, headers, chunks):
    """Drive the guard over an inner app that reads the whole body."""
    read = []

    async def inner(scope, receive, send):
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return
            read.append(message["body"])
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    pending = list(chunks)

    async def receive():
        if pending:
            body = pending.pop(0)
            return {"type": "http.request", "body": body, "more_body": bool(pending)}
        return {"type": "http.disconnect"}

    status, _, _ = _call(json_guard.RefuseUnstorableJson(inner), method, path, headers, receive)
    return status, sum(len(b) for b in read)


def _concrete(template: str) -> str:
    return template.replace("{trip_id}", "0123456789abcdef0123456789abcdef").replace("{old_uuid}", "abc-1") \
        .replace("{journal_id}", "7").replace("{memory_id}", "7").replace("{person_id}", "7")


_MULTIPART = (b"content-type", b"multipart/form-data; boundary=b")


@pytest.mark.parametrize("method, template, module, name", json_guard._UPLOAD_LIMITS)
def test_an_upload_route_takes_its_file_limit_and_no_more(monkeypatch, method, template,
                                                          module, name):
    import importlib
    # Small stand-ins, still above the default, so nothing near 1 GB is allocated.
    limit = 2 * _MB
    monkeypatch.setattr(importlib.import_module(module), name, limit)
    path = _concrete(template)
    within = [b"x" * 65536] * ((limit + json_guard._MULTIPART_ALLOWANCE) // 65536)
    over = within + [b"x"]

    assert _guard_alone(method, path, [_MULTIPART], within) == (200, sum(map(len, within)))
    status, read = _guard_alone(method, path, [_MULTIPART], over)
    assert status == 413 and read < sum(map(len, over))
    declared = (b"content-length", str(sum(map(len, over))).encode())
    assert _guard_alone(method, path, [_MULTIPART, declared], over) == (413, 0)


def test_another_route_and_method_get_the_default():
    chunks = [b"x" * 65536] * (json_guard.MAX_OTHER_BYTES // 65536 + 1)

    for method, path in (("GET", "/api/projects/import-zip"),
                         ("POST", "/api/projects/My Trip/activities/import-gpx/extra"),
                         ("POST", "/api/journal/7/photos/extra")):
        assert _guard_alone(method, path, [_MULTIPART], chunks)[0] == 413, path


def test_every_upload_limit_names_a_real_route_and_constant(real_app):
    import importlib
    paths = real_app.openapi()["paths"]

    for method, template, module, name in json_guard._UPLOAD_LIMITS:
        assert method.lower() in paths.get(template, {}), template
        assert "multipart/form-data" in             paths[template][method.lower()]["requestBody"]["content"], template
        assert getattr(importlib.import_module(module), name) > json_guard.MAX_OTHER_BYTES


def test_the_answer_names_the_file_limit():
    assert json.loads(json_guard._too_large(1024 * _MB).body)["detail"].endswith("1 GB.")
    assert json.loads(json_guard._too_large(25 * _MB).body)["detail"].endswith("25 MB.")
    assert json.loads(json_guard._too_large().body)["detail"].endswith("50 MB.")


# ── A real upload route behind the guard ─────────────────────────────────────

_CAP = 2 * _MB  # stands in for MAX_IMPORT_BYTES: above the default cap


@pytest.fixture
def import_env(monkeypatch, tmp_path):
    engine = create_engine("sqlite:///:memory:",
                           connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(project_shared_mod, "_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(storage_mod, "_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(transfer_mod, "MAX_IMPORT_BYTES", _CAP)
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "FREE_MAX_PROJECTS", "FREE_MAX_STORAGE_MB"):
        monkeypatch.delenv(var, raising=False)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        user = UserInfo(display_name="Owner", email="owner@e.com")
        sess.add(user)
        sess.commit()
        sess.refresh(user)
        uid = user.id
    authenticated = []

    def _auth():
        authenticated.append(True)
        return {"sub": str(uid)}

    app = FastAPI()
    app.add_middleware(json_guard.RefuseUnstorableJson)
    app.dependency_overrides[get_current_user] = _auth
    app.include_router(projects_router)
    app.include_router(project_transfer_router)
    return app, TestClient(app), authenticated


def _project_file(size: int) -> bytes:
    doc = {"version": 1, "name": "x", "items": [], "activities": [], "pad": ""}
    doc["pad"] = "x" * (size - len(json.dumps(doc).encode()))
    raw = json.dumps(doc).encode()
    assert len(raw) == size
    return raw


def _import(client, content: bytes):
    return client.post("/api/projects/import",
                       files={"file": ("Trip.traxj", content, "application/json")})


def test_an_upload_over_the_default_cap_within_its_route_limit_is_imported(import_env):
    _app, client, _ = import_env

    r = _import(client, _project_file(_CAP))

    assert r.status_code == 201, r.text


def test_an_upload_just_over_its_route_limit_is_refused_by_the_route(import_env):
    _app, client, _ = import_env

    r = _import(client, _project_file(_CAP + 1))

    assert r.status_code == 413, r.text
    assert r.json()["detail"] == "This file is too large to import. The limit is 2 MB."


def test_an_upload_declared_past_its_route_limit_is_refused_before_authentication(import_env):
    app, _client, authenticated = import_env
    receive, count = _endless()
    length = (b"content-length",
              str(_CAP + json_guard._MULTIPART_ALLOWANCE + 1).encode())

    status, body, _ = _call(app, "POST", "/api/projects/import", [_MULTIPART, length], receive)

    assert status == 413
    assert json.loads(body)["detail"] == "The request is too large. The limit is 2 MB."
    assert count[0] == 0
    assert authenticated == []
