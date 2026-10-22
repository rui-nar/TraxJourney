"""App Store purchase and notification routes (#581, U3).

Payloads are signed for real, offline: the tests make a certificate chain
shaped like Apple's (root → intermediate with Apple's WWDR marker → leaf with
the App Store signing marker), give its root to Apple's library in place of
the vendored one, and sign the decoded fixtures of
``tests/fixtures/app_store/`` with the leaf. The library's own checks — chain,
signature, bundle id, app id, environment — are what runs. Only the App Store
Server API is a fake, answering from what each test says Apple holds.

The router is mounted on an app of its own: ``api/router.py`` registers it
in U6.
"""
from __future__ import annotations

import base64
import copy
import datetime
import hashlib
import json
import logging
import uuid
from pathlib import Path

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509 import ocsp
from cryptography.x509.oid import AuthorityInformationAccessOID, NameOID
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

import models.db as db_module
import src.admin.storage as storage_mod
from api.billing_app_store import router
from api.deps import get_current_user
from models.billing import StoreSubscription, Subscription
from models.user import LocalUser, UserInfo
from src.billing import app_store as app_store_mod
from src.billing.app_store import AppStore, AppStoreConfig, set_app_store
from src.billing.plans import TIER_1, TIER_2, TIER_3

FIXTURES = Path(__file__).parent / "fixtures" / "app_store"
BUNDLE = "com.traxjourney.app"
APP_ID = 1_234_567_890
OTID = "2000000123456789"
SIGNED_MS = 1_800_000_000_000
# Ahead of every fixture's dates, so what the tests store still grants now.
FAR = 4_000_000_000_000


# ── A certificate chain shaped like Apple's ──────────────────────────────────

_WWDR_MARKER = x509.ObjectIdentifier("1.2.840.113635.100.6.2.1")
_SIGNING_MARKER = x509.ObjectIdentifier("1.2.840.113635.100.6.11.1")
_NOT_BEFORE = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
_NOT_AFTER = datetime.datetime(2100, 1, 1, tzinfo=datetime.timezone.utc)
# Where the online check asks about revocation, as Apple's certificates say.
_OCSP_URL = "http://ocsp.test.invalid/ocsp"


def _cert(name, key, issuer_name, issuer_key, *, ca, marker=None):
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_name)]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_NOT_BEFORE)
        .not_valid_after(_NOT_AFTER)
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(
            digital_signature=not ca, content_commitment=False,
            key_encipherment=False, data_encipherment=False, key_agreement=False,
            key_cert_sign=ca, crl_sign=ca, encipher_only=False,
            decipher_only=False), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                       critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
            issuer_key.public_key()), critical=False)
    )
    if marker is not None:
        builder = builder.add_extension(
            x509.UnrecognizedExtension(marker, b"\x05\x00"), critical=False)
        builder = builder.add_extension(x509.AuthorityInformationAccess([
            x509.AccessDescription(AuthorityInformationAccessOID.OCSP,
                                   x509.UniformResourceIdentifier(_OCSP_URL))]),
            critical=False)
    return builder.sign(issuer_key, hashes.SHA256())


class Chain:
    """A root, an intermediate and a signing leaf; ``sign`` makes a JWS
    carrying the chain in ``x5c``, as the App Store does."""

    def __init__(self, label="Test"):
        root_key = ec.generate_private_key(ec.SECP256R1())
        mid_key = ec.generate_private_key(ec.SECP256R1())
        self.key = ec.generate_private_key(ec.SECP256R1())
        root = _cert(f"{label} Root", root_key, f"{label} Root", root_key, ca=True)
        mid = _cert(f"{label} WWDR", mid_key, f"{label} Root", root_key, ca=True,
                    marker=_WWDR_MARKER)
        leaf = _cert(f"{label} Signing", self.key, f"{label} WWDR", mid_key,
                     ca=False, marker=_SIGNING_MARKER)
        der = [c.public_bytes(serialization.Encoding.DER) for c in (leaf, mid, root)]
        self.root_der = der[2]
        self.x5c = [base64.b64encode(d).decode() for d in der]

    def sign(self, claims: dict) -> str:
        return jwt.encode(claims, self.key, algorithm="ES256",
                          headers={"x5c": self.x5c})


