"""Google Play purchase and notification routes (#581, D7, D10, R1-4).

The router is mounted on an app of its own (U6 registers it). Google is a fake
client; the push's OIDC token is a real JWT, signed with a key generated here
and checked by google-auth itself — only fetching Google's certificates is
replaced.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import logging
import time
import types
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.auth import crypt
from google.auth import jwt as google_jwt
from google.oauth2 import id_token as google_id_token
from sqlmodel import Session, SQLModel, select

import api.billing_play as billing_play
import models.db as db_module
import src.admin.storage as storage_mod
from api.deps import get_current_user
from models.billing import StoreSubscription, Subscription
from models.user import LocalUser, UserInfo
from src.billing import play_store
from src.billing.entitlements import plan_for
from src.billing.plans import TIER_1, TIER_2, TIER_3

FIXTURES = Path(__file__).parent / "fixtures" / "play"
PACKAGE = "com.traxjourney.app"
AUDIENCE = "https://api.test/api/billing/play/notifications"
PUSHER = "rtdn@traxjourney.iam.gserviceaccount.com"
TOKEN_1 = "11111111-1111-4111-8111-111111111111"
TOKEN_2 = "22222222-2222-4222-8222-222222222222"
PURCHASE = "purchase-token-for-tests-abcdefgh"
FUTURE = 1_802_678_400.123  # the fixtures' expiry


def _resource(name: str, account_token: str | None = TOKEN_1, **changes) -> dict:
    resource = json.loads((FIXTURES / f"{name}.json").read_text())
    if account_token is None:
        resource.pop("externalAccountIdentifiers", None)
    else:
        resource["externalAccountIdentifiers"] = {
            "obfuscatedExternalAccountId": account_token}
    resource.update(changes)
    return resource


class FakePlay:
    """Answers ``get`` from ``resources``; records every call in order."""

    def __init__(self):
        self.resources: dict[str, dict] = {}
        self.log: list[tuple] = []
        self.fail_get: Exception | None = None
        self.fail_ack: Exception | None = None
        self.on_get = None

    def get(self, token):
        self.log.append(("get", token))
        if self.fail_get is not None:
            raise self.fail_get
        answer = copy.deepcopy(self.resources[token])
        if self.on_get is not None:
            hook, self.on_get = self.on_get, None
            hook()
        return answer

    def acknowledge(self, product_id, token):
        self.log.append(("acknowledge", product_id, token))
        if self.fail_ack is not None:
            raise self.fail_ack

    def cancel(self, product_id, token):
        self.log.append(("cancel", product_id, token))

    def calls(self, name):
        return [c[1:] for c in self.log if c[0] == name]


@pytest.fixture
def engine(monkeypatch, tmp_path):
    test_engine = db_module._make_engine(
        f"sqlite:///{(tmp_path / 'play.db').as_posix()}")
    db_module._configure_sqlite(test_engine)
    monkeypatch.setattr(db_module, "engine", test_engine)
    monkeypatch.setattr(storage_mod, "_DATA_DIR", str(tmp_path))
    SQLModel.metadata.create_all(test_engine)
    for var in ("BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("BILLING_ENABLED", "1")
    monkeypatch.setenv("GOOGLE_PLAY_PACKAGE_NAME", PACKAGE)
    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", "{}")
    monkeypatch.setenv("GOOGLE_PUBSUB_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("GOOGLE_PUBSUB_SERVICE_ACCOUNT", PUSHER)
    with Session(test_engine) as sess:
        for uid, token in ((1, TOKEN_1), (2, TOKEN_2)):
            local = LocalUser(username=f"u{uid}@x.io")
            sess.add(local)
            sess.commit()
            sess.refresh(local)
            sess.add(UserInfo(id=uid, local_auth_id=local.id,
                              email=f"u{uid}@x.io", display_name=f"U{uid}"))
            sess.add(Subscription(user_info_id=uid, store_account_token=token))
        sess.commit()
    yield test_engine
    test_engine.dispose()


@pytest.fixture
def play():
    fake = FakePlay()
    play_store.set_client(fake)
    yield fake
    play_store.set_client(None)


@pytest.fixture
def signer(monkeypatch):
    """Sign push tokens with a key of ours, which google-auth then trusts."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    monkeypatch.setattr(google_id_token, "_fetch_certs",
                        lambda request, url: {"k1": public})
    return crypt.RSASigner.from_string(pem, key_id="k1")


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(billing_play.router)
    return app


