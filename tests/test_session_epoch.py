"""Session epochs (#693, Decisions 4-6): what ends an account's other sessions.

Every token carries the account's ``session_epoch`` as ``sep``, and
``get_current_user`` accepts it only while the two match. A password change,
an admin reset and an account deletion end every other session. The epoch is
cached in process memory, so the cache's two rules are pinned here too: a
cached epoch never goes down, and a deleted account never comes back.

Every HTTP test runs twice: through the access-log middleware, whose decode
``get_current_user`` reuses, and on a bare app, where it decodes for itself.
"""
from __future__ import annotations

import secrets

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event
from sqlalchemy import update as sa_update
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import models.db as db_module
import src.admin.storage as storage_mod
from api.admin import router as admin_router
from api.auth import router as auth_router
from api.deps import _JWT_ALGORITHM, jwt_secret
from api.middleware import install_middleware
from api.share import router as share_router
from models.project_db import DBProject, DBShareVisit
from models.user import LocalUser, UserInfo
from src.auth import session_epoch

_SESSION_ENDED = 'Bearer error="invalid_token"'


@pytest.fixture
def engine(monkeypatch, tmp_path):
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", test_engine)
    # Account deletion removes data/users/<id>/: keep it in tmp_path.
    monkeypatch.setattr(storage_mod, "_DATA_DIR", str(tmp_path))
    SQLModel.metadata.create_all(test_engine)
    return test_engine


@pytest.fixture(params=["middleware", "bare"])
def client(request, engine):
    app = FastAPI()
    if request.param == "middleware":
        install_middleware(app)
    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(share_router)
    return TestClient(app)


def _mk_user(engine, email, *, is_admin=False) -> int:
    with Session(engine) as sess:
        local = LocalUser(username=email, password_hash=LocalUser.hash_password("pw"))
        sess.add(local)
        sess.commit()
        sess.refresh(local)
        ui = UserInfo(local_auth_id=local.id, email=email, display_name=email,
                      auth_provider="local", is_admin=is_admin)
        sess.add(ui)
        sess.commit()
        sess.refresh(ui)
        return ui.id


