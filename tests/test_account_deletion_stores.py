"""Account deletion with App Store and Play subscriptions, and the store
routes wired into the app (#581, U6, D12).

Play subscriptions that may still renew are cancelled at Google before the
account lock and before anything is deleted; a failure refuses the deletion.
The server cannot cancel an App Store subscription: deletion goes ahead and
logs it. Every store row goes with the account, and a later notification for
one finds no account.

Drives the real ``api.router.app``, so the store routers are the ones
production registers. Google is a fake client; Apple a fake store. The
database is a file with WAL, as in production: a notification posted while
the deletion is between its cancel and its lock needs a second connection.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import logging
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

import api.billing as billing_api
import models.db as db_module
import src.admin.storage as storage_mod
import src.auth.account_deletion as deletion
from api.deps import get_current_user
from api.router import app
from models.billing import StoreSubscription, Subscription
from models.project_db import DBProject
from models.user import LocalUser, UserInfo
from src.billing import app_store as app_store_mod
from src.billing import play_store
from src.billing.app_store import VerifiedNotification, set_app_store
from src.billing.app_store_events import AUTO_RENEWABLE
from src.billing.gateway import GatewayError, set_gateway

FIXTURES = Path(__file__).parent / "fixtures" / "play"
PACKAGE = "com.traxjourney.app"
PRODUCT = "traxjourney.tier_2"
PLAY_TOKEN = "play-purchase-token-0123456789abcdef"
APPLE_ID = "2000000123456789"
FAR = 4_000_000_000.0


class FakePlay:
    """Google, as far as deletion and the push route ask it."""

    def __init__(self, engine, uid=None):
        self.engine = engine
        self.uid = uid
        self.resources: dict[str, dict] = {}
        self.log: list[tuple] = []
        self.fail_cancel: Exception | None = None
        self.fail_get: Exception | None = None
        self.rows_at_cancel: list[bool] = []
        self.after_cancel = None

    def cancel(self, product_id, token):
        self.log.append(("cancel", product_id, token))
        with Session(self.engine) as sess:
            self.rows_at_cancel.append(
                sess.get(UserInfo, self.uid) is not None
                and sess.exec(select(StoreSubscription)).first() is not None)
        if self.fail_cancel is not None:
            raise self.fail_cancel
        if self.after_cancel is not None:
            self.after_cancel()

    def get(self, token):
        self.log.append(("get", token))
        if self.fail_get is not None:
            raise self.fail_get
        # Unless a test says otherwise, what Google holds once it is cancelled.
        return copy.deepcopy(self.resources.get(token) or _resource("canceled_future"))

    def acknowledge(self, product_id, token):
        self.log.append(("acknowledge", product_id, token))

    def calls(self, name):
        return [c[1:] for c in self.log if c[0] == name]


def _resource(name: str, account_token: str = "") -> dict:
    """A recorded Play purchase, still running long after today."""
    resource = json.loads((FIXTURES / f"{name}.json").read_text())
    resource["lineItems"][0]["expiryTime"] = "2096-01-01T00:00:00Z"
    resource["externalAccountIdentifiers"] = {"obfuscatedExternalAccountId": account_token}
    return resource


@pytest.fixture(autouse=True)
def recheck_in_line(monkeypatch):
    """The re-check after the commit runs on its own thread in production
    (U6R2-1); here in line, so a test sees what it did when the call returns."""
    monkeypatch.setattr(deletion, "run_recheck", lambda target, *args: target(*args))


@pytest.fixture
def engine(monkeypatch, tmp_path):
    test_engine = db_module._make_engine(f"sqlite:///{(tmp_path / 'stores.db').as_posix()}")
    db_module._configure_sqlite(test_engine)
    monkeypatch.setattr(db_module, "engine", test_engine)
    monkeypatch.setattr(storage_mod, "_DATA_DIR", str(tmp_path))
    SQLModel.metadata.create_all(test_engine)
    for var in ("BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "APPLE_IAP_ISSUER_ID", "APPLE_IAP_KEY_ID", "APPLE_IAP_PRIVATE_KEY",
                "APPLE_APP_APPLE_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("BILLING_ENABLED", "1")
    monkeypatch.setenv("GOOGLE_PLAY_PACKAGE_NAME", PACKAGE)
    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", "{}")
    monkeypatch.setenv("GOOGLE_PUBSUB_AUDIENCE", "https://api.test/push")
    monkeypatch.setenv("GOOGLE_PUBSUB_SERVICE_ACCOUNT", "rtdn@test.iam")
    yield test_engine
    app.dependency_overrides.clear()
    set_gateway(None)
    play_store.set_client(None)
    set_app_store(None)
    test_engine.dispose()


def _seed(engine, rows=(), *, token="acct-token-1") -> int:
    """A user with a trip and the given ``StoreSubscription`` rows (dicts)."""
    with Session(engine) as sess:
        local = LocalUser(username=f"{token}@x.io")
        sess.add(local)
        sess.commit()
        sess.refresh(local)
        user = UserInfo(local_auth_id=local.id, email=f"{token}@x.io")
        sess.add(user)
        sess.commit()
        sess.refresh(user)
        uid = user.id
        sess.add(DBProject(user_info_id=uid, name="Trip"))
        sess.add(Subscription(user_info_id=uid, store_account_token=token))
        for row in rows:
            sess.add(StoreSubscription(user_info_id=uid, **{
                "plan": "tier_2", "status": "active",
                "current_period_end": FAR, **row}))
        sess.commit()
    return uid


def _play_row(**changes) -> dict:
    return {"store": "play", "external_id": PLAY_TOKEN, "product_id": PRODUCT,
            "environment": "production", **changes}


def _apple_row(**changes) -> dict:
    return {"store": "app_store", "external_id": APPLE_ID,
            "product_id": PRODUCT, "environment": "production", **changes}


def _install_play(engine, uid) -> FakePlay:
    fake = FakePlay(engine, uid)
    play_store.set_client(fake)
    return fake


def _delete_me(uid):
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": str(uid), "email": "u@x.io", "auth_provider": "local"}
    return TestClient(app).delete("/api/auth/me")


def _everything_present(engine, uid) -> bool:
    with Session(engine) as sess:
        return (sess.get(UserInfo, uid) is not None
                and sess.exec(select(StoreSubscription).where(
                    StoreSubscription.user_info_id == uid)).first() is not None
                and sess.exec(select(DBProject).where(
                    DBProject.user_info_id == uid)).first() is not None)


def _store_rows(engine, uid=None) -> list[StoreSubscription]:
    with Session(engine) as sess:
        query = select(StoreSubscription)
        if uid is not None:
            query = query.where(StoreSubscription.user_info_id == uid)
        return list(sess.exec(query).all())


def _push_play(monkeypatch, token=PLAY_TOKEN, notification_type=3):
    """Pub/Sub delivers a Real-time Developer Notification about *token*.
    The OIDC check is U4's and tested there; here it passes."""
    monkeypatch.setattr(play_store, "verify_push", lambda header: {})
    data = {"version": "1.0", "packageName": PACKAGE, "eventTimeMillis": "1800000000000",
            "subscriptionNotification": {"version": "1.0",
                                         "notificationType": notification_type,
                                         "purchaseToken": token,
                                         "subscriptionId": PRODUCT}}
    envelope = {"message": {"data": base64.b64encode(json.dumps(data).encode()).decode(),
                            "messageId": "4711"},
                "subscription": "projects/p/subscriptions/play-rtdn"}
    return TestClient(app).post("/api/billing/play/notifications", json=envelope,
                                headers={"Authorization": "Bearer t"})