def _client(uid=1) -> TestClient:
    app = _app()
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": str(uid), "email": f"u{uid}@x.io", "auth_provider": "local"}
    return TestClient(app)


def _jwt(signer, **claims) -> str:
    now = int(time.time())
    payload = {"iss": "https://accounts.google.com", "aud": AUDIENCE,
               "iat": now, "exp": now + 3600, "sub": "1234567890",
               "email": PUSHER, "email_verified": True, **claims}
    return google_jwt.encode(signer, payload).decode()


def _envelope(token=PURCHASE, notification_type=2, data=None) -> dict:
    data = data or {
        "version": "1.0", "packageName": PACKAGE, "eventTimeMillis": "1800000000000",
        "subscriptionNotification": {"version": "1.0",
                                     "notificationType": notification_type,
                                     "purchaseToken": token,
                                     "subscriptionId": "traxjourney.tier_2"}}
    return {"message": {"data": base64.b64encode(json.dumps(data).encode()).decode(),
                        "messageId": "4711"},
            "subscription": "projects/p/subscriptions/play-rtdn"}


def _push(signer, envelope=None, token=None):
    headers = {"Authorization": f"Bearer {token or _jwt(signer)}"}
    return TestClient(_app()).post("/api/billing/play/notifications",
                                   json=envelope or _envelope(), headers=headers)


def _buy(uid=1, token=PURCHASE, product="traxjourney.tier_2"):
    return _client(uid).post("/api/billing/play/purchases",
                             json={"product_id": product, "purchase_token": token})


def _rows(engine) -> list[StoreSubscription]:
    with Session(engine) as sess:
        return list(sess.exec(select(StoreSubscription)).all())


def _row(engine, token=PURCHASE) -> StoreSubscription | None:
    with Session(engine) as sess:
        return sess.exec(select(StoreSubscription).where(
            StoreSubscription.store == "play",
            StoreSubscription.external_id == token)).first()


# ── Push authentication ───────────────────────────────────────────────────────

def test_push_without_valid_token_is_401(engine, play, signer):
    play.resources[PURCHASE] = _resource("active_ack_pending")
    client = TestClient(_app())
    url = "/api/billing/play/notifications"
    assert client.post(url, json=_envelope()).status_code == 401
    assert client.post(url, json=_envelope(),
                       headers={"Authorization": "Bearer not.a.jwt"}).status_code == 401
    assert client.post(url, json=_envelope(),
                       headers={"Authorization": "Basic abc"}).status_code == 401
    # Signed by a key Google's certificates do not hold.
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = crypt.RSASigner.from_string(
        other.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()), key_id="k1")
    assert _push(signer, token=_jwt(forged)).status_code == 401
    # Right key, wrong sender; sender's email not verified; not Google's issuer.
    assert _push(signer, token=_jwt(signer, email="x@evil.test")).status_code == 401
    assert _push(signer, token=_jwt(signer, email_verified=False)).status_code == 401
    assert _push(signer, token=_jwt(signer, iss="https://evil.test")).status_code == 401
    assert play.log == []
    assert _rows(engine) == []


def test_push_with_wrong_audience_is_401(engine, play, signer):
    play.resources[PURCHASE] = _resource("active_ack_pending")
    response = _push(signer, token=_jwt(signer, aud="https://elsewhere.test/hook"))
    assert response.status_code == 401
    assert play.log == []
    assert _rows(engine) == []