CHAIN = Chain()
FORGER = Chain("Forger")


# ── Payloads ─────────────────────────────────────────────────────────────────

def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _case(name="status_active", *, token=None, signed_ms=SIGNED_MS,
          expires_ms=FAR, **tx_changes) -> dict:
    """A fixture, its dates moved so it still grants, its token set."""
    case = copy.deepcopy(_fixture(name))
    tx, renewal = case["transaction"], case["renewal"]
    tx["signedDate"] = renewal["signedDate"] = signed_ms
    if case["status"] in (1, 4):
        tx["expiresDate"] = expires_ms
    if token is None:
        tx.pop("appAccountToken", None)
    else:
        tx["appAccountToken"] = token
    tx.update(tx_changes)
    return case


def _notification(case: dict, *, kind="DID_RENEW", subtype=None,
                  notification_id=None, signer=CHAIN, bundle=BUNDLE) -> str:
    data = {
        "appAppleId": APP_ID,
        "bundleId": bundle,
        "bundleVersion": "1.0",
        "environment": case["transaction"].get("environment", "Production"),
        "signedTransactionInfo": signer.sign(case["transaction"]),
        "signedRenewalInfo": signer.sign(case["renewal"]),
        "status": case["status"],
    }
    claims = {"notificationType": kind,
              "notificationUUID": notification_id or str(uuid.uuid4()),
              "data": data, "version": "2.0",
              "signedDate": case["transaction"]["signedDate"]}
    if subtype:
        claims["subtype"] = subtype
    return signer.sign(claims)


class FakeServerAPI:
    """The App Store Server API: what Apple holds for each subscription."""

    def __init__(self):
        self.held: dict[str, dict] = {}
        self.down = False
        self.calls: list[tuple[str, str]] = []

    def client(self, environment: str):
        api = self

        class _Client:
            def get_all_subscription_statuses(self, original_transaction_id):
                from appstoreserverlibrary.models.LastTransactionsItem import (
                    LastTransactionsItem)
                from appstoreserverlibrary.models.StatusResponse import StatusResponse
                from appstoreserverlibrary.models.SubscriptionGroupIdentifierItem import (
                    SubscriptionGroupIdentifierItem)

                api.calls.append((environment, original_transaction_id))
                if api.down:
                    raise ConnectionError("App Store unreachable")
                case = api.held[original_transaction_id]
                item = LastTransactionsItem(
                    rawStatus=case["status"],
                    originalTransactionId=original_transaction_id,
                    signedTransactionInfo=CHAIN.sign(case["transaction"]),
                    signedRenewalInfo=CHAIN.sign(case["renewal"]))
                return StatusResponse(data=[SubscriptionGroupIdentifierItem(
                    subscriptionGroupIdentifier="21500000", lastTransactions=[item])])

        return _Client()


# ── Fixtures ─────────────────────────────────────────────────────────────────