# ── Play ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("row", [
    {},                                                 # renewing
    {"status": "past_due"},                             # in its grace period
    {"status": "unpaid"},                               # on hold
    {"status": "paused"},
    {"status": "incomplete"},                           # payment pending
    {"cancel_at_period_end": True},                     # may have been restored
])
def test_play_subscription_cancelled_before_deletion(engine, row):
    uid = _seed(engine, [_play_row(**row)])
    play = _install_play(engine, uid)

    res = _delete_me(uid)

    assert res.status_code == 200, res.text
    assert play.calls("cancel") == [(PRODUCT, PLAY_TOKEN)]
    assert play.rows_at_cancel == [True], "rows were deleted before the cancel"
    assert _store_rows(engine) == []
    with Session(engine) as sess:
        assert sess.get(UserInfo, uid) is None


@pytest.mark.parametrize("status", ["canceled", "incomplete_expired", "none"])
def test_play_subscription_that_is_over_is_not_asked_about(engine, status):
    uid = _seed(engine, [_play_row(status=status)])
    play = _install_play(engine, uid)

    res = _delete_me(uid)

    assert res.status_code == 200, res.text
    assert play.log == []
    assert _store_rows(engine) == []


@pytest.mark.parametrize("still", ["unreachable", "renewing"])
def test_play_cancel_failure_refuses_deletion_and_keeps_everything(engine, still):
    """Google refused, and reading the purchase back cannot show it stopped."""
    uid = _seed(engine, [_play_row(),
                         {"store": "stripe", "external_id": "sub_1",
                          "customer_id": "cus_1"}])
    play = _install_play(engine, uid)
    play.fail_cancel = play_store.PlayError("subscriptions.cancel: HTTP 500")
    if still == "unreachable":
        play.fail_get = play_store.PlayError("subscriptionsv2.get: timeout")
    else:
        play.resources[PLAY_TOKEN] = _resource("active")
    stripe_calls = []

    class Gateway:
        def __getattr__(self, name):
            stripe_calls.append(name)
            raise AssertionError(f"Stripe asked {name} after Play refused")

    set_gateway(Gateway())

    res = _delete_me(uid)

    assert res.status_code == 502
    assert res.json()["code"] == "subscription_cancel_failed"
    assert "not deleted" in res.json()["detail"]
    assert _everything_present(engine, uid)
    assert len(_store_rows(engine, uid)) == 2
    assert stripe_calls == []