# ── Purchases ─────────────────────────────────────────────────────────────────

def test_purchase_binds_and_acknowledges(engine, play):
    play.resources[PURCHASE] = _resource("active_ack_pending")
    response = _buy()
    assert response.status_code == 200, response.text
    me = response.json()
    assert (me["plan"], me["store"], me["status"]) == (TIER_2, "play", "active")
    assert me["subscriptions"][0]["product_id"] == "traxjourney.tier_2"
    row = _row(engine)
    assert row.user_info_id == 1
    assert (row.plan, row.status, row.environment) == (TIER_2, "active", "production")
    assert row.customer_id == ""
    assert play.calls("acknowledge") == [("traxjourney.tier_2", PURCHASE)]
    # Recorded before it was acknowledged: never acknowledge what we lost.
    assert [c[0] for c in play.log] == ["get", "acknowledge"]


def test_already_acknowledged_is_not_acknowledged_again(engine, play):
    play.resources[PURCHASE] = _resource("active")
    assert _buy().status_code == 200
    assert _row(engine).status == "active"
    assert play.calls("acknowledge") == []


def test_pending_payment_is_recorded_but_not_acknowledged(engine, play):
    play.resources[PURCHASE] = _resource("pending")
    me = _buy().json()
    assert me["plan"] == "free"
    assert _row(engine).status == "incomplete"
    assert play.calls("acknowledge") == []


def test_purchase_without_account_token_binds_to_caller(engine, play):
    play.resources[PURCHASE] = _resource("active", account_token=None)
    assert _buy(uid=2).status_code == 200
    assert _row(engine).user_info_id == 2


def test_obfuscated_id_of_another_account_is_409(engine, play):
    play.resources[PURCHASE] = _resource("active_ack_pending", account_token=TOKEN_2)
    response = _buy(uid=1)
    assert response.status_code == 409
    assert response.json() == {
        "detail": "This purchase belongs to another TraxJourney account.",
        "code": "owned_by_other_account"}
    assert _rows(engine) == []
    assert play.calls("acknowledge") == []


def test_row_of_another_account_is_409(engine, play):
    play.resources[PURCHASE] = _resource("active", account_token=None)
    assert _buy(uid=2).status_code == 200
    response = _buy(uid=1)
    assert response.status_code == 409
    assert response.json()["code"] == "owned_by_other_account"
    assert _row(engine).user_info_id == 2


def test_token_of_deleted_account_binds_to_caller(engine, play):
    with Session(engine) as sess:
        sess.add(UserInfo(id=3, email="gone@x.io", display_name="Gone"))
        sess.add(Subscription(user_info_id=3, store_account_token="gone-token"))
        sess.commit()
        sess.delete(sess.get(UserInfo, 3))
        sess.commit()
    play.resources[PURCHASE] = _resource("active", account_token="gone-token")
    assert _buy(uid=1).status_code == 200
    assert _row(engine).user_info_id == 1


def test_upgrade_cancels_the_linked_row(engine, play):
    old = "old-token-tier-1-aaaaaaaa"
    play.resources[old] = _resource("active", lineItems=[{
        "productId": "traxjourney.tier_1", "expiryTime": "2027-02-15T08:00:00.123Z"}])
    assert _buy(token=old, product="traxjourney.tier_1").status_code == 200
    assert _row(engine, old).plan == TIER_1

    play.resources[PURCHASE] = _resource("upgrade_linked")
    me = _buy(product="traxjourney.tier_3").json()
    assert me["plan"] == TIER_3
    new_row, old_row = _row(engine), _row(engine, old)
    assert (new_row.plan, new_row.status) == (TIER_3, "active")
    assert (old_row.plan, old_row.status) == (TIER_1, "canceled")
    assert old_row.current_period_end == pytest.approx(FUTURE)  # kept
    assert me["duplicate"] is False
    assert play.calls("acknowledge") == [("traxjourney.tier_3", PURCHASE)]


