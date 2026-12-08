"""A new account starts its trial at sign-up (#718, U2).

The trial grant is written in the three paths that create an account (e-mail
registration, Google and Apple sign-in), in the same commit as the profile,
and only while billing is on. Signing in again, the legacy branch of
``login`` and the seeded admin never write one, and a failure to write it
never fails the sign-up: the account then starts on Free.
"""
from __future__ import annotations

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

import api.auth as auth
import models.db as db_module
import src.auth.apple as apple
from models.billing import PlanGrant
from models.user import AppleToken, LocalUser, UserInfo
from src.admin.bootstrap import seed_admin
from src.billing import grants
from src.billing.grants import TRIAL, start_trial
from src.billing.plans import TIER_1, TIER_2

_DAY = 86400
GOOGLE_SUB = "google-sub-0123456789"
APPLE_SUB = "001234.0123456789abcdef0123456789abcdef.0042"


@pytest.fixture(autouse=True)
def _billing_on(monkeypatch):
    for var in ("BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY", "TRIAL_PLAN",
                "TRIAL_DAYS", "ADMIN_EMAILS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("BILLING_ENABLED", "1")


@pytest.fixture
def engine(tmp_path, monkeypatch):
    # File-backed, like production: the grant goes through a SAVEPOINT.
    eng = create_engine(
        f"sqlite:///{(tmp_path / 'trial.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(eng)
    monkeypatch.setattr(db_module, "engine", eng)
    yield eng
    eng.dispose()


@pytest.fixture
def client(engine):
    app = FastAPI()
    app.include_router(auth.router)
    return TestClient(app)


@pytest.fixture
def providers(monkeypatch):
    """Google and Apple stand-ins: every token verifies, every code redeems."""
    monkeypatch.setattr(auth, "_google_client_id", "client-123")
    monkeypatch.setattr(auth, "verify_oauth2_token", lambda *a, **kw: {
        "sub": GOOGLE_SUB, "email": "gina@example.com", "name": "Gina"})
    monkeypatch.setenv("APPLE_TEAM_ID", "TEAM123456")
    monkeypatch.setenv("APPLE_SIGNIN_KEY_ID", "KEY1234567")
    monkeypatch.setenv("APPLE_SIGNIN_PRIVATE_KEY", "-----BEGIN PRIVATE KEY-----\\nx\\n-----END PRIVATE KEY-----")
    monkeypatch.setenv("APPLE_BUNDLE_ID", "com.traxjourney.app")
    monkeypatch.setenv("APPLE_SERVICES_ID", "com.traxjourney.signin")
    monkeypatch.setenv("APPLE_REDIRECT_URI", "https://traxjourney.test/api/auth/apple/callback")
    identity = apple.AppleIdentity(sub=APPLE_SUB, email="k3x9q2@privaterelay.appleid.com",
                                   email_verified=True, is_private_email=True,
                                   aud="com.traxjourney.app")
    monkeypatch.setattr(apple, "verify_identity_token", lambda *a, **kw: identity)
    monkeypatch.setattr(apple, "client_secret", lambda *a, **kw: "client-secret-jwt")
    monkeypatch.setattr(apple, "exchange_code", lambda *a, **kw: "refresh-1")
    monkeypatch.setattr(apple, "revoke", lambda *a, **kw: True)


def _register(client):
    return client.post("/api/auth/register", json={
        "username": "alice@example.com", "password": "hunter2pass",
        "first_name": "Alice", "last_name": "Smith",
    })


def _google(client):
    return client.post("/api/auth/google", json={"id_token": "id-token"})


def _apple(client):
    return client.post("/api/auth/apple", json={
        "id_token": "id-token", "authorization_code": "auth-code", "nonce": "raw-nonce",
        "given_name": None, "family_name": None,
    })


def _password_login(client):
    return client.post("/api/auth/token", json={
        "username": "alice@example.com", "password": "hunter2pass"})


#: Each sign-up path, and how the same person signs in afterwards.
_PATHS = {
    "register": (_register, _password_login),
    "google": (_google, _google),
    "apple": (_apple, _apple),
}


def _grants(engine) -> list[PlanGrant]:
    with Session(engine) as sess:
        return list(sess.exec(select(PlanGrant)).all())


def _accounts(engine) -> list[UserInfo]:
    with Session(engine) as sess:
        return list(sess.exec(select(UserInfo)).all())


# ── Sign-up starts the trial ──────────────────────────────────────────────────

@pytest.mark.parametrize("path", sorted(_PATHS))
@pytest.mark.parametrize("plan,days", [(None, None), (TIER_1, 7)])
def test_sign_up_creates_one_trial(client, engine, providers, monkeypatch, path, plan, days):
    if plan is not None:
        monkeypatch.setenv("TRIAL_PLAN", plan)
        monkeypatch.setenv("TRIAL_DAYS", str(days))
    before = time.time()
    resp = _PATHS[path][0](client)
    after = time.time()
    assert resp.status_code in (200, 201), resp.text

    (grant,) = _grants(engine)
    assert grant.user_info_id == resp.json()["user"]["id"]
    assert grant.source == TRIAL
    assert grant.plan == (plan or TIER_2)
    assert before <= grant.starts_at <= after
    assert grant.ends_at - grant.starts_at == pytest.approx((days or 14) * _DAY, abs=1e-6)


@pytest.mark.parametrize("path", sorted(_PATHS))
def test_signing_in_again_leaves_the_trial_alone(client, engine, providers, path):
    sign_up, sign_in = _PATHS[path]
    assert sign_up(client).status_code in (200, 201)
    (first,) = _grants(engine)

    assert sign_in(client).status_code == 200

    (again,) = _grants(engine)
    assert (again.id, again.starts_at, again.ends_at) == (first.id, first.starts_at, first.ends_at)
    assert len(_accounts(engine)) == 1


# ── No trial ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", sorted(_PATHS))
@pytest.mark.parametrize("setting", [("BILLING_ENABLED", "0"), ("TRIAL_DAYS", "0")])
def test_no_trial_when_billing_or_trials_are_off(client, engine, providers, monkeypatch,
                                                 path, setting):
    monkeypatch.setenv(*setting)
    assert _PATHS[path][0](client).status_code in (200, 201)
    assert len(_accounts(engine)) == 1
    assert _grants(engine) == []


def test_legacy_login_branch_grants_no_trial(client, engine):
    """A LocalUser with no profile gets one on its first login: not a sign-up."""
    with Session(engine) as sess:
        sess.add(LocalUser(username="old@example.com",
                           password_hash=LocalUser.hash_password("hunter2pass"),
                           enabled=True))
        sess.commit()
    resp = client.post("/api/auth/token",
                       json={"username": "old@example.com", "password": "hunter2pass"})
    assert resp.status_code == 200
    assert len(_accounts(engine)) == 1
    assert _grants(engine) == []


@pytest.mark.parametrize("setting,warned", [
    (None, True),
    (("BILLING_ENABLED", "0"), False),
    (("TRIAL_DAYS", "0"), False),
], ids=["trials_on", "billing_off", "trials_off"])
def test_legacy_login_branch_warns_that_no_trial_started(client, engine, monkeypatch, caplog,
                                                         setting, warned):
    """A registration that died between its two commits ends up here: the
    profile is made at sign-in with no trial, and that must not be silent."""
    if setting is not None:
        monkeypatch.setenv(*setting)
    with Session(engine) as sess:
        sess.add(LocalUser(username="old@example.com",
                           password_hash=LocalUser.hash_password("hunter2pass"),
                           enabled=True))
        sess.commit()
    with caplog.at_level("WARNING", logger="api.auth"):
        resp = client.post("/api/auth/token",
                           json={"username": "old@example.com", "password": "hunter2pass"})
    assert resp.status_code == 200
    (account,) = _accounts(engine)
    assert _grants(engine) == []

    messages = [r.getMessage() for r in caplog.records
                if r.levelname == "WARNING" and "no trial was started" in r.getMessage()]
    if warned:
        assert len(messages) == 1
        assert f"account={account.id}" in messages[0]
        # Neither the username (the address) nor any part of it.
        assert "old" not in messages[0] and "example.com" not in messages[0]
    else:
        assert messages == []


def test_seeded_admin_gets_no_trial(client, engine):
    seed_admin()
    resp = client.post("/api/auth/token", json={"username": "admin", "password": "admin"})
    assert resp.status_code == 200
    assert len(_accounts(engine)) == 1
    assert _grants(engine) == []


# ── A failed grant never fails the sign-up ────────────────────────────────────

def _raises(sess, user_info_id, now=None):
    raise RuntimeError("grant store unavailable")


def _conflicts(sess, user_info_id, now=None):
    """Fails at the savepoint's flush, after rows were added to the session."""
    for _ in range(2):
        sess.add(PlanGrant(user_info_id=user_info_id, plan=TIER_2, source=TRIAL,
                           starts_at=0.0, ends_at=1.0))


@pytest.mark.parametrize("path", sorted(_PATHS))
@pytest.mark.parametrize("failure", [_raises, _conflicts], ids=["raises", "flush_fails"])
def test_failed_grant_still_signs_up_on_free(client, engine, providers, monkeypatch, caplog,
                                             path, failure):
    monkeypatch.setattr(grants, "start_trial", failure)
    with caplog.at_level("ERROR", logger="api.auth"):
        resp = _PATHS[path][0](client)

    assert resp.status_code in (200, 201), resp.text
    (account,) = _accounts(engine)
    assert account.id == resp.json()["user"]["id"]
    assert _grants(engine) == []
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert errors and f"account={account.id}" in errors[0].getMessage()


def test_failed_grant_keeps_the_apple_token(client, engine, providers, monkeypatch):
    """The Apple path is one commit: its token must survive a failed grant."""
    monkeypatch.setattr(grants, "start_trial", _conflicts)
    assert _apple(client).status_code == 200
    with Session(engine) as sess:
        (token,) = sess.exec(select(AppleToken)).all()
    assert token.refresh_token == "refresh-1"


# ── start_trial itself ────────────────────────────────────────────────────────

def test_start_trial_dates_come_from_now(engine):
    with Session(engine) as sess:
        sess.add(UserInfo(id=1, email="a@example.com", display_name="A"))
        sess.commit()
        grant = start_trial(sess, 1, now=1_000_000.0)
        assert grant is not None
        sess.commit()
        assert (grant.starts_at, grant.ends_at) == (1_000_000.0, 1_000_000.0 + 14 * _DAY)
        # Once per account, even after it has ended.
        assert start_trial(sess, 1, now=9_000_000.0) is None
    assert len(_grants(engine)) == 1