@pytest.mark.parametrize("answer", ["canceled_future", "expired", "gone"])
def test_a_refused_cancel_of_a_purchase_that_will_not_renew_lets_it_through(
    engine, answer,
):
    """Cancelled already (in the Play Store, or by an earlier attempt), over,
    or no longer kept by Google: nothing is left to stop."""
    uid = _seed(engine, [_play_row()])
    play = _install_play(engine, uid)
    play.fail_cancel = play_store.InvalidPurchase("subscriptions.cancel: HTTP 400")
    if answer == "gone":
        play.fail_get = play_store.InvalidPurchase("subscriptionsv2.get: HTTP 410")
    else:
        play.resources[PLAY_TOKEN] = _resource(answer)

    res = _delete_me(uid)

    assert res.status_code == 200, res.text
    # Read back once when refused, once more after the commit (U6R1-1).
    assert play.calls("get") == [(PLAY_TOKEN,), (PLAY_TOKEN,)]
    assert play.calls("cancel") == [(PRODUCT, PLAY_TOKEN)]
    assert _store_rows(engine) == []


def test_a_key_that_does_not_load_refuses_with_502(engine, monkeypatch):
    uid = _seed(engine, [_play_row()])

    def broken():
        raise play_store.PlayError("service-account key does not load")

    monkeypatch.setattr(play_store, "get_client", broken)

    res = _delete_me(uid)

    assert res.status_code == 502
    assert res.json()["code"] == "subscription_cancel_failed"
    assert _everything_present(engine, uid)


def test_play_not_configured_with_a_live_subscription_refuses(engine, monkeypatch):
    """Selling through Play was switched off: the subscription cannot be
    stopped from here, and deleting would orphan it, as for Stripe."""
    monkeypatch.delenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON")
    uid = _seed(engine, [_play_row()])
    play = _install_play(engine, uid)

    res = _delete_me(uid)

    assert res.status_code == 409
    assert res.json()["code"] == "billing_unavailable"
    assert play.log == []
    assert _everything_present(engine, uid)