def test_fetch_started_earlier_does_not_overwrite_later(engine, play, monkeypatch):
    clock = iter(float(t) for t in range(1_800_000_000, 1_800_000_100))
    monkeypatch.setattr(billing_play, "time", types.SimpleNamespace(
        time=lambda: next(clock)))
    play.resources[PURCHASE] = _resource("active")

    def later_read_lands_first():
        # Meanwhile the user cancels, and a read started after ours is applied.
        play.resources[PURCHASE] = _resource("canceled_future")
        billing_play.play_purchase(
            billing_play.PlayPurchaseBody(product_id="traxjourney.tier_2",
                                          purchase_token=PURCHASE),
            {"sub": "1", "email": "u1@x.io", "auth_provider": "local"})

    play.on_get = later_read_lands_first
    assert _buy().status_code == 200
    row = _row(engine)
    assert (row.status, row.cancel_at_period_end) == ("active", True)
    assert row.last_event_at == 1_800_000_001.0


def test_invalid_purchase_token_is_400_and_writes_nothing(engine, play):
    play.fail_get = play_store.InvalidPurchase("HTTP 410")
    assert _buy().status_code == 400
    assert _rows(engine) == []


def test_store_down_is_502_and_writes_nothing(engine, play, signer):
    play.fail_get = play_store.PlayError("HTTP 503")
    assert _buy().status_code == 502
    assert _push(signer).status_code == 502
    assert _rows(engine) == []
    assert play.calls("acknowledge") == []


def test_acknowledge_failure_is_502_and_the_retry_acknowledges(engine, play):
    play.resources[PURCHASE] = _resource("active_ack_pending")
    play.fail_ack = play_store.PlayError("HTTP 503")
    assert _buy().status_code == 502
    assert _row(engine).status == "active"  # recorded: Google has charged
    play.fail_ack = None
    assert _buy().status_code == 200
    assert len(play.calls("acknowledge")) == 2


def test_unknown_state_is_502_and_writes_nothing(engine, play):
    play.resources[PURCHASE] = _resource("unknown_state")
    assert _buy().status_code == 502
    assert _rows(engine) == []


# ── Notifications ─────────────────────────────────────────────────────────────

def test_notification_acknowledges_bound_pending_purchase(engine, play, signer):
    # The app was killed after paying: only the notification knows.
    play.resources[PURCHASE] = _resource("active_ack_pending")
    response = _push(signer)
    assert response.status_code == 200
    assert response.json() == {"received": True, "applied": True}
    assert _row(engine).user_info_id == 1
    assert play.calls("acknowledge") == [("traxjourney.tier_2", PURCHASE)]


def test_notification_does_not_acknowledge_unbound_purchase(engine, play, signer, caplog):
    play.resources[PURCHASE] = _resource("active_ack_pending", account_token=None)
    with caplog.at_level(logging.INFO):
        response = _push(signer)
    assert response.status_code == 200
    assert response.json()["applied"] is False
    assert _rows(engine) == []
    assert play.calls("acknowledge") == []
    assert "matches no account" in caplog.text
    assert PURCHASE not in caplog.text


@pytest.mark.parametrize("name, level", [
    ("active", logging.WARNING),            # renewing: may bill a deleted account
    ("in_grace_period", logging.WARNING),
    ("canceled_future", logging.INFO),      # will not renew
    ("expired", logging.INFO),
])
def test_unbound_purchase_still_renewing_is_a_warning(engine, play, signer, caplog,
                                                      name, level):
    # U6R1-1: not cancelled (it may be another deployment's), but looked at.
    play.resources[PURCHASE] = _resource(name, account_token="no-such-account")
    with caplog.at_level(logging.INFO, logger="api.billing_play"):
        response = _push(signer)
    assert response.json() == {"received": True, "applied": False}
    assert play.calls("cancel") == []
    [record] = [r for r in caplog.records if "matches no account" in r.getMessage()]
    assert record.levelno == level
    assert PURCHASE[-8:] in record.getMessage() and PURCHASE not in record.getMessage()


