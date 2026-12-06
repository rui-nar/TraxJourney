"""Self-service password reset (#693).

``POST /api/auth/forgot-password`` e-mails a link to
``{FRONTEND_ORIGIN}/reset-password/<token>``, and ``POST
/api/auth/reset-password`` spends the token to set a new password. Shaped like
email verification (``src/auth/email_verification.py``), with three
differences, because a reset token grants the account rather than confirming
an address:

- **Only the token's SHA-256 is stored.** A copy of the database (a backup)
  holds no usable link. Tokens are looked up by their hash, never compared in
  plain text.
- **It lives one hour**, not 24.
- **The endpoint is public and must not tell anyone which addresses are
  registered.** Every outcome, rate-limited included, answers the same 200, so
  the limits here refuse silently instead of with a 429.

Never log a token, its hash or the address that was entered: log the user id
when an account was found, and the case otherwise.

**Rate limits** (Decision 3) are per IP and per address, in process memory
like ``src/utils/rate_limit.py``'s (one API process, E1). The IP is counted
first and the address only when the IP was allowed, so a refused flood adds no
address keys. The limiters never forget a key until a restart; each time one
passes another :data:`_KEY_WARNING_STEP` keys, a warning gives the count and
the longest key's length, never a key (review R1-7).
"""
from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time

from sqlalchemy import delete
from sqlmodel import select

from models.user import PasswordReset, UserInfo
from src.brand import APP_NAME
from src.email.address import normalize_email
from src.email.service import EmailMessage, get_email_service
from src.email.templates import (
    render_password_reset_email,
    render_password_reset_no_password_email,
)
from src.utils.logging import get_logger
from src.utils.rate_limit import KeyedRateLimiter

_log = get_logger(__name__)

TOKEN_TTL_MINUTES = 60

# Read through the module at call time, so a test can move it.
_clock = time.time

# Per hour. Three links per address is more than a person waiting for one
# ever needs; ten requests per IP lets a household or an office share one
# address without one flooding the relay.
_ADDRESS_LIMIT = 3
_IP_LIMIT = 10
_WINDOW_SECONDS = 3600.0

_address_limiter = KeyedRateLimiter(_ADDRESS_LIMIT, _WINDOW_SECONDS)
_ip_limiter = KeyedRateLimiter(_IP_LIMIT, _WINDOW_SECONDS)

# A warning each time a limiter passes another this many keys.
_KEY_WARNING_STEP = 10_000


class _KeyWatch:
    """Watches one limiter's key count for the R1-7 warning. Remembers the
    longest key it was given, so the warning can report it without a key."""

    def __init__(self, kind: str, limiter: KeyedRateLimiter) -> None:
        self.kind = kind
        self.limiter = limiter
        self._longest = 0
        self._warned_steps = 0
        self._lock = threading.Lock()

    def note(self, key: str) -> None:
        with self._lock:
            self._longest = max(self._longest, len(key))
            count = self.limiter.key_count()
            steps = count // _KEY_WARNING_STEP
            if steps <= self._warned_steps:
                return
            self._warned_steps = steps
            longest = self._longest
        _log.warning(
            "Password reset %s rate limiter holds %d keys (longest key %d characters)",
            self.kind, count, longest)

    def reset(self) -> None:
        with self._lock:
            self._longest = 0
            self._warned_steps = 0


_ip_watch = _KeyWatch("ip", _ip_limiter)
_address_watch = _KeyWatch("address", _address_limiter)


def allow_request(ip: str, address: str) -> bool:
    """Count one forgot-password request against *ip*, then against the
    normalized *address* if the IP was allowed. False when either refused.

    The caller still answers 200: a refusal for one address only would tell
    the caller that someone recently asked for it.
    """
    allowed = _ip_limiter.try_acquire(ip)
    _ip_watch.note(ip)
    if not allowed:
        _log.info("Password reset refused: rate limited (key=ip)")
        return False
    allowed = _address_limiter.try_acquire(address)
    _address_watch.note(address)
    if not allowed:
        _log.info("Password reset refused: rate limited (key=address)")
        return False
    return True


def reset_rate_limits() -> None:
    """Forget every key and warning. For tests: the limiters are module-level,
    so one test's requests would otherwise count against the next."""
    for watch in (_ip_watch, _address_watch):
        watch.limiter.reset()
        watch.reset()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue(sess, user_info: UserInfo) -> str:
    """Store a fresh reset token for *user_info* and return it in plain text,
    the only time it exists outside the e-mail. Replaces the account's previous
    token, so an older link stops working."""
    sess.execute(delete(PasswordReset).where(PasswordReset.user_info_id == user_info.id))
    token = secrets.token_urlsafe(32)
    sess.add(PasswordReset(
        user_info_id=user_info.id,
        token_hash=_hash(token),
        email=normalize_email(user_info.email),
        expires_at=_clock() + TOKEN_TTL_MINUTES * 60,
    ))
    sess.commit()
    return token


def consume(sess, token: str) -> UserInfo | None:
    """The account a live *token* resets, or None.

    None when the token is unknown, expired, or was sent to an address the
    account no longer carries; the row, if there is one, is deleted then. On
    success the row stays: the caller deletes it with :func:`claim`, in the
    transaction that sets the password.
    """
    row = sess.exec(
        select(PasswordReset).where(PasswordReset.token_hash == _hash(token))
    ).first()
    if row is None:
        return None
    user = sess.get(UserInfo, row.user_info_id)
    if row.expires_at < _clock() or user is None or normalize_email(user.email) != row.email:
        sess.delete(row)
        sess.commit()
        return None
    return user


def claim(sess, token: str) -> bool:
    """Delete *token*'s row in the caller's transaction. False when it is gone
    already: another request spent it, or a newer link replaced it, since
    :func:`consume` read it. The caller must then not set the password."""
    return sess.execute(
        delete(PasswordReset).where(PasswordReset.token_hash == _hash(token))
    ).rowcount == 1


def _frontend_origin() -> str:
    """Base URL for the link, read at call time like email verification's."""
    return os.environ.get("FRONTEND_ORIGIN", "http://localhost:5500")


async def _send(to_email: str, user_id: int, subject: str,
                bodies: tuple[str, str], kind: str) -> None:
    text_body, html_body = bodies
    try:
        await get_email_service().send(EmailMessage(
            to=to_email, subject=subject, text_body=text_body, html_body=html_body,
        ))
    except Exception as exc:
        # Not logger.exception: a relay's error text can quote the recipient.
        _log.warning("Failed to send the password reset %s e-mail for user %s: %s",
                     kind, user_id, type(exc).__name__)


async def send_reset_email(to_email: str, user_id: int, token: str) -> None:
    """Background task: deliver the reset link. Failures are logged, never
    raised: the response has already gone out."""
    await _send(
        to_email, user_id, f"Reset your {APP_NAME} password",
        render_password_reset_email(
            reset_url=f"{_frontend_origin()}/reset-password/{token}",
            expires_minutes=TOKEN_TTL_MINUTES,
        ),
        "link",
    )


async def send_no_password_email(to_email: str, user_id: int, provider: str) -> None:
    """Background task: tell a Google or Apple account it has no password to
    reset (Decision 2). *provider* names how it signs in."""
    await _send(
        to_email, user_id, f"Signing in to {APP_NAME}",
        render_password_reset_no_password_email(provider=provider),
        "no-password",
    )