class TestOwnPlayCancellationDuringDeletion:
    """Google tells us about the cancel deletion just made, and the push can
    land before the deletion takes the lock. ``billing_changed`` must not
    refuse because of it (D12)."""

    @pytest.mark.parametrize("before", ["active", "past_due"])
    def test_the_cancellation_push_does_not_stop_the_deletion(
        self, engine, monkeypatch, before,
    ):
        # past_due: Google's cancel of a purchase in its grace period leaves
        # it CANCELED until the grace ends, stored as "active".
        uid = _seed(engine, [_play_row(status=before)])
        play = _install_play(engine, uid)
        play.resources[PLAY_TOKEN] = _resource("canceled_future")
        pushed = []
        play.after_cancel = lambda: pushed.append(_push_play(monkeypatch))

        res = _delete_me(uid)

        assert [r.json()["applied"] for r in pushed] == [True]
        assert res.status_code == 200, res.text
        assert _store_rows(engine) == []

    def test_a_purchase_renewing_again_still_stops_it(self, engine, monkeypatch):
        """Restored in the Play Store between the cancel and the lock: it
        would bill an account that no longer exists."""
        uid = _seed(engine, [_play_row(cancel_at_period_end=True)])
        play = _install_play(engine, uid)
        play.resources[PLAY_TOKEN] = _resource("active")
        pushed = []
        play.after_cancel = lambda: pushed.append(_push_play(monkeypatch))

        res = _delete_me(uid)

        assert [r.json()["applied"] for r in pushed] == [True]
        assert res.status_code == 409, res.text
        assert res.json()["code"] == "billing_changed"
        assert _everything_present(engine, uid)

    def test_a_new_play_purchase_still_stops_it(self, engine, monkeypatch):
        uid = _seed(engine, [_play_row()])
        play = _install_play(engine, uid)
        play.resources[PLAY_TOKEN] = _resource("canceled_future")
        play.resources["new-token-0000"] = _resource("active", "acct-token-1")
        pushed = []

        def push_both():
            pushed.append(_push_play(monkeypatch))
            pushed.append(_push_play(monkeypatch, token="new-token-0000",
                                     notification_type=4))

        play.after_cancel = push_both

        res = _delete_me(uid)

        assert [r.json()["applied"] for r in pushed] == [True, True]
        assert res.status_code == 409, res.text
        assert res.json()["code"] == "billing_changed"
        assert _everything_present(engine, uid)