def test_notification_updates_the_recorded_row(engine, play, signer):
    play.resources[PURCHASE] = _resource("active", account_token=None)
    assert _buy(uid=2).status_code == 200
    play.resources[PURCHASE] = _resource("canceled_future", account_token=None)
    assert _push(signer).json()["applied"] is True
    row = _row(engine)
    assert (row.user_info_id, row.status, row.cancel_at_period_end) == (2, "active", True)


def test_revocation_ends_the_plan_at_once(engine, play, signer):
    play.resources[PURCHASE] = _resource("active")
    assert _buy().json()["plan"] == TIER_2
    play.resources[PURCHASE] = _resource("revoked")
    assert _push(signer, _envelope(notification_type=12)).status_code == 200
    row = _row(engine)
    assert row.status == "canceled"
    # Ended no later than the read, though the expiry is a month away.
    assert row.current_period_end <= time.time()
    with Session(engine) as sess:
        assert plan_for(sess, 1) == "free"


def test_test_notification_is_200(engine, play, signer):
    data = json.loads((FIXTURES / "rtdn_test.json").read_text())
    response = _push(signer, _envelope(data=data))
    assert response.status_code == 200
    assert play.log == []


def test_foreign_package_notification_is_ignored(engine, play, signer):
    data = json.loads((FIXTURES / "rtdn_foreign_package.json").read_text())
    assert _push(signer, _envelope(data=data)).json()["applied"] is False
    assert play.log == []


def test_notification_for_purchase_google_no_longer_keeps_is_200(engine, play, signer):
    play.fail_get = play_store.InvalidPurchase("HTTP 410")
    response = _push(signer)
    assert response.status_code == 200
    assert response.json()["applied"] is False


# ── Configuration ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("unset", [
    "GOOGLE_PLAY_PACKAGE_NAME", "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON",
    "GOOGLE_PUBSUB_AUDIENCE", "GOOGLE_PUBSUB_SERVICE_ACCOUNT", "BILLING_ENABLED",
])
def test_routes_404_when_not_configured(engine, play, signer, monkeypatch, unset):
    if unset == "BILLING_ENABLED":
        monkeypatch.setenv("BILLING_ENABLED", "0")
    else:
        monkeypatch.delenv(unset)
    play.resources[PURCHASE] = _resource("active_ack_pending")
    assert _buy().status_code == 404
    assert _push(signer).status_code == 404
    assert play.log == []
    assert _rows(engine) == []


# ── U4R1 ──────────────────────────────────────────────────────────────────────

def test_push_token_is_checked_off_the_event_loop(engine, play, signer, monkeypatch):
    # Checking it fetches Google's certificates: on the loop, every push would
    # stall every async route meanwhile (U4R1-1).
    seen = []
    real = play_store.verify_push

    def recording(header):
        try:
            asyncio.get_running_loop()
            seen.append("event loop")
        except RuntimeError:
            seen.append("worker thread")
        return real(header)

    monkeypatch.setattr(play_store, "verify_push", recording)
    play.resources[PURCHASE] = _resource("active")
    assert _push(signer).status_code == 200
    assert seen == ["worker thread"]
    # Still checked before anything is read from Google.
    assert _push(signer, token=_jwt(signer, aud="https://x.test")).status_code == 401
    assert len(play.calls("get")) == 1


