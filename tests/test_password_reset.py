"""Self-service password reset (#693, Decisions 1, 2, 3 and 7).

``forgot-password`` is public and must not reveal which addresses are
registered: every case answers the same status and body, and only the queued
e-mail differs. ``reset-password`` spends a single-use, one-hour token, sets
the password, ends every other session and signs the device in.
"""
from __future__ import annotations

import hashlib
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

import models.db as db_module
import src.auth.email_verification as verification_mod
import src.auth.password_reset as reset_mod
from api.auth import router as auth_router
from models.user import LocalUser, PasswordReset, UserInfo

ADDRESS = "alice@example.com"
PASSWORD = "hunter2pass"
INVALID = "This reset link is invalid or has expired. Ask for a new one."
SESSION_ENDED = 'Bearer error="invalid_token"'


@pytest.fixture(autouse=True)
def _reset_limits():
    """The reset limiters are module-level, like the shared mail limiter."""
    reset_mod.reset_rate_limits()
    yield
    reset_mod.reset_rate_limits()


@pytest.fixture
def engine(monkeypatch, tmp_path):
    # A file, not a StaticPool: the endpoints run on the test client's
    # worker threads.
    test_engine = create_engine(
        f"sqlite:///{(tmp_path / 'reset.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    monkeypatch.setattr(db_module, "engine", test_engine)
    SQLModel.metadata.create_all(test_engine)
    yield test_engine
    test_engine.dispose()


class _FakeMailer:
    """Records instead of sending. No test may reach a real relay."""

    def __init__(self) -> None:
        self.sent = []

    async def send(self, message):
        self.sent.append(message)


@pytest.fixture
def mailer(monkeypatch):
    fake = _FakeMailer()
    monkeypatch.setattr(reset_mod, "get_email_service", lambda: fake)
    # Registration's verification mail goes elsewhere, out of the way.
    monkeypatch.setattr(verification_mod, "get_email_service", lambda: _FakeMailer())
    return fake


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(auth_router)
    return app


@pytest.fixture
def client(engine, mailer):
    return TestClient(_app())


def _register(client, email=ADDRESS) -> tuple[int, str]:
    r = client.post("/api/auth/register", json={
        "username": email, "password": PASSWORD,
        "first_name": "Alice", "last_name": "Smith",
    })
    assert r.status_code == 201
    return int(r.json()["user"]["id"]), r.json()["access_token"]


def _passwordless(engine, provider: str, email: str) -> int:
    with Session(engine) as sess:
        shadow = LocalUser(username=f"{provider}_sub123", password_hash=b"")
        sess.add(shadow)
        sess.commit()
        ui = UserInfo(local_auth_id=shadow.id, email=email, auth_provider=provider,
                      **{f"{provider}_sub": "sub123"})
        sess.add(ui)
        sess.commit()
        return ui.id


def _forgot(client, email=ADDRESS):
    return client.post("/api/auth/forgot-password", json={"email": email})


def _token_from(message) -> str:
    marker = "/reset-password/"
    start = message.text_body.index(marker) + len(marker)
    return message.text_body[start:].split()[0]


def _ask_for_link(client, mailer, email=ADDRESS) -> str:
    before = len(mailer.sent)
    assert _forgot(client, email).status_code == 200
    assert len(mailer.sent) == before + 1
    return _token_from(mailer.sent[-1])


def _reset(client, token, new_password="n3w-password"):
    return client.post("/api/auth/reset-password",
                       json={"token": token, "new_password": new_password})


def _login(client, password, email=ADDRESS):
    return client.post("/api/auth/token", json={"username": email, "password": password})


def _rows(engine) -> list[PasswordReset]:
    with Session(engine) as sess:
        return sess.exec(select(PasswordReset)).all()


def _set(engine, model, row_id, **values):
    with Session(engine) as sess:
        row = sess.get(model, row_id)
        for k, v in values.items():
            setattr(row, k, v)
        sess.add(row)
        sess.commit()


def _local_id(engine, user_id) -> int:
    with Session(engine) as sess:
        return sess.get(UserInfo, user_id).local_auth_id


# ── forgot-password: one answer for every case ───────────────────────────────

def _case_local(client, engine):
    _register(client)


def _case_google(client, engine):
    _passwordless(engine, "google", ADDRESS)


def _case_apple(client, engine):
    _passwordless(engine, "apple", ADDRESS)


def _case_unknown(client, engine):
    _register(client, "someone.else@example.com")


def _case_disabled(client, engine):
    uid, _ = _register(client)
    _set(engine, LocalUser, _local_id(engine, uid), enabled=False)


def _case_rate_limited(client, engine):
    _register(client)
    for _ in range(reset_mod._ADDRESS_LIMIT):
        _forgot(client)


# Each case, and the e-mail it queues: a subject fragment, or None.
_CASES = {
    "local": (_case_local, "Reset your"),
    "google": (_case_google, "Signing in"),
    "apple": (_case_apple, "Signing in"),
    "unknown": (_case_unknown, None),
    "disabled": (_case_disabled, None),
    "rate_limited": (_case_rate_limited, None),
}


@pytest.mark.parametrize("case", sorted(_CASES))
def test_every_case_gets_the_same_answer(client, engine, mailer, case):
    setup, _ = _CASES[case]
    setup(client, engine)

    r = _forgot(client)

    assert r.status_code == 200
    assert r.content == b'{"ok":true}'


@pytest.mark.parametrize("case", sorted(_CASES))
def test_each_case_queues_its_own_email(client, engine, mailer, case):
    setup, subject = _CASES[case]
    setup(client, engine)
    before = len(mailer.sent)

    _forgot(client)

    queued = mailer.sent[before:]
    if subject is None:
        assert queued == []
    else:
        assert len(queued) == 1
        assert queued[0].to == ADDRESS
        assert subject in queued[0].subject


def test_the_local_case_mails_a_reset_link(client, mailer, monkeypatch):
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://app.example")
    _register(client)
    _forgot(client)
    body = mailer.sent[-1].text_body
    assert "https://app.example/reset-password/" in body
    assert "60 minutes" in body


@pytest.mark.parametrize("provider,label", [("google", "Google"), ("apple", "Apple")])
def test_a_passwordless_account_is_told_how_it_signs_in(client, engine, mailer,
                                                         provider, label):
    _passwordless(engine, provider, ADDRESS)
    _forgot(client)
    message = mailer.sent[-1]
    assert f"sign in to it with {label}" in message.text_body
    assert "/reset-password/" not in message.text_body
    assert _rows(engine) == []


def test_the_address_is_normalized(client, mailer):
    _register(client)
    _forgot(client, "  Alice@Example.COM ")
    assert len(mailer.sent) == 1
    assert mailer.sent[0].to == ADDRESS


def test_a_non_address_gets_the_ok_and_nothing(client, mailer):
    r = _forgot(client, "not an address")
    assert r.status_code == 200 and r.content == b'{"ok":true}'
    assert mailer.sent == []


def test_a_passwordless_account_without_an_address_gets_nothing(client, engine, mailer):
    """An empty entry must not match a Google account with no address."""
    _passwordless(engine, "google", "")
    assert _forgot(client, "").status_code == 200
    assert mailer.sent == []


def test_a_local_account_whose_profile_carries_another_address_gets_nothing(
        client, engine, mailer):
    """The link only works while the profile carries the address it went to."""
    uid, _ = _register(client)
    _set(engine, UserInfo, uid, email="moved@example.com")
    _forgot(client)
    assert mailer.sent == []
    assert _rows(engine) == []


def test_a_legacy_mixed_case_login_is_logged_and_gets_nothing(
        client, engine, mailer, caplog):
    """Registered before #110, the login is stored as typed: no mail, a warning."""
    uid, _ = _register(client)
    local_id = _local_id(engine, uid)
    _set(engine, LocalUser, local_id, username="Alice@Example.com")
    with caplog.at_level(logging.DEBUG):
        r = _forgot(client)
    assert r.status_code == 200 and r.content == b'{"ok":true}'
    assert mailer.sent == []
    warnings = [x for x in caplog.records if x.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "legacy mixed-case" in warnings[0].getMessage()
    assert str(local_id) in warnings[0].getMessage()
    assert not [x for x in caplog.records if "no account" in x.getMessage()]
    assert ADDRESS not in "\n".join(x.getMessage() for x in caplog.records).lower()


def test_an_unknown_address_logs_no_account_and_no_warning(client, mailer, caplog):
    with caplog.at_level(logging.DEBUG):
        assert _forgot(client, "nobody@example.com").status_code == 200
    assert [x for x in caplog.records if "no account" in x.getMessage()]
    assert not [x for x in caplog.records if x.levelno >= logging.WARNING]


def test_an_address_over_320_characters_gets_422(client):
    longest = "a" * 64 + "@" + "b" * 251 + ".com"
    assert len(longest) == 320
    assert _forgot(client, longest).status_code == 200
    assert _forgot(client, longest + "x").status_code == 422


def test_a_rate_limited_request_queues_nothing(client, mailer):
    _register(client)
    for _ in range(reset_mod._ADDRESS_LIMIT):
        _forgot(client)
    sent = len(mailer.sent)
    assert sent == reset_mod._ADDRESS_LIMIT
    assert _forgot(client).status_code == 200
    assert len(mailer.sent) == sent


def test_the_ip_limit_applies_across_addresses(client, mailer):
    for i in range(reset_mod._IP_LIMIT):
        _register(client, f"user{i}@example.com")
    _register(client)
    for i in range(reset_mod._IP_LIMIT):
        _forgot(client, f"user{i}@example.com")
    sent = len(mailer.sent)
    _forgot(client)
    assert len(mailer.sent) == sent
    # Another IP is not affected.
    other = TestClient(_app(), client=("203.0.113.9", 50000))
    other.post("/api/auth/forgot-password", json={"email": ADDRESS})
    assert len(mailer.sent) == sent + 1


def test_requests_refused_by_the_ip_limit_add_no_address_keys(client):
    for i in range(reset_mod._IP_LIMIT):
        _forgot(client, f"user{i}@example.com")
    assert reset_mod._address_limiter.key_count() == reset_mod._IP_LIMIT
    for i in range(5):
        _forgot(client, f"flood{i}@example.com")
    assert reset_mod._address_limiter.key_count() == reset_mod._IP_LIMIT
    assert reset_mod._ip_limiter.key_count() == 1


def test_the_key_count_warning_fires_per_step_and_holds_no_key(engine, mailer,
                                                               monkeypatch, caplog):
    monkeypatch.setattr(reset_mod, "_KEY_WARNING_STEP", 3)
    addresses = [f"someone{i}@example.com" for i in range(7)]
    ips = [f"198.51.100.{i}" for i in range(7)]
    with caplog.at_level(logging.WARNING, logger="src.auth.password_reset"):
        for ip, address in zip(ips, addresses):
            TestClient(_app(), client=(ip, 50000)).post(
                "/api/auth/forgot-password", json={"email": address})
    warnings = [r.getMessage() for r in caplog.records
                if "rate limiter holds" in r.getMessage()]
    # Both limiters pass 3 and then 6 keys: four warnings, no more.
    assert sorted(warnings) == sorted([
        "Password reset ip rate limiter holds 3 keys (longest key 12 characters)",
        "Password reset ip rate limiter holds 6 keys (longest key 12 characters)",
        "Password reset address rate limiter holds 3 keys (longest key 20 characters)",
        "Password reset address rate limiter holds 6 keys (longest key 20 characters)",
    ])
    for message in warnings:
        for key in addresses + ips:
            assert key not in message


# ── The stored token ─────────────────────────────────────────────────────────

def test_only_the_tokens_hash_is_stored(client, engine, mailer):
    uid, _ = _register(client)
    token = _ask_for_link(client, mailer)

    [row] = _rows(engine)
    assert row.user_info_id == uid
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert token not in (row.token_hash, row.email)
    assert row.email == ADDRESS


def test_the_token_is_long_and_random(client, mailer):
    _register(client)
    first = _ask_for_link(client, mailer)
    second = _ask_for_link(client, mailer)
    assert first != second
    assert len(first) >= 43


def test_asking_again_kills_the_previous_link(client, engine, mailer):
    _register(client)
    old = _ask_for_link(client, mailer)
    new = _ask_for_link(client, mailer)

    assert len(_rows(engine)) == 1
    assert _reset(client, old).status_code == 404
    assert _reset(client, new).status_code == 200


# ── reset-password ───────────────────────────────────────────────────────────

def test_a_token_works_once(client, mailer):
    _register(client)
    token = _ask_for_link(client, mailer)

    assert _reset(client, token).status_code == 200
    again = _reset(client, token, "another-one")
    assert again.status_code == 404
    assert again.json()["detail"] == INVALID
    assert _login(client, "n3w-password").status_code == 200


def test_an_unknown_token_gets_404(client):
    r = _reset(client, "nope")
    assert r.status_code == 404
    assert r.json()["detail"] == INVALID


@pytest.mark.parametrize("elapsed,works", [(59 * 60, True), (61 * 60, False)])
def test_a_token_expires_after_60_minutes(client, engine, mailer, monkeypatch,
                                         elapsed, works):
    now = [1_000_000.0]
    monkeypatch.setattr(reset_mod, "_clock", lambda: now[0])
    _register(client)
    token = _ask_for_link(client, mailer)

    now[0] += elapsed
    r = _reset(client, token)

    assert r.status_code == (200 if works else 404)
    assert _rows(engine) == []
    assert _login(client, PASSWORD).status_code == (401 if works else 200)


def test_a_token_for_an_address_the_account_no_longer_carries_fails(
        client, engine, mailer):
    uid, _ = _register(client)
    token = _ask_for_link(client, mailer)
    _set(engine, UserInfo, uid, email="moved@example.com")

    r = _reset(client, token)

    assert r.status_code == 404
    assert r.json()["detail"] == INVALID
    assert _rows(engine) == []
    assert _login(client, PASSWORD).status_code == 200


def test_reset_sets_the_password_and_verifies_the_address(client, engine, mailer):
    uid, _ = _register(client)
    _set(engine, LocalUser, _local_id(engine, uid), password_change_required=True)
    token = _ask_for_link(client, mailer)

    r = _reset(client, token)

    assert r.status_code == 200
    user = r.json()["user"]
    assert user["id"] == uid
    assert user["email_verified"] is True
    assert user["password_change_required"] is False
    assert _login(client, PASSWORD).status_code == 401
    login = _login(client, "n3w-password")
    assert login.status_code == 200
    assert login.json()["user"]["password_change_required"] is False
    with Session(engine) as sess:
        assert sess.get(UserInfo, uid).email_verified is True


def test_reset_ends_other_sessions_and_the_returned_token_works(client, mailer):
    _, old_session = _register(client)
    assert client.get("/api/auth/me", headers={
        "Authorization": f"Bearer {old_session}"}).status_code == 200
    token = _ask_for_link(client, mailer)

    r = _reset(client, token)
    new_session = r.json()["access_token"]

    stale = client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_session}"})
    assert stale.status_code == 401
    assert stale.headers["www-authenticate"] == SESSION_ENDED
    fresh = client.get("/api/auth/me", headers={"Authorization": f"Bearer {new_session}"})
    assert fresh.status_code == 200
    assert fresh.json()["email"] == ADDRESS


def test_an_empty_new_password_gets_422(client, mailer):
    _register(client)
    token = _ask_for_link(client, mailer)
    assert _reset(client, token, "").status_code == 422


def test_a_disabled_account_cannot_reset(client, engine, mailer):
    """Login refuses a disabled account, so a reset must not sign it in."""
    uid, _ = _register(client)
    token = _ask_for_link(client, mailer)
    _set(engine, LocalUser, _local_id(engine, uid), enabled=False)

    r = _reset(client, token)

    assert r.status_code == 404
    assert r.json()["detail"] == INVALID
    assert _rows(engine) == []


def test_a_passwordless_account_cannot_be_given_a_password(client, engine):
    uid = _passwordless(engine, "google", ADDRESS)
    with Session(engine) as sess:
        token = reset_mod.issue(sess, sess.get(UserInfo, uid))

    r = _reset(client, token)

    assert r.status_code == 404
    with Session(engine) as sess:
        assert sess.get(LocalUser, _local_id(engine, uid)).password_hash == b""


def test_a_token_spent_by_another_request_meanwhile_sets_nothing(
        client, engine, mailer, monkeypatch):
    """Two requests spending one token: the one that finds its row gone after
    the lookup must not set the password."""
    _register(client)
    token = _ask_for_link(client, mailer)
    real_consume = reset_mod.consume

    def _consume_then_lose_the_race(sess, tok):
        user = real_consume(sess, tok)
        with Session(engine) as other:
            for row in other.exec(select(PasswordReset)).all():
                other.delete(row)
            other.commit()
        return user

    monkeypatch.setattr(reset_mod, "consume", _consume_then_lose_the_race)

    assert _reset(client, token).status_code == 404
    assert _login(client, PASSWORD).status_code == 200


# ── Logs ─────────────────────────────────────────────────────────────────────

def test_no_log_holds_the_token_or_the_address(client, engine, mailer, caplog,
                                               monkeypatch):
    async def _boom(message):
        raise RuntimeError(f"relay refused {message.to}")

    with caplog.at_level(logging.DEBUG):
        _register(client)
        _passwordless(engine, "apple", "bob@example.com")
        token = _ask_for_link(client, mailer)
        _forgot(client, "bob@example.com")
        _forgot(client, "carol@example.com")
        for _ in range(reset_mod._ADDRESS_LIMIT):
            _forgot(client)
        _reset(client, token)
        _reset(client, token)
        # A failing relay, whose error quotes the recipient.
        monkeypatch.setattr(reset_mod, "get_email_service",
                            lambda: type("M", (), {"send": staticmethod(_boom)})())
        _forgot(client, "bob@example.com")

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "Password reset" in text  # the flow did log
    assert "Failed to send the password reset" in text
    for secret in (token, hashlib.sha256(token.encode()).hexdigest(),
                   ADDRESS, "bob@example.com", "carol@example.com"):
        assert secret not in text