class TestRestoredBeforeTheLock:
    """U6R1-1: restored in the Play Store between the deletion's cancel and
    its lock, the purchase reads as renewing — exactly what was settled — so
    the re-check cannot see it. It is read again after the commit."""

    def _restore_then_push(self, play, monkeypatch, pushed):
        def restore():
            play.resources[PLAY_TOKEN] = _resource("active")
            pushed.append(_push_play(monkeypatch))
            play.after_cancel = None
        play.after_cancel = restore

    def test_it_is_cancelled_again_after_the_commit(self, engine, monkeypatch, caplog):
        uid = _seed(engine, [_play_row()])
        play = _install_play(engine, uid)
        pushed = []
        self._restore_then_push(play, monkeypatch, pushed)

        with caplog.at_level(logging.INFO, logger="src.auth.account_deletion"):
            res = _delete_me(uid)

        assert [r.status_code for r in pushed] == [200]
        assert res.status_code == 200, res.text
        assert play.calls("cancel") == [(PRODUCT, PLAY_TOKEN)] * 2
        assert play.rows_at_cancel == [True, False], "the second after the commit"
        warnings = [r.getMessage() for r in caplog.records
                    if r.levelno == logging.WARNING and r.name == "src.auth.account_deletion"]
        assert len(warnings) == 1, warnings
        assert PLAY_TOKEN[-8:] in warnings[0] and str(uid) in warnings[0]
        assert PLAY_TOKEN not in warnings[0]

    @pytest.mark.parametrize("fails", ["cancel", "get"])
    def test_a_failure_is_an_error_and_the_deletion_still_done(
        self, engine, monkeypatch, caplog, fails,
    ):
        uid = _seed(engine, [_play_row()])
        play = _install_play(engine, uid)
        pushed = []
        self._restore_then_push(play, monkeypatch, pushed)
        real_cancel = play.cancel

        def cancel(product_id, token):
            real_cancel(product_id, token)
            # The first cancel went through; Google fails from here on.
            if fails == "cancel":
                play.fail_cancel = play_store.PlayError("subscriptions.cancel: HTTP 503")
            else:
                play.fail_get = play_store.PlayError("subscriptionsv2.get: timeout")

        play.cancel = cancel

        with caplog.at_level(logging.INFO, logger="src.auth.account_deletion"):
            res = _delete_me(uid)

        assert res.status_code == 200, res.text
        with Session(engine) as sess:
            assert sess.get(UserInfo, uid) is None
        errors = [r.getMessage() for r in caplog.records
                  if r.levelno == logging.ERROR and r.name == "src.auth.account_deletion"]
        assert len(errors) == 1, errors
        assert PLAY_TOKEN[-8:] in errors[0] and str(uid) in errors[0]
        assert PRODUCT in errors[0] and PLAY_TOKEN not in errors[0]
        if fails == "cancel":
            assert "GPA." in errors[0], "the order id finds it in the Play Console"

    @pytest.mark.parametrize("route", ["self", "admin"])
    def test_a_slow_google_does_not_hold_up_the_deletion(
        self, engine, monkeypatch, caplog, route,
    ):
        """U6R2-1: Google answering slowly after the commit must not keep the
        app waiting for a deletion that is already done."""
        started = []
        monkeypatch.setattr(deletion, "run_recheck", self._threads_kept(started))
        uid = _seed(engine, [_play_row()])
        play = _install_play(engine, uid)
        pushed = []
        self._restore_then_push(play, monkeypatch, pushed)
        released = threading.Event()
        real_get = play.get

        def slow_get(token):
            if pushed:  # after the restore: the re-check's read
                assert released.wait(10), "never released"
            return real_get(token)

        play.get = slow_get

        with caplog.at_level(logging.INFO, logger="src.auth.account_deletion"):
            if route == "self":
                res = _delete_me(uid)
            else:
                admin = _seed(engine, token="acct-admin")
                with Session(engine) as sess:
                    user = sess.get(UserInfo, admin)
                    user.is_admin = True
                    sess.add(user)
                    sess.commit()
                app.dependency_overrides[get_current_user] = lambda: {
                    "sub": str(admin), "email": "a@x.io", "auth_provider": "local"}
                res = TestClient(app).delete(f"/api/admin/users/{uid}")

            assert res.status_code == 200, res.text
            assert len(started) == 1 and started[0].is_alive(), "answered first"
            assert play.calls("cancel") == [(PRODUCT, PLAY_TOKEN)]
            released.set()
            started[0].join(10)

        assert not started[0].is_alive()
        assert play.calls("cancel") == [(PRODUCT, PLAY_TOKEN)] * 2
        assert any(r.levelno == logging.WARNING and PLAY_TOKEN[-8:] in r.getMessage()
                   for r in caplog.records if r.name == "src.auth.account_deletion")

    @staticmethod
    def _threads_kept(started):
        def run(target, *args):
            thread = deletion._start_daemon(target, *args)
            started.append(thread)
            return thread
        return run

    def test_one_that_stays_cancelled_is_left_alone(self, engine, caplog):
        uid = _seed(engine, [_play_row()])
        play = _install_play(engine, uid)

        with caplog.at_level(logging.INFO, logger="src.auth.account_deletion"):
            res = _delete_me(uid)

        assert res.status_code == 200, res.text
        assert play.calls("get") == [(PLAY_TOKEN,)]
        assert play.calls("cancel") == [(PRODUCT, PLAY_TOKEN)]
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING
                    and r.name == "src.auth.account_deletion"]