def test_certificate_fetch_has_a_bounded_timeout(monkeypatch):
    seen = {}

    class _Session:
        def request(self, method, url, **kwargs):
            seen["timeout"] = kwargs.get("timeout")
            return types.SimpleNamespace(status_code=200, headers={}, content=b"{}")

        def close(self):
            pass

    def fetch(request, url):
        request(url, method="GET")
        raise ValueError("stop here")

    monkeypatch.setattr(google_id_token, "_fetch_certs", fetch)
    monkeypatch.setattr(play_store, "_certs_session", lambda: _Session())
    monkeypatch.setenv("GOOGLE_PUBSUB_AUDIENCE", AUDIENCE)
    with pytest.raises(play_store.PushRejected):
        play_store.verify_push("Bearer a.b.c")
    assert 0 < seen["timeout"] <= 15


def test_acknowledge_refused_but_already_acknowledged_is_success(engine, play):
    # The push acknowledged it first; Google refuses ours (U4R1-2).
    play.resources[PURCHASE] = _resource("active_ack_pending")
    play.fail_ack = play_store.InvalidPurchase("HTTP 400")

    def the_push_acknowledges_meanwhile():
        play.resources[PURCHASE] = _resource("active")

    play.on_get = the_push_acknowledges_meanwhile
    response = _buy()
    assert response.status_code == 200, response.text
    assert response.json()["plan"] == TIER_2
    assert [c[0] for c in play.log] == ["get", "acknowledge", "get"]


def test_acknowledge_refused_and_still_pending_is_502(engine, play):
    play.resources[PURCHASE] = _resource("active_ack_pending")
    play.fail_ack = play_store.InvalidPurchase("HTTP 400")
    assert _buy().status_code == 502
    assert _row(engine).status == "active"
    assert [c[0] for c in play.log] == ["get", "acknowledge", "get"]


# ── U4R2 ──────────────────────────────────────────────────────────────────────

def _asgi_push(headers: list[tuple[bytes, bytes]], chunks, max_reads: int) -> tuple[int, int]:
    """POST to the push route through ASGI, the body fed chunk by chunk.

    Fails the request if the route asks for more than ``max_reads`` chunks:
    an endless body must be refused, not buffered. Returns (status, reads).
    """
    reads = 0
    sent = []

    async def receive():
        nonlocal reads
        reads += 1
        if reads > max_reads:
            raise AssertionError("the body was read past the cap")
        return {"type": "http.request", "body": next(chunks), "more_body": True}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "POST", "scheme": "http", "path": "/api/billing/play/notifications",
             "raw_path": b"/api/billing/play/notifications", "root_path": "",
             "query_string": b"", "headers": headers, "client": ("127.0.0.1", 1),
             "server": ("test", 80)}
    asyncio.run(_app()(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    return start["status"], reads


def test_endless_body_is_413_without_reading_it_all(engine, play, monkeypatch):
    # Anonymous, not JSON, and endless: refused once past the cap, before the
    # token is checked or Google is asked (U4R2-1).
    checked = []
    monkeypatch.setattr(play_store, "verify_push", lambda h: checked.append(h))
    chunk = b"x" * 16 * 1024
    cap_reads = billing_play._PUSH_BODY_MAX // len(chunk) + 1
    status_, reads = _asgi_push([(b"content-type", b"text/plain")],
                                iter(lambda: chunk, None), max_reads=cap_reads)
    assert status_ == 413
    assert reads == cap_reads
    assert checked == [] and play.log == []


def test_content_length_over_the_cap_is_413_before_reading(engine, play, monkeypatch):
    checked = []
    monkeypatch.setattr(play_store, "verify_push", lambda h: checked.append(h))
    status_, reads = _asgi_push(
        [(b"content-type", b"text/plain"), (b"content-length", b"1000000000")],
        iter(lambda: b"x", None), max_reads=0)
    assert (status_, reads) == (413, 0)
    assert checked == [] and play.log == []


def test_small_push_still_applies_after_the_cap(engine, play, signer):
    play.resources[PURCHASE] = _resource("active_ack_pending")
    response = _push(signer)
    assert response.status_code == 200
    assert response.json() == {"received": True, "applied": True}