TOKEN_1 = "11111111-1111-4111-8111-111111111111"
TOKEN_2 = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def engine(monkeypatch, tmp_path):
    test_engine = db_module._make_engine(
        f"sqlite:///{(tmp_path / 'app_store.db').as_posix()}")
    db_module._configure_sqlite(test_engine)
    monkeypatch.setattr(db_module, "engine", test_engine)
    monkeypatch.setattr(storage_mod, "_DATA_DIR", str(tmp_path))
    SQLModel.metadata.create_all(test_engine)
    for var in ("BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("BILLING_ENABLED", "1")
    with Session(test_engine) as sess:
        for uid, token in ((1, TOKEN_1), (2, TOKEN_2)):
            local = LocalUser(username=f"u{uid}@x.io")
            sess.add(local)
            sess.commit()
            sess.refresh(local)
            sess.add(UserInfo(id=uid, local_auth_id=local.id,
                              email=f"u{uid}@x.io", display_name=f"U{uid}"))
            sess.commit()
            sess.add(Subscription(user_info_id=uid, store_account_token=token))
            sess.commit()
    yield test_engine
    test_engine.dispose()


@pytest.fixture
def apple(engine):
    api = FakeServerAPI()
    config = AppStoreConfig(issuer_id="issuer", key_id="KEY123",
                            private_key="unused", app_apple_id=APP_ID,
                            bundle_id=BUNDLE)
    set_app_store(AppStore(config, root_certificates=[CHAIN.root_der],
                           online_checks=False, api_client_factory=api.client))
    yield api
    set_app_store(None)


@pytest.fixture
def apple_online(engine, monkeypatch):
    """The App Store as production runs it: revocation checked online. The
    OCSP responder answers what ``answer["body"]`` says."""
    import appstoreserverlibrary.signed_data_verifier as verifier_mod

    answer = {"body": b""}

    class _Response:
        status_code = 200

        @property
        def content(self):
            return answer["body"]

    monkeypatch.setattr(verifier_mod.requests, "post",
                        lambda *a, **kw: _Response())
    api = FakeServerAPI()
    config = AppStoreConfig(issuer_id="issuer", key_id="KEY123",
                            private_key="unused", app_apple_id=APP_ID,
                            bundle_id=BUNDLE)
    set_app_store(AppStore(config, root_certificates=[CHAIN.root_der],
                           online_checks=True, api_client_factory=api.client))
    yield api, answer
    set_app_store(None)


_app = FastAPI()
_app.include_router(router)


def _client(uid=1) -> TestClient:
    _app.dependency_overrides[get_current_user] = lambda: {
        "sub": str(uid), "email": f"u{uid}@x.io", "auth_provider": "local"}
    return TestClient(_app)


def _post_transaction(case: dict, uid=1, signer=CHAIN):
    return _client(uid).post("/api/billing/app-store/transactions",
                             json={"signed_transaction": signer.sign(case["transaction"])})


def _post_notification(signed: str):
    return _client().post("/api/billing/app-store/notifications",
                          json={"signedPayload": signed})


def _rows(engine) -> list[StoreSubscription]:
    with Session(engine) as sess:
        return list(sess.exec(select(StoreSubscription)).all())


# ── Signatures ───────────────────────────────────────────────────────────────

def test_forged_payload_is_400_and_writes_nothing(engine, apple):
    """Signed by a chain that does not lead to the trusted root."""
    case = _case(token=TOKEN_1)
    apple.held[OTID] = case

    r = _post_transaction(case, signer=FORGER)
    assert r.status_code == 400
    r = _post_notification(_notification(case, signer=FORGER))
    assert r.status_code == 400

    # A genuine notification carrying a forged transaction inside it.
    claims = jwt.decode(_notification(case), options={"verify_signature": False})
    claims["data"]["signedTransactionInfo"] = FORGER.sign(case["transaction"])
    assert _post_notification(CHAIN.sign(claims)).status_code == 400

    # Not a JWS at all.
    r = _client().post("/api/billing/app-store/transactions",
                       json={"signed_transaction": "not.a.jws"})
    assert r.status_code == 400

    assert _rows(engine) == []
    assert apple.calls == []


_TRY_LATER = ocsp.OCSPResponseBuilder.build_unsuccessful(
    ocsp.OCSPResponseStatus.TRY_LATER).public_bytes(serialization.Encoding.DER)
_UNAUTHORIZED = ocsp.OCSPResponseBuilder.build_unsuccessful(
    ocsp.OCSPResponseStatus.UNAUTHORIZED).public_bytes(serialization.Encoding.DER)


@pytest.mark.parametrize("ocsp_body", [_TRY_LATER, _UNAUTHORIZED,
                                       b"<html>captive portal</html>"],
                         ids=["try_later", "unauthorized", "not_ocsp"])
def test_revocation_not_checked_is_502_and_writes_nothing(engine, apple_online,
                                                          ocsp_body, caplog):
    """U3R1-1: an OCSP answer that is not "good" is Apple's trouble, not a
    forgery — 502, which the app and Apple retry, and nothing is written."""
    api, answer = apple_online
    answer["body"] = ocsp_body
    case = _case(token=TOKEN_1)
    api.held[OTID] = case

    with caplog.at_level(logging.WARNING):
        assert _post_transaction(case).status_code == 502
        assert _post_notification(_notification(case)).status_code == 502

    assert _rows(engine) == []
    assert api.calls == []
    messages = [r.getMessage() for r in caplog.records]
    assert any("could not check revocation" in m for m in messages)
    assert not any("refused" in m for m in messages)


def test_forgery_is_still_400_when_revocation_is_not_checked(engine, apple_online):
    """The offline check that tells the two apart still refuses a forged
    chain and another app's payload."""
    api, answer = apple_online
    answer["body"] = _TRY_LATER
    case = _case(token=TOKEN_1)
    api.held[OTID] = case

    assert _post_transaction(case, signer=FORGER).status_code == 400
    assert _post_notification(_notification(case, signer=FORGER)).status_code == 400
    other = _case(token=TOKEN_1, bundleId="com.example.other")
    assert _post_transaction(other).status_code == 400
    assert _rows(engine) == []
    assert api.calls == []


def test_wrong_bundle_id_is_refused(engine, apple, caplog):
    """Signed by Apple, for another app."""
    case = _case(token=TOKEN_1, bundleId="com.example.other")
    apple.held[OTID] = case
    with caplog.at_level(logging.WARNING, logger="api.billing_app_store"):
        assert _post_transaction(case).status_code == 400
        assert _post_notification(_notification(
            _case(token=TOKEN_1), bundle="com.example.other")).status_code == 400
    refusals = [r.getMessage() for r in caplog.records if "refused" in r.getMessage()]
    assert len(refusals) == 2
    assert all("invalid_app_identifier" in m for m in refusals)
    assert _rows(engine) == []
    assert apple.calls == []


# ── Binding (D7) ─────────────────────────────────────────────────────────────

def test_transaction_binds_to_caller(engine, apple):
    case = _case(token=TOKEN_1)
    apple.held[OTID] = case

    r = _post_transaction(case)

    assert r.status_code == 200, r.text
    me = r.json()
    assert (me["plan"], me["store"], me["status"]) == (TIER_2, "app_store", "active")
    assert [s["product_id"] for s in me["subscriptions"]] == [
        "traxjourney.tier_2.monthly"]
    (row,) = _rows(engine)
    assert (row.user_info_id, row.store, row.external_id) == (1, "app_store", OTID)
    assert (row.environment, row.customer_id) == ("production", "")
    assert row.last_event_at == SIGNED_MS / 1000
    assert apple.calls == [("production", OTID)]


def test_restore_without_token_binds_to_caller(engine, apple):
    """An older purchase restored on a device: no token, bound to the caller."""
    case = _case(token=None)
    apple.held[OTID] = case
    assert _post_transaction(case, uid=2).status_code == 200
    assert [r.user_info_id for r in _rows(engine)] == [2]


def test_sandbox_purchase_is_read_from_the_sandbox(engine, apple):
    """D6: TestFlight and App Review buy in the sandbox."""
    case = _case(token=TOKEN_1, environment="Sandbox")
    case["renewal"]["environment"] = "Sandbox"
    apple.held[OTID] = case
    assert _post_transaction(case).status_code == 200
    assert apple.calls == [("sandbox", OTID)]
    assert _rows(engine)[0].environment == "sandbox"


def test_token_of_another_account_is_409(engine, apple):
    case = _case(token=TOKEN_2)
    apple.held[OTID] = case

    r = _post_transaction(case, uid=1)

    assert r.status_code == 409
    assert r.json() == {"detail": "This purchase belongs to another TraxJourney "
                                  "account.", "code": "owned_by_other_account"}
    assert _rows(engine) == []
    assert apple.calls == []


def test_row_of_another_account_is_409(engine, apple):
    """Bought by account 2; restored on a device signed in as account 1."""
    case = _case(token=None)
    apple.held[OTID] = case
    assert _post_transaction(case, uid=2).status_code == 200

    r = _post_transaction(case, uid=1)

    assert r.status_code == 409
    assert r.json()["code"] == "owned_by_other_account"
    assert [row.user_info_id for row in _rows(engine)] == [2]


def test_token_of_deleted_account_binds_to_caller(engine, apple):
    """The token's account was deleted, and its billing row with it: the
    purchase is bound to whoever sends it."""
    case = _case(token="33333333-3333-4333-8333-333333333333")
    apple.held[OTID] = case
    assert _post_transaction(case, uid=1).status_code == 200
    assert [r.user_info_id for r in _rows(engine)] == [1]


def test_token_is_matched_whatever_its_case(engine, apple):
    case = _case(token=TOKEN_2.upper())
    apple.held[OTID] = case
    assert _post_transaction(case, uid=1).status_code == 409


# ── Notifications ────────────────────────────────────────────────────────────

def test_notification_binds_by_account_token(engine, apple):
    """Apple can speak before the app does: the token names the account."""
    case = _case(token=TOKEN_2)
    apple.held[OTID] = case

    r = _post_notification(_notification(case, kind="SUBSCRIBED",
                                         subtype="INITIAL_BUY"))

    assert r.json() == {"received": True, "applied": True}
    (row,) = _rows(engine)
    assert (row.user_info_id, row.plan) == (2, TIER_2)


def test_sandbox_notification_is_accepted(engine, apple):
    """A sandbox notification carries no app id; it passes as sandbox, and
    the status is read from the sandbox."""
    case = _case(token=TOKEN_1, environment="Sandbox")
    case["renewal"]["environment"] = "Sandbox"
    apple.held[OTID] = case
    claims = jwt.decode(_notification(case), options={"verify_signature": False})
    del claims["data"]["appAppleId"]

    assert _post_notification(CHAIN.sign(claims)).json()["applied"] is True
    assert apple.calls == [("sandbox", OTID)]
    assert _rows(engine)[0].environment == "sandbox"


def test_older_notification_after_newer_changes_nothing(engine, apple):
    """D3: the newer state stays, whatever order the reads land in."""
    newer = _case("status_downgrade_pending", token=TOKEN_1,
                  signed_ms=SIGNED_MS + 60_000)
    older = _case("status_expired", token=TOKEN_1)
    apple.held[OTID] = newer
    assert _post_notification(_notification(newer)).json()["applied"] is True

    apple.held[OTID] = older  # a read that started first, landing last
    r = _post_notification(_notification(older, kind="EXPIRED"))

    assert r.json() == {"received": True, "applied": False}
    (row,) = _rows(engine)
    assert (row.plan, row.status, row.pending_plan) == (TIER_3, "active", TIER_1)
    assert row.last_event_at == (SIGNED_MS + 60_000) / 1000


def test_notification_reads_the_current_state_not_the_payload(engine, apple):
    """A refund of an earlier period names that period's transaction (a tier
    since left); what is stored is the subscription as Apple holds it now."""
    current = _case("status_active", token=TOKEN_1, signed_ms=SIGNED_MS + 1000,
                    productId="traxjourney.tier_3.monthly")
    apple.held[OTID] = current
    earlier = _case("status_active", token=TOKEN_1, expires_ms=SIGNED_MS,
                    productId="traxjourney.tier_1.monthly",
                    revocationDate=SIGNED_MS - 1000)

    r = _post_notification(_notification(earlier, kind="REFUND"))

    assert r.json()["applied"] is True
    (row,) = _rows(engine)
    assert (row.plan, row.status) == (TIER_3, "active")


def test_upgrade_in_group_updates_the_same_row(engine, apple):
    """Apple upgrades at once, as a new transaction of the same subscription."""
    first = _case("status_active", token=TOKEN_1,
                  productId="traxjourney.tier_1.monthly")
    apple.held[OTID] = first
    assert _post_transaction(first).json()["plan"] == TIER_1

    upgraded = _case("status_active", token=TOKEN_1, signed_ms=SIGNED_MS + 5000,
                     productId="traxjourney.tier_3.monthly",
                     transactionId="2000000999999999")
    upgraded["renewal"]["autoRenewProductId"] = "traxjourney.tier_3.monthly"
    apple.held[OTID] = upgraded
    r = _post_notification(_notification(upgraded, kind="DID_CHANGE_RENEWAL_PREF",
                                         subtype="UPGRADE"))

    assert r.json()["applied"] is True
    (row,) = _rows(engine)
    assert (row.external_id, row.plan, row.product_id) == (
        OTID, TIER_3, "traxjourney.tier_3.monthly")
    me = _post_transaction(upgraded).json()
    assert me["plan"] == TIER_3
    assert len(me["subscriptions"]) == 1


def test_notification_for_unknown_subscription_is_200_and_logged(engine, apple, caplog):
    case = _case(token="44444444-4444-4444-8444-444444444444")
    apple.held[OTID] = case

    with caplog.at_level(logging.INFO, logger="api.billing_app_store"):
        r = _post_notification(_notification(case, notification_id="n-unknown"))

    assert r.status_code == 200
    assert r.json() == {"received": True, "applied": False}
    assert any("n-unknown" in rec.getMessage() and "matches no account"
               in rec.getMessage() for rec in caplog.records)
    assert _rows(engine) == []
    assert apple.calls == []


def test_test_notification_is_200(engine, apple):
    signed = CHAIN.sign({"notificationType": "TEST", "notificationUUID": "t-1",
                         "version": "2.0", "signedDate": SIGNED_MS,
                         "data": {"appAppleId": APP_ID, "bundleId": BUNDLE,
                                  "environment": "Production"}})
    assert _post_notification(signed).json() == {"received": True, "applied": False}


# ── Configuration and failures ───────────────────────────────────────────────

def test_routes_404_when_not_configured(engine, monkeypatch):
    set_app_store(None)
    for var in ("APPLE_IAP_ISSUER_ID", "APPLE_IAP_KEY_ID",
                "APPLE_IAP_PRIVATE_KEY", "APPLE_APP_APPLE_ID"):
        monkeypatch.delenv(var, raising=False)
    case = _case(token=TOKEN_1)

    assert _post_transaction(case).status_code == 404
    assert _post_notification(_notification(case)).status_code == 404

    # Configured, but billing is off: nothing is sold here.
    monkeypatch.setenv("APPLE_IAP_ISSUER_ID", "issuer")
    monkeypatch.setenv("APPLE_IAP_KEY_ID", "KEY123")
    monkeypatch.setenv("APPLE_IAP_PRIVATE_KEY", "key")
    monkeypatch.setenv("APPLE_APP_APPLE_ID", str(APP_ID))
    monkeypatch.setenv("BILLING_ENABLED", "0")
    assert app_store_mod.get_app_store() is None
    assert _post_transaction(case).status_code == 404

    monkeypatch.setenv("BILLING_ENABLED", "1")
    assert app_store_mod.get_app_store() is not None
    assert _rows(engine) == []


def test_store_down_is_502_and_writes_nothing(engine, apple):
    case = _case(token=TOKEN_1)
    apple.held[OTID] = case
    apple.down = True

    assert _post_transaction(case).status_code == 502
    assert _post_notification(_notification(case)).status_code == 502
    assert _rows(engine) == []


def test_unmapped_status_is_502_so_the_purchase_comes_back(engine, apple):
    case = _case(token=TOKEN_1)
    case["status"] = 9
    apple.held[OTID] = case
    assert _post_transaction(case).status_code == 502
    assert _rows(engine) == []


# ── The vendored roots ───────────────────────────────────────────────────────

#: SHA-256 of each certificate in src/billing/certs/, as published at
#: https://www.apple.com/certificateauthority/. A changed or added file fails
#: here: trusting another root is a decision, not an accident.
APPLE_ROOTS = {
    "AppleRootCA-G3.cer":
        "63343abfb89a6a03ebb57e9b3f5fa7be7c4f5c756f3017b3a8c488c3653e9179",
}


def test_vendored_root_certificates_fingerprints():
    found = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
             for p in app_store_mod.CERTS_DIR.iterdir() if p.is_file()}
    assert found == APPLE_ROOTS
    (root,) = app_store_mod.load_root_certificates()
    cert = x509.load_der_x509_certificate(root)
    assert cert.subject == cert.issuer
    assert "Apple Root CA - G3" in cert.subject.rfc4514_string()