class _StripeDown:
    """Every Stripe call fails as when Stripe cannot be reached."""

    def __getattr__(self, name):
        def down(*args, **kwargs):
            raise GatewayError("provider down")
        return down


@pytest.mark.parametrize("in_window", [True, False])
def test_stripe_refusal_after_play_cancel_says_play_was_cancelled(engine, in_window):
    """U6R1-2: inside the withdrawal window the refusal comes from recording
    the withdrawal, outside it from the cancel; neither may claim that
    nothing was cancelled."""
    uid = _seed(engine, [_play_row(),
                         {"store": "stripe", "external_id": "sub_1",
                          "customer_id": "cus_1"}])
    with Session(engine) as sess:
        row = sess.exec(select(Subscription).where(
            Subscription.user_info_id == uid)).one()
        row.provider_customer_id = "cus_1"
        if in_window:
            row.contract_started_at = time.time() - 3600
            row.contract_subscription_id = "sub_1"
        sess.add(row)
        sess.commit()
    play = _install_play(engine, uid)
    set_gateway(_StripeDown())

    res = _delete_me(uid)

    assert res.status_code == 502
    body = res.json()
    assert body["code"] == ("refund_failed" if in_window else "subscription_cancel_failed")
    assert "Google Play subscription was cancelled" in body["detail"]
    assert "not deleted" in body["detail"]
    assert "nothing was" not in body["detail"]
    assert play.calls("cancel") == [(PRODUCT, PLAY_TOKEN)]
    assert _everything_present(engine, uid)


def test_stripe_refusal_after_a_refused_play_cancel_keeps_its_own_message(engine):
    """U6R2-2: Google refused the cancel of a purchase that had stopped
    already — this deletion cancelled nothing at Play, so it must not say so."""
    uid = _seed(engine, [_play_row(),
                         {"store": "stripe", "external_id": "sub_1",
                          "customer_id": "cus_1"}])
    play = _install_play(engine, uid)
    play.fail_cancel = play_store.InvalidPurchase("subscriptions.cancel: HTTP 400")
    set_gateway(_StripeDown())

    res = _delete_me(uid)

    assert res.status_code == 502
    assert res.json()["code"] == "subscription_cancel_failed"
    assert "Google Play" not in res.json()["detail"]
    assert "nothing was removed" in res.json()["detail"]
    assert _everything_present(engine, uid)


def test_stripe_refusal_without_play_keeps_its_own_message(engine):
    uid = _seed(engine, [{"store": "stripe", "external_id": "sub_1",
                          "customer_id": "cus_1"}])
    set_gateway(_StripeDown())

    res = _delete_me(uid)

    assert res.status_code == 502
    assert "Google Play" not in res.json()["detail"]
    assert "nothing was removed" in res.json()["detail"]


# ── App Store ────────────────────────────────────────────────────────────────

def test_app_store_subscription_does_not_block_deletion(engine, caplog):
    """No call to Apple — none exists — and no store configured needed."""
    uid = _seed(engine, [_apple_row()])
    asked = []

    class Apple:
        def __getattr__(self, name):
            asked.append(name)
            raise AssertionError(f"Apple asked {name}")

    set_app_store(Apple())

    with caplog.at_level(logging.INFO, logger="src.auth.account_deletion"):
        res = _delete_me(uid)

    assert res.status_code == 200, res.text
    assert asked == []
    assert _store_rows(engine) == []
    logged = [r.getMessage() for r in caplog.records
              if r.name == "src.auth.account_deletion" and r.levelno == logging.INFO]
    assert any("App Store subscription 23456789" in m for m in logged), logged
    assert not any(APPLE_ID in m for m in logged), "only the last 8 characters"