def _login(client, email, password="pw") -> str:
    resp = client.post("/api/auth/token", json={"username": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _auth(token) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _me(client, token):
    return client.get("/api/auth/me", headers=_auth(token))


def _hand_token(user_id: int, **claims) -> str:
    return jwt.encode({"sub": str(user_id), **claims}, jwt_secret(),
                      algorithm=_JWT_ALGORITHM)


def _bump_in_db(engine, user_id: int) -> int:
    with Session(engine) as sess:
        ui = sess.get(UserInfo, user_id)
        epoch = session_epoch.bump(sess, ui)
        sess.commit()
    session_epoch.remember(user_id, epoch)
    return epoch


# ── The token and the check ──────────────────────────────────────────────────

class TestTokenEpoch:
    def test_new_tokens_carry_the_epoch(self, engine, client):
        uid = _mk_user(engine, "a@e.com")
        _bump_in_db(engine, uid)
        token = _login(client, "a@e.com")
        assert jwt.decode(token, jwt_secret(), algorithms=[_JWT_ALGORITHM])["sep"] == 1
        assert _me(client, token).status_code == 200

    def test_a_token_without_sep_is_accepted_at_epoch_0(self, engine, client):
        uid = _mk_user(engine, "a@e.com")
        resp = _me(client, _hand_token(uid))
        assert resp.status_code == 200, resp.text

    def test_a_token_without_sep_is_refused_once_the_epoch_moved(self, engine, client):
        uid = _mk_user(engine, "a@e.com")
        _bump_in_db(engine, uid)
        assert _me(client, _hand_token(uid)).status_code == 401

    def test_an_old_sep_gets_401_with_the_session_ended_header(self, engine, client):
        uid = _mk_user(engine, "a@e.com")
        old = _login(client, "a@e.com")
        _bump_in_db(engine, uid)
        resp = _me(client, old)
        assert resp.status_code == 401
        assert resp.headers["www-authenticate"] == _SESSION_ENDED

    @pytest.mark.parametrize("token", [
        "garbage",
        jwt.encode({"sub": "1"}, "a-different-key" * 4, algorithm="HS256"),
    ], ids=["malformed", "forged"])
    def test_a_bad_token_gets_the_session_ended_header(self, engine, client, token):
        resp = _me(client, token)
        assert resp.status_code == 401
        assert resp.headers["www-authenticate"] == _SESSION_ENDED

    def test_an_expired_token_gets_the_session_ended_header(self, engine, client):
        uid = _mk_user(engine, "a@e.com")
        resp = _me(client, _hand_token(uid, exp=1))
        assert resp.status_code == 401
        assert resp.headers["www-authenticate"] == _SESSION_ENDED

    def test_an_unusable_sub_gets_401(self, engine, client):
        resp = _me(client, _hand_token("not-a-number"))
        assert resp.status_code == 401
        assert resp.headers["www-authenticate"] == _SESSION_ENDED

    def test_a_missing_header_keeps_httpbearers_own_401(self, engine, client):
        """Left as FastAPI produces it (unit step 5): a bare ``Bearer``, which
        the client does not read as a session ending."""
        resp = client.get("/api/auth/me")
        assert resp.status_code == 401
        assert resp.headers["www-authenticate"] == "Bearer"


# ── What ends sessions ───────────────────────────────────────────────────────

class TestChangePassword:
    def test_ends_other_sessions_and_returns_a_working_token(self, engine, client):
        _mk_user(engine, "a@e.com")
        this_device = _login(client, "a@e.com")
        other_device = _login(client, "a@e.com")
        assert _me(client, other_device).status_code == 200  # cached at epoch 0

        resp = client.post("/api/auth/change-password", headers=_auth(this_device),
                           json={"current_password": "pw", "new_password": "new-pw"})
        assert resp.status_code == 200, resp.text
        fresh = resp.json()["access_token"]

        assert _me(client, other_device).status_code == 401
        assert _me(client, this_device).status_code == 401
        assert _me(client, fresh).status_code == 200

    def test_a_wrong_current_password_ends_nothing(self, engine, client):
        """Its 401 is about the password, not the session: no header, no bump."""
        _mk_user(engine, "a@e.com")
        token = _login(client, "a@e.com")
        resp = client.post("/api/auth/change-password", headers=_auth(token),
                           json={"current_password": "wrong", "new_password": "x"})
        assert resp.status_code == 401
        assert "www-authenticate" not in resp.headers
        assert _me(client, token).status_code == 200


class TestAdminReset:
    def test_ends_the_targets_sessions_not_the_admins(self, engine, client):
        target = _mk_user(engine, "t@e.com")
        _mk_user(engine, "admin@e.com", is_admin=True)
        target_token = _login(client, "t@e.com")
        admin_token = _login(client, "admin@e.com")
        assert _me(client, target_token).status_code == 200  # cached at epoch 0

        resp = client.post(f"/api/admin/users/{target}/reset-password",
                           headers=_auth(admin_token))
        assert resp.status_code == 200, resp.text

        assert _me(client, target_token).status_code == 401
        assert _me(client, admin_token).status_code == 200
        # The temporary password signs the target in at the new epoch.
        fresh = _login(client, "t@e.com", resp.json()["temp_password"])
        assert _me(client, fresh).status_code == 200


class TestDeletion:
    def test_delete_me_ends_the_accounts_other_sessions(self, engine, client):
        _mk_user(engine, "a@e.com")
        deleting = _login(client, "a@e.com")
        other_device = _login(client, "a@e.com")
        assert _me(client, other_device).status_code == 200  # cached

        resp = client.delete("/api/auth/me", headers=_auth(deleting))
        assert resp.status_code == 200, resp.text

        assert _me(client, other_device).status_code == 401

    def test_admin_delete_ends_the_users_sessions(self, engine, client):
        target = _mk_user(engine, "t@e.com")
        _mk_user(engine, "admin@e.com", is_admin=True)
        target_token = _login(client, "t@e.com")
        admin_token = _login(client, "admin@e.com")
        assert _me(client, target_token).status_code == 200  # cached

        resp = client.delete(f"/api/admin/users/{target}", headers=_auth(admin_token))
        assert resp.status_code == 200, resp.text

        assert _me(client, target_token).status_code == 401
        assert _me(client, admin_token).status_code == 200

    def test_a_deleted_account_is_refused_after_a_restart(self, engine, client):
        """No tombstone (the cache was emptied), and no row: still refused."""
        _mk_user(engine, "a@e.com")
        deleting = _login(client, "a@e.com")
        other_device = _login(client, "a@e.com")
        client.delete("/api/auth/me", headers=_auth(deleting))
        session_epoch.reset()
        assert _me(client, other_device).status_code == 401


class TestUpdateMe:
    """PUT /auth/me mints a token from the row: it must never hand a session
    the bump was ending a token at the new epoch (review U1R1-1)."""

    def _name(self, engine, uid) -> str:
        with Session(engine) as sess:
            return sess.get(UserInfo, uid).display_name

    def _bump_row_only(self, engine, uid) -> None:
        """The bump committed, but after this request's dependency check: the
        cache still holds the old epoch."""
        with engine.begin() as conn:
            conn.execute(sa_update(UserInfo).where(UserInfo.id == uid)
                         .values(session_epoch=UserInfo.session_epoch + 1))

    def test_a_normal_update_returns_a_working_token(self, engine, client):
        uid = _mk_user(engine, "a@e.com")
        _bump_in_db(engine, uid)
        token = _login(client, "a@e.com")
        resp = client.put("/api/auth/me", headers=_auth(token), json={"display_name": "New"})
        assert resp.status_code == 200, resp.text
        fresh = resp.json()["access_token"]
        assert jwt.decode(fresh, jwt_secret(), algorithms=[_JWT_ALGORITHM])["sep"] == 1
        assert _me(client, fresh).status_code == 200
        assert self._name(engine, uid) == "New"

    def test_a_bump_before_the_write_refuses_and_writes_nothing(self, engine, client):
        uid = _mk_user(engine, "a@e.com")
        stale = _login(client, "a@e.com")
        assert _me(client, stale).status_code == 200  # cached at epoch 0
        self._bump_row_only(engine, uid)

        resp = client.put("/api/auth/me", headers=_auth(stale), json={"display_name": "Thief"})
        assert resp.status_code == 401
        assert resp.headers["www-authenticate"] == _SESSION_ENDED
        assert "access_token" not in resp.text
        assert self._name(engine, uid) == "a@e.com"

    def test_a_bump_after_the_commit_returns_no_token(self, engine, client):
        """The bump lands between the name's commit and the read the token
        would be minted from."""
        uid = _mk_user(engine, "a@e.com")
        stale = _login(client, "a@e.com")

        bumped = []

        def _bump_once(session):
            if not bumped:
                bumped.append(True)
                self._bump_row_only(engine, uid)

        sa_event.listen(OrmSession, "after_commit", _bump_once)
        try:
            resp = client.put("/api/auth/me", headers=_auth(stale),
                              json={"display_name": "Late"})
        finally:
            sa_event.remove(OrmSession, "after_commit", _bump_once)
        assert bumped
        assert self._name(engine, uid) == "Late"  # committed before the bump
        assert resp.status_code == 401
        assert resp.headers["www-authenticate"] == _SESSION_ENDED
        assert "access_token" not in resp.text


# ── The optional dependency ──────────────────────────────────────────────────

class TestOptionalUser:
    def _share(self, engine, owner_id) -> tuple[int, str]:
        token = secrets.token_urlsafe(16)  # the share caches key on it
        with Session(engine) as sess:
            proj = DBProject(user_info_id=owner_id, name="Trip", share_token=token)
            sess.add(proj)
            sess.commit()
            sess.refresh(proj)
            return proj.id, token

    def _registered_visitors(self, engine, project_id) -> list[int]:
        with Session(engine) as sess:
            return [v.user_info_id for v in sess.exec(
                select(DBShareVisit).where(
                    DBShareVisit.project_id == project_id,
                    DBShareVisit.visitor_type == "registered",
                )
            ).all()]

    def test_a_current_token_is_a_registered_visitor(self, engine, client):
        owner = _mk_user(engine, "o@e.com")
        visitor = _mk_user(engine, "v@e.com")
        project_id, share = self._share(engine, owner)
        resp = client.get(f"/api/share/{share}",
                          headers=_auth(_login(client, "v@e.com")))
        assert resp.status_code == 200, resp.text
        assert self._registered_visitors(engine, project_id) == [visitor]

    def test_a_stale_token_is_anonymous(self, engine, client):
        owner = _mk_user(engine, "o@e.com")
        visitor = _mk_user(engine, "v@e.com")
        project_id, share = self._share(engine, owner)
        stale = _login(client, "v@e.com")
        _bump_in_db(engine, visitor)

        resp = client.get(f"/api/share/{share}", headers=_auth(stale))
        assert resp.status_code == 200, resp.text
        assert self._registered_visitors(engine, project_id) == []


# ── The cache ────────────────────────────────────────────────────────────────

@pytest.fixture
def read_spy(monkeypatch):
    """Counts database reads; ``before_return`` runs between the read and the
    cache store, which is where a concurrent bump or deletion can land."""
    real = session_epoch._read_epoch
    spy = {"reads": 0, "before_return": None}

    def _read(user_id):
        value = real(user_id)
        spy["reads"] += 1
        if spy["before_return"] is not None:
            spy["before_return"](user_id)
        return value

    monkeypatch.setattr(session_epoch, "_read_epoch", _read)
    return spy


class TestCache:
    def test_reads_the_database_once_per_user(self, engine, client, read_spy):
        _mk_user(engine, "a@e.com")
        _mk_user(engine, "b@e.com")
        a, b = _login(client, "a@e.com"), _login(client, "b@e.com")
        for _ in range(3):
            assert _me(client, a).status_code == 200
            assert _me(client, b).status_code == 200
        assert read_spy["reads"] == 2

    def test_a_late_store_of_an_old_epoch_does_not_lower_it(self, engine):
        uid = _mk_user(engine, "a@e.com")
        session_epoch.remember(uid, 1)
        session_epoch._cache.store(uid, 0)  # the miss's store, landing late
        assert session_epoch.current_epoch(uid) == 1

    def test_a_bump_during_a_miss_wins(self, engine, read_spy):
        """The miss reads epoch 0; the bump commits and remembers 1 before the
        miss stores: the cache answers 1, so pre-bump tokens stay refused."""
        uid = _mk_user(engine, "a@e.com")
        read_spy["before_return"] = lambda user_id: _bump_in_db(engine, user_id)
        assert session_epoch.current_epoch(uid) == 1
        read_spy["before_return"] = None
        assert session_epoch.current_epoch(uid) == 1
        assert read_spy["reads"] == 1

    def test_after_forget_neither_a_late_store_nor_remember_revives(self, engine, client):
        uid = _mk_user(engine, "a@e.com")
        token = _login(client, "a@e.com")
        assert _me(client, token).status_code == 200  # cached at epoch 0
        session_epoch.forget(uid)
        session_epoch._cache.store(uid, 0)   # a miss that read the row earlier
        session_epoch.remember(uid, 0)       # a late remember
        assert session_epoch.current_epoch(uid) is None
        # The row still exists, so only the tombstone refuses it.
        assert _me(client, token).status_code == 401

    def test_a_tombstone_is_answered_from_memory(self, engine, read_spy):
        uid = _mk_user(engine, "a@e.com")
        session_epoch.forget(uid)
        assert session_epoch.current_epoch(uid) is None
        assert read_spy["reads"] == 0

    def test_a_deletion_during_a_miss_wins(self, engine, read_spy):
        uid = _mk_user(engine, "a@e.com")
        read_spy["before_return"] = session_epoch.forget
        assert session_epoch.current_epoch(uid) is None
        read_spy["before_return"] = None
        assert session_epoch.current_epoch(uid) is None

    def test_an_unknown_account_has_no_epoch(self, engine):
        assert session_epoch.current_epoch(999) is None


class TestBump:
    def test_two_bumps_on_one_loaded_row_end_on_distinct_epochs(self, engine):
        """The increment is done in SQL: two writers holding the same loaded
        row still move the epoch twice."""
        uid = _mk_user(engine, "a@e.com")
        with Session(engine) as s1, Session(engine) as s2:
            u1, u2 = s1.get(UserInfo, uid), s2.get(UserInfo, uid)
            assert session_epoch.bump(s1, u1) == 1
            s1.commit()
            assert session_epoch.bump(s2, u2) == 2
            s2.commit()
        with Session(engine) as sess:
            assert sess.get(UserInfo, uid).session_epoch == 2
