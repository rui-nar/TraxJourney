"""Google Play: configuration, the Pub/Sub push check, and the Publisher API (#581).

The server talks to Google itself (D6): ``google-auth`` for the service-account
token and for checking the push's OIDC token, ``requests`` (through
``AuthorizedSession``) for the three Android Publisher calls. No
``google-api-python-client``: a large dependency for three calls.

Configuration is read from the environment on every call, like the rest of
billing. All four variables, and billing itself, must be on for Play to be
offered; otherwise :func:`configured` is False and the Play routes answer 404 —
a self-hoster who set nothing sees no change.

Logs name a purchase by the last 8 characters of its token, never the whole
token, the push token or the key.
"""
from __future__ import annotations

import json
import os
import threading
from urllib.parse import quote

from src.billing.entitlements import billing_enabled
from src.utils.logging import get_logger

_log = get_logger(__name__)

_SCOPE = "https://www.googleapis.com/auth/androidpublisher"
_API = "https://androidpublisher.googleapis.com/androidpublisher/v3/applications"

#: Seconds to wait for Google before answering 502 (the caller retries).
_TIMEOUT = 15

#: Same tolerance as Google sign-in (api/auth.py): Google signs push tokens
#: against its own clock.
_CLOCK_SKEW_SECONDS = 10

#: Google answers these for a token it does not know, or no longer keeps: the
#: purchase fails verification, and asking again will not change that.
_INVALID_STATUSES = frozenset({400, 404, 410})


class PlayError(Exception):
    """Google could not be reached, or refused us. Retrying may succeed."""


class InvalidPurchase(PlayError):
    """Google says the purchase token is not a purchase of this app."""


class PushRejected(Exception):
    """A push whose OIDC token is missing or fails a check."""


def package_name() -> str:
    return os.environ.get("GOOGLE_PLAY_PACKAGE_NAME", "").strip()


def _service_account_json() -> str:
    return os.environ.get("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", "").strip()


def _pubsub_audience() -> str:
    return os.environ.get("GOOGLE_PUBSUB_AUDIENCE", "").strip()


def _pubsub_service_account() -> str:
    return os.environ.get("GOOGLE_PUBSUB_SERVICE_ACCOUNT", "").strip()


def configured() -> bool:
    """True when this server sells through Play: billing on, and every Play
    variable set. Purchases need the API; notifications need the push check."""
    return bool(billing_enabled() and package_name() and _service_account_json()
                and _pubsub_audience() and _pubsub_service_account())


def _certs_session():
    """The HTTP session Google's certificates are fetched with (tests swap it)."""
    import requests
    return requests.Session()


def _certs_request():
    """A google-auth transport that gives up after :data:`_TIMEOUT` seconds.

    ``verify_oauth2_token`` fetches Google's certificates with no timeout of
    its own, so google-auth's default of 120 s would apply (U4R1-1).
    """
    from google.auth.transport import requests as google_requests

    class _Bounded(google_requests.Request):
        def __call__(self, *args, timeout=_TIMEOUT, **kwargs):
            return super().__call__(*args, timeout=min(timeout, _TIMEOUT), **kwargs)

    return _Bounded(session=_certs_session())


def verify_push(authorization_header: str) -> dict:
    """Check a Pub/Sub push's OIDC token; return its claims (D6, E2).

    Signed by Google (signature and issuer, ``verify_oauth2_token``), for our
    push endpoint (audience), by the service account the push subscription
    was set up with (email, verified). Anything else raises
    :class:`PushRejected`. Only a fixed reason is logged: google-auth's
    messages can quote the token.

    Blocking: it fetches Google's certificates. Call it from the threadpool,
    never on the event loop.
    """
    from google.oauth2 import id_token

    scheme, _, token = (authorization_header or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise PushRejected("no bearer token")
    audience = _pubsub_audience()
    if not audience:  # an empty audience would skip the check altogether
        raise PushRejected("no audience configured")
    try:
        claims = id_token.verify_oauth2_token(
            token.strip(), _certs_request(), audience,
            clock_skew_in_seconds=_CLOCK_SKEW_SECONDS)
    except Exception as exc:
        raise PushRejected(f"token refused ({type(exc).__name__})") from None
    expected = _pubsub_service_account().lower()
    if str(claims.get("email") or "").lower() != expected:
        raise PushRejected("wrong service account")
    if claims.get("email_verified") is not True:
        raise PushRejected("email not verified")
    return claims


class PlayClient:
    """The three Android Publisher calls, over a service-account session."""

    def __init__(self, session, package: str):
        self._session = session
        self._package = package

    def _url(self, path: str) -> str:
        return f"{_API}/{quote(self._package, safe='')}/purchases/{path}"

    def _call(self, method: str, path: str, token: str, what: str):
        try:
            response = self._session.request(
                method, self._url(path), timeout=_TIMEOUT,
                **({"json": {}} if method == "POST" else {}))
        except Exception as exc:
            raise PlayError(f"{what} {token[-8:]}: {type(exc).__name__}") from None
        if response.status_code in _INVALID_STATUSES:
            raise InvalidPurchase(f"{what} {token[-8:]}: HTTP {response.status_code}")
        if response.status_code >= 300:
            raise PlayError(f"{what} {token[-8:]}: HTTP {response.status_code}")
        return response

    def get(self, token: str) -> dict:
        """``purchases.subscriptionsv2.get``: the purchase as Google has it."""
        response = self._call(
            "GET", f"subscriptionsv2/tokens/{quote(token, safe='')}", token,
            "subscriptionsv2.get")
        try:
            body = response.json()
        except ValueError:
            raise PlayError(f"subscriptionsv2.get {token[-8:]}: not JSON") from None
        if not isinstance(body, dict):
            raise PlayError(f"subscriptionsv2.get {token[-8:]}: not an object")
        return body

    def acknowledge(self, product_id: str, token: str) -> None:
        """``purchases.subscriptions.acknowledge``: keeps Google from refunding
        it three days after the purchase (R1-4)."""
        self._call("POST", f"subscriptions/{quote(product_id, safe='')}/tokens/"
                           f"{quote(token, safe='')}:acknowledge", token,
                   "subscriptions.acknowledge")

    def cancel(self, product_id: str, token: str) -> None:
        """``purchases.subscriptions.cancel``: stops renewal; the paid period runs out."""
        self._call("POST", f"subscriptions/{quote(product_id, safe='')}/tokens/"
                           f"{quote(token, safe='')}:cancel", token,
                   "subscriptions.cancel")


_override: PlayClient | None = None
_cached: tuple[str, str, PlayClient] | None = None
_cache_lock = threading.Lock()


def set_client(client) -> None:
    """Replace the client (tests); None restores the real one."""
    global _override
    _override = client


def get_client() -> PlayClient:
    """The client for the configured package and service account.

    One session per process (it caches the access token), rebuilt when the
    configuration changes. Raises :class:`PlayError` for a key that does not
    load — without quoting it.
    """
    global _cached
    if _override is not None:
        return _override
    key, package = _service_account_json(), package_name()
    with _cache_lock:
        if _cached is not None and _cached[:2] == (key, package):
            return _cached[2]
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account
        try:
            credentials = service_account.Credentials.from_service_account_info(
                json.loads(key), scopes=[_SCOPE])
        except (ValueError, KeyError, TypeError):
            _log.error("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON is not a valid "
                       "service-account key")
            raise PlayError("service-account key does not load") from None
        client = PlayClient(AuthorizedSession(credentials), package)
        _cached = (key, package, client)
        return client