def test_app_store_subscription_appearing_during_deletion_stops_it(engine, monkeypatch):
    """The user was not warned about it: the retry shows the warning."""
    import src.auth.account_deletion as deletion

    uid = _seed(engine)
    real = deletion.cancel_play_subscriptions

    def then_bought(sess, user_info_id):
        out = real(sess, user_info_id)
        with Session(engine) as other:
            other.add(StoreSubscription(user_info_id=uid, **_apple_row(
                plan="tier_2", status="active", current_period_end=FAR)))
            other.commit()
        return out

    monkeypatch.setattr(deletion, "cancel_play_subscriptions", then_bought)

    res = _delete_me(uid)

    assert res.status_code == 409, res.text
    assert res.json()["code"] == "billing_changed"
    assert _everything_present(engine, uid)


# ── Rows, and what comes after ───────────────────────────────────────────────

def test_store_rows_removed_with_account(engine):
    uid = _seed(engine, [
        _play_row(status="canceled"),
        _apple_row(),
        {"store": "stripe", "external_id": "sub_old", "status": "canceled"},
    ])
    other = _seed(engine, [_play_row(external_id="someone-elses-token",
                                     status="canceled")], token="acct-token-2")

    res = _delete_me(uid)

    assert res.status_code == 200, res.text
    assert _store_rows(engine, uid) == []
    assert [r.external_id for r in _store_rows(engine, other)] == ["someone-elses-token"]


class _AppleNotifying:
    """An App Store whose notification checks out, about subscription
    ``APPLE_ID`` bought under ``token``; asking its status is a failure."""

    def __init__(self, token):
        self.token = token
        self.asked = []

    def verify_notification(self, signed):
        return VerifiedNotification(
            payload={"notificationType": "DID_RENEW", "notificationUUID": "n-1"},
            transaction={"type": AUTO_RENEWABLE, "originalTransactionId": APPLE_ID,
                         "appAccountToken": self.token},
            environment="production")

    def subscription_status(self, original_id, environment):
        self.asked.append(original_id)
        raise AssertionError("Apple asked about a subscription of no account")


@pytest.mark.parametrize("store", ["play", "app_store"])
def test_notification_after_deletion_is_200_and_writes_nothing(
    engine, monkeypatch, caplog, store,
):
    uid = _seed(engine, [_play_row(), _apple_row()])
    play = _install_play(engine, uid)
    apple = _AppleNotifying("acct-token-1")
    set_app_store(apple)
    assert _delete_me(uid).status_code == 200

    play.resources[PLAY_TOKEN] = _resource("canceled_future", "acct-token-1")
    with caplog.at_level(logging.INFO):
        if store == "play":
            res = _push_play(monkeypatch)
        else:
            res = TestClient(app).post("/api/billing/app-store/notifications",
                                       json={"signedPayload": "signed"})

    assert res.status_code == 200, res.text
    assert res.json() == {"received": True, "applied": False}
    assert _store_rows(engine) == []
    with Session(engine) as sess:
        assert sess.exec(select(Subscription)).first() is None
    assert apple.asked == []
    assert play.calls("acknowledge") == []
    assert any("matches no account" in r.getMessage() and r.levelno == logging.INFO
               for r in caplog.records)


# ── Wiring ───────────────────────────────────────────────────────────────────

def test_purchase_channels_reports_configured_stores(engine, monkeypatch):
    uid = _seed(engine)
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": str(uid), "email": "u@x.io", "auth_provider": "local"}
    client = TestClient(app)

    def channels():
        return client.get("/api/billing/me").json()["purchase_channels"]

    assert channels() == ["stripe", "play"]

    monkeypatch.setenv("APPLE_IAP_ISSUER_ID", "issuer")
    monkeypatch.setenv("APPLE_IAP_KEY_ID", "KEY123")
    monkeypatch.setenv("APPLE_IAP_PRIVATE_KEY", "-----BEGIN PRIVATE KEY-----\\nx")
    monkeypatch.setenv("APPLE_APP_APPLE_ID", "1234567890")
    monkeypatch.setattr(app_store_mod, "_cached", None)
    assert channels() == ["stripe", "app_store", "play"]

    # Each store as its own route sees it: incomplete configuration, not offered.
    monkeypatch.delenv("GOOGLE_PUBSUB_AUDIENCE")
    assert channels() == ["stripe", "app_store"]
    assert client.post("/api/billing/play/purchases", json={
        "product_id": PRODUCT, "purchase_token": "t"}).status_code == 404

    monkeypatch.delenv("APPLE_APP_APPLE_ID")
    assert channels() == ["stripe"]
    assert client.post("/api/billing/app-store/notifications",
                       json={"signedPayload": "x"}).status_code == 404

    monkeypatch.setenv("BILLING_ENABLED", "0")
    monkeypatch.setenv("APPLE_APP_APPLE_ID", "1234567890")
    monkeypatch.setenv("GOOGLE_PUBSUB_AUDIENCE", "https://api.test/push")
    assert channels() == []


