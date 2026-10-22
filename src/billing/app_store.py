"""The App Store: configuration, signature checks, and the Server API (#581).

Apple's ``app-store-server-library`` does the work that must not be got subtly
wrong (D6): it checks a signed payload's certificate chain up to Apple's root,
vendored in ``certs/``, and its signature, and it calls the App Store Server
API with our In-App Purchase key. This module wraps it so the rest of the
server sees plain decoded dicts and two kinds of failure:

- :class:`AppStoreInvalid` — the payload is not one Apple signed for this app
  (forged, another bundle, malformed). The caller's fault: 400.
- :class:`AppStoreUnavailable` — Apple could not be reached or answered
  something unusable. Worth retrying: 502.

Both carry a fixed reason label. Nothing here logs a signed payload, a key or
an exception's text. Every call can reach Apple (the Server API, and the OCSP
check of a certificate chain not seen in the last 15 minutes), so none may be
made while holding the account lock.

Sandbox and production are both accepted (D6): Apple's reviewers and
TestFlight buy in the sandbox against the production server. A payload is
checked as production first, then as sandbox, and the result says which.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping

import jwt

from src.auth.apple import DEFAULT_BUNDLE_ID
from src.utils.logging import get_logger

_log = get_logger(__name__)

#: Apple's root certificates, as published at apple.com/certificateauthority.
#: Their SHA-256 is pinned in tests/test_billing_app_store_api.py.
CERTS_DIR = Path(__file__).with_name("certs")

PRODUCTION = "production"
SANDBOX = "sandbox"

# The runtime configuration, named here so tests/test_env_example.py sees each
# one. The bundle id is Sign in with Apple's (src/auth/apple.py).
_ISSUER_ID_ENV = "APPLE_IAP_ISSUER_ID"
_KEY_ID_ENV = "APPLE_IAP_KEY_ID"
_PRIVATE_KEY_ENV = "APPLE_IAP_PRIVATE_KEY"
_APP_APPLE_ID_ENV = "APPLE_APP_APPLE_ID"
_BUNDLE_ID_ENV = "APPLE_BUNDLE_ID"


class AppStoreInvalid(Exception):
    """The payload is not one the App Store signed for this app. ``reason`` is
    a fixed label, safe to log."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class AppStoreUnavailable(Exception):
    """The App Store could not be reached, or answered something unusable.
    ``reason`` is a fixed label, safe to log."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class AppStoreConfig:
    issuer_id: str
    key_id: str
    private_key: str = field(repr=False)
    app_apple_id: int | None
    bundle_id: str

    @property
    def configured(self) -> bool:
        return bool(self.issuer_id and self.key_id and self.private_key
                    and self.app_apple_id)


def load_app_store_config(environ: Mapping[str, str] | None = None) -> AppStoreConfig:
    """Read the ``APPLE_IAP_*`` runtime env vars, and the bundle id Sign in
    with Apple already uses. The private key (the ``.p8`` contents) may be
    given on one line with literal ``\\n`` sequences, as env files require."""
    env = os.environ if environ is None else environ
    raw_app_id = env.get(_APP_APPLE_ID_ENV, "").strip()
    try:
        app_apple_id = int(raw_app_id) if raw_app_id else None
    except ValueError:
        _log.warning("APPLE_APP_APPLE_ID is not a number: the App Store is "
                     "not offered")
        app_apple_id = None
    return AppStoreConfig(
        issuer_id=env.get(_ISSUER_ID_ENV, "").strip(),
        key_id=env.get(_KEY_ID_ENV, "").strip(),
        private_key=env.get(_PRIVATE_KEY_ENV, "").replace("\\n", "\n").strip(),
        app_apple_id=app_apple_id,
        bundle_id=env.get(_BUNDLE_ID_ENV, "").strip() or DEFAULT_BUNDLE_ID,
    )


def load_root_certificates() -> list[bytes]:
    """The vendored roots, DER, in a stable order."""
    return [p.read_bytes() for p in sorted(CERTS_DIR.glob("*.cer"))]


@dataclass(frozen=True)
class Verified:
    """A payload whose signature checked out, decoded, and its environment."""

    payload: dict
    environment: str


@dataclass(frozen=True)
class VerifiedNotification:
    """An App Store Server Notification v2, checked and decoded.

    ``transaction`` is its ``signedTransactionInfo``, checked and decoded too;
    None for a notification without one (``TEST``, a summary).
    """

    payload: dict
    transaction: dict | None
    environment: str


@dataclass(frozen=True)
class SubscriptionStatus:
    """One subscription as the Server API reports it now: its ``status`` and
    its latest transaction and renewal info, each checked and decoded."""

    status: int
    transaction: dict
    renewal: dict | None
    environment: str


def _claims(signed: str) -> dict:
    """The claims of a JWS whose signature the library has just checked.

    Decoded here rather than taken from the library's objects so the
    translation (``app_store_events``) works on Apple's documented JSON, the
    same as its fixtures. Only ever called on the exact string verified.
    """
    return jwt.decode(signed, options={"verify_signature": False})


class AppStore:
    """The App Store, for one app.

    ``root_certificates`` and ``online_checks`` exist for the tests, which
    sign payloads with a chain of their own and cannot reach Apple's OCSP
    responders; ``api_client_factory(environment)`` likewise stands in for
    the Server API client. In production all three keep their defaults.
    """

    def __init__(self, config: AppStoreConfig, *,
                 root_certificates: list[bytes] | None = None,
                 online_checks: bool = True,
                 api_client_factory: Callable[[str], object] | None = None):
        from appstoreserverlibrary.models.Environment import Environment
        from appstoreserverlibrary.signed_data_verifier import SignedDataVerifier

        self.config = config
        roots = (load_root_certificates() if root_certificates is None
                 else root_certificates)
        self._environments = {PRODUCTION: Environment.PRODUCTION,
                              SANDBOX: Environment.SANDBOX}
        # The production verifier first: it is where paying users are.
        self._verifiers = {
            name: SignedDataVerifier(roots, online_checks, env,
                                     config.bundle_id, config.app_apple_id)
            for name, env in self._environments.items()
        }
        # The same checks without the revocation (OCSP) one, to tell a
        # revocation check that could not be made from a payload that is bad
        # (U3R1-1): the library reports both as VERIFICATION_FAILURE.
        self._offline_verifiers = {
            name: SignedDataVerifier(roots, False, env,
                                     config.bundle_id, config.app_apple_id)
            for name, env in self._environments.items()
        } if online_checks else None
        self._api_client_factory = api_client_factory or self._make_api_client
        self._api_clients: dict[str, object] = {}
        self._lock = threading.Lock()

    # ── Signatures ───────────────────────────────────────────────────────────

    def _verify(self, method: str, signed: str, environment: str | None = None):
        """Check ``signed`` with the verifier's ``method``: as production,
        then as sandbox — or only as ``environment`` when given. Returns the
        environment it passed as."""
        from appstoreserverlibrary.signed_data_verifier import (
            VerificationException,
            VerificationStatus,
        )

        if not isinstance(signed, str) or not signed:
            raise AppStoreInvalid("empty")
        names = [environment] if environment else [PRODUCTION, SANDBOX]
        failures: list[VerificationStatus] = []
        for name in names:
            try:
                getattr(self._verifiers[name], method)(signed)
                return name
            except VerificationException as exc:
                if exc.status == VerificationStatus.RETRYABLE_VERIFICATION_FAILURE:
                    raise AppStoreUnavailable("ocsp_unreachable") from None
                failed = exc.status
            except Exception:  # noqa: BLE001 — anything else is a bad payload
                failed = VerificationStatus.VERIFICATION_FAILURE
            if (failed == VerificationStatus.VERIFICATION_FAILURE
                    and self._offline_verifiers is not None):
                failed = self._offline_status(method, signed, name)
            failures.append(failed)
        # "Not this environment" says least: report the other failure, if any.
        telling = [s for s in failures if s != VerificationStatus.INVALID_ENVIRONMENT]
        raise AppStoreInvalid((telling or failures)[0].name.lower())

    def _offline_status(self, method: str, signed: str, name: str):
        """Why ``signed`` fails without the revocation check, after it failed
        with it (U3R1-1).

        Passing offline means only the revocation check failed: an OCSP
        answer that is not "good" (tryLater, unauthorized, a body that is not
        one), or a certificate revoked or expired since it signed. Nothing is
        trusted or written either way; it is answered as unavailable (502,
        retried by the app and by Apple) rather than as a forgery (400).
        """
        from appstoreserverlibrary.signed_data_verifier import (
            VerificationException,
            VerificationStatus,
        )

        try:
            getattr(self._offline_verifiers[name], method)(signed)
        except VerificationException as exc:
            return exc.status
        except Exception:  # noqa: BLE001 — anything else is a bad payload
            return VerificationStatus.VERIFICATION_FAILURE
        _log.warning("App Store: could not check revocation of the signing "
                     "certificates (%s) — not trusted, to be retried", name)
        raise AppStoreUnavailable("revocation_unchecked")

    def verify_transaction(self, signed_transaction: str) -> Verified:
        """A StoreKit 2 transaction as the device sent it."""
        environment = self._verify("verify_and_decode_signed_transaction",
                                   signed_transaction)
        return Verified(_claims(signed_transaction), environment)

    def verify_notification(self, signed_payload: str) -> VerifiedNotification:
        """An App Store Server Notification v2 ``signedPayload``.

        The library checks its bundle id (and app id, in production); its
        transaction is checked in the same environment.
        """
        environment = self._verify("verify_and_decode_notification", signed_payload)
        payload = _claims(signed_payload)
        signed_transaction = (payload.get("data") or {}).get("signedTransactionInfo")
        transaction = None
        if signed_transaction:
            self._verify("verify_and_decode_signed_transaction",
                         signed_transaction, environment)
            transaction = _claims(signed_transaction)
        return VerifiedNotification(payload, transaction, environment)

    # ── Server API ───────────────────────────────────────────────────────────

    def _make_api_client(self, environment: str):
        from appstoreserverlibrary.api_client import AppStoreServerAPIClient

        return AppStoreServerAPIClient(
            self.config.private_key.encode(), self.config.key_id,
            self.config.issuer_id, self.config.bundle_id,
            self._environments[environment])

    def _api(self, environment: str):
        with self._lock:
            client = self._api_clients.get(environment)
            if client is None:
                try:
                    client = self._api_client_factory(environment)
                except Exception:  # noqa: BLE001 — a key that does not load
                    _log.error("App Store: the Server API client could not be "
                               "made — check APPLE_IAP_PRIVATE_KEY")
                    raise AppStoreUnavailable("bad_key") from None
                self._api_clients[environment] = client
            return client

    def subscription_status(self, original_transaction_id: str,
                            environment: str) -> SubscriptionStatus:
        """Ask the Server API for one subscription's status, now.

        Read from the environment its transaction came from: a sandbox
        purchase is unknown to the production API.
        """
        from appstoreserverlibrary.api_client import APIException

        client = self._api(environment)
        try:
            answer = client.get_all_subscription_statuses(original_transaction_id)
        except APIException as exc:
            _log.warning("App Store: status of %s refused, HTTP %s (API error %s)",
                         original_transaction_id[-8:], exc.http_status_code,
                         exc.raw_api_error)
            raise AppStoreUnavailable(f"http_{exc.http_status_code}") from None
        except Exception as exc:  # noqa: BLE001 — network, or an unreadable answer
            _log.warning("App Store: status of %s not read (%s)",
                         original_transaction_id[-8:], type(exc).__name__)
            raise AppStoreUnavailable("unreachable") from None

        for group in (getattr(answer, "data", None) or []):
            for item in (getattr(group, "lastTransactions", None) or []):
                if item.originalTransactionId != original_transaction_id:
                    continue
                return self._checked_status(item, environment)
        _log.warning("App Store: status of %s lists no such subscription",
                     original_transaction_id[-8:])
        raise AppStoreUnavailable("not_listed")

    def _checked_status(self, item, environment: str) -> SubscriptionStatus:
        """Check the signed parts of one status item. Apple's own answer
        failing the check is not the caller's fault: unavailable, not invalid."""
        try:
            self._verify("verify_and_decode_signed_transaction",
                         item.signedTransactionInfo or "", environment)
            transaction = _claims(item.signedTransactionInfo)
            renewal = None
            if item.signedRenewalInfo:
                self._verify("verify_and_decode_renewal_info",
                             item.signedRenewalInfo, environment)
                renewal = _claims(item.signedRenewalInfo)
        except AppStoreInvalid as exc:
            _log.warning("App Store: a status answer failed its check (%s)", exc.reason)
            raise AppStoreUnavailable("bad_answer") from None
        if transaction.get("originalTransactionId") != item.originalTransactionId:
            raise AppStoreUnavailable("bad_answer")
        return SubscriptionStatus(int(item.rawStatus or 0), transaction, renewal,
                                  environment)


_override: AppStore | None = None
_cached: tuple[AppStoreConfig, AppStore] | None = None
_cache_lock = threading.Lock()


def set_app_store(store: AppStore | None) -> None:
    """Install an App Store (tests inject one). ``None`` restores the default."""
    global _override
    _override = store


def get_app_store() -> AppStore | None:
    """The App Store, or None when this deployment does not sell through it:
    billing off, or its configuration incomplete (D6, D10).

    Kept while the configuration is unchanged: the library caches a checked
    certificate chain on its verifier, which saves an OCSP round trip per
    purchase.
    """
    if _override is not None:
        return _override

    from src.billing.entitlements import billing_enabled

    if not billing_enabled():
        return None
    config = load_app_store_config()
    if not config.configured:
        return None
    global _cached
    with _cache_lock:
        if _cached is None or _cached[0] != config:
            _cached = (config, AppStore(config))
        return _cached[1]