def test_store_routes_are_registered():
    paths = set(app.openapi()["paths"])
    assert {"/api/billing/app-store/transactions",
            "/api/billing/app-store/notifications",
            "/api/billing/play/purchases",
            "/api/billing/play/notifications"} <= paths


# ── Stripe webhook body cap (U4R2-1) ─────────────────────────────────────────

def _asgi_webhook(headers, chunks, max_reads: int) -> tuple[int, int]:
    """POST to the Stripe webhook through ASGI, the body fed chunk by chunk.
    Fails if the route asks for more than ``max_reads`` chunks."""
    reads = 0
    sent = []

    async def receive():
        nonlocal reads
        if any(m["type"] == "http.response.start" for m in sent):
            # Answered: what is left is the middleware listening for the
            # client going away, not the route reading the body.
            return {"type": "http.disconnect"}
        reads += 1
        if reads > max_reads:
            raise AssertionError("the body was read past the cap")
        return {"type": "http.request", "body": next(chunks), "more_body": True}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "POST", "scheme": "http", "path": "/api/billing/webhook",
             "raw_path": b"/api/billing/webhook", "root_path": "",
             "query_string": b"", "headers": headers, "client": ("127.0.0.1", 1),
             "server": ("test", 80)}
    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    return start["status"], reads


class _UntouchedGateway:
    def __init__(self):
        self.asked = []

    def parse_webhook(self, payload, signature):
        self.asked.append("parse_webhook")
        raise AssertionError("the signature was checked on an oversized body")


def test_stripe_webhook_refuses_an_oversized_body_with_413(engine):
    gateway = _UntouchedGateway()
    set_gateway(gateway)
    chunk = b"x" * 16 * 1024
    cap_reads = billing_api._WEBHOOK_BODY_MAX // len(chunk) + 1

    status_, reads = _asgi_webhook(
        [(b"content-type", b"text/plain"), (b"stripe-signature", b"t=1,v1=x")],
        iter(lambda: chunk, None), max_reads=cap_reads)

    assert (status_, reads) == (413, cap_reads)
    assert gateway.asked == []


def test_stripe_webhook_declared_over_the_cap_is_413_before_reading(engine):
    # Not JSON: a JSON body is bounded earlier, by api.json_guard's own cap.
    gateway = _UntouchedGateway()
    set_gateway(gateway)

    status_, reads = _asgi_webhook(
        [(b"content-type", b"text/plain"),
         (b"content-length", str(billing_api._WEBHOOK_BODY_MAX + 1).encode())],
        iter(lambda: b"x", None), max_reads=0)

    assert (status_, reads) == (413, 0)
    assert gateway.asked == []


def test_stripe_webhook_at_the_cap_is_still_read(engine):
    seen = []

    class Gateway:
        def parse_webhook(self, payload, signature):
            seen.append(len(payload))
            return {}

    set_gateway(Gateway())
    body = b"{" + b" " * (billing_api._WEBHOOK_BODY_MAX - 2) + b"}"

    res = TestClient(app).post("/api/billing/webhook", content=body,
                               headers={"stripe-signature": "t=1,v1=x"})

    assert res.status_code == 200, res.text
    assert seen == [billing_api._WEBHOOK_BODY_MAX]
