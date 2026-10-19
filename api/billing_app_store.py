"""App Store in-app purchase endpoints (#581).

Routes:
    POST /api/billing/app-store/transactions  — a StoreKit 2 transaction from
        the app: verify it, bind it to the caller (D7), read its status from
        the App Store Server API, store it → the caller's ``/me``
    POST /api/billing/app-store/notifications — App Store Server Notifications
        v2 (signed, no auth): verify, read the subscription's status, store it

Both answer 404 while the App Store is not configured (D6, D10), like the
Stripe routes on a self-hosted instance.

Nothing a client or a notification says is trusted as it is: each payload's
signature is checked by Apple's library (:mod:`src.billing.app_store`), and
what is stored is always the status the Server API reports *now*, never the
payload. A notification is only the signal to read it: a refund or a
consumption request names the transaction it is about, which can be an
earlier period of a tier the user has since left. A status read later carries
a later ``signedDate``, and the row's ordering guard (D3) keeps the newest.

Apple is never called while the account lock is held: read, release, call,
then lock and re-check before writing, as ``api.billing._handle_webhook``
does. The routes are plain ``def``, so FastAPI runs them in the threadpool —
they wait on Apple and on the account's write lock.
"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlmodel import select

from api.billing import BillingMeOut, WebhookAck, billing_me
from api.deps import get_current_user
from models.billing import Subscription
from models.db import get_session
from models.user import UserInfo
from src.billing import subscriptions as subs
from src.billing.app_store import (
    AppStoreInvalid,
    AppStoreUnavailable,
    get_app_store,
)
from src.billing.app_store_events import AUTO_RENEWABLE, state_from_status
from src.billing.plans import APP_STORE
from src.utils.logging import get_logger

_log = get_logger(__name__)

router = APIRouter(prefix="/api/billing/app-store", tags=["billing"])

#: A purchase made under another account's token, or a subscription already
#: bound to another account (D7). Flat body, like ``not_subscribed``.
OWNED_BY_OTHER_ACCOUNT = "owned_by_other_account"

# A StoreKit transaction with its three-certificate chain is about 5 KB; a
# notification nests two of them inside a third. Far above either, and far
# below anything worth sending to a signature check.
_TRANSACTION_MAX = 64 * 1024
_NOTIFICATION_MAX = 256 * 1024


class TransactionBody(BaseModel):
    signed_transaction: str = Field(
        min_length=1, max_length=_TRANSACTION_MAX,
        description="The StoreKit 2 transaction, as the JWS the device received",
    )


class NotificationBody(BaseModel):
    signedPayload: str = Field(
        min_length=1, max_length=_NOTIFICATION_MAX,
        description="App Store Server Notifications v2 signed payload",
    )


def _require_app_store():
    store = get_app_store()
    if store is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="App Store purchases are not enabled")
    return store


def _owned_by_other_account() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={
            "detail": "This purchase belongs to another TraxJourney account.",
            "code": OWNED_BY_OTHER_ACCOUNT,
        },
    )


def _token_owner(sess, token: str) -> int | None:
    """The existing account whose store token ``token`` is, or None."""
    if not token:
        return None
    owner = sess.exec(
        select(Subscription.user_info_id).where(
            Subscription.store_account_token == token)
    ).first()
    if owner is None or sess.get(UserInfo, owner) is None:
        return None
    return owner


def _bound_elsewhere(sess, user_info_id: int, original_id: str, token: str) -> bool:
    """D7: the purchase was made under another existing account's token, or
    its subscription is already bound to another account."""
    owner = _token_owner(sess, token)
    if owner is not None and owner != user_info_id:
        return True
    row = subs.get_store_row(sess, APP_STORE, original_id)
    return row is not None and row.user_info_id != user_info_id


def _account_token(transaction: dict) -> str:
    """The purchase's ``appAccountToken``, as stored (lower case)."""
    return str(transaction.get("appAccountToken") or "").strip().lower()


def _read_state(store, original_id: str, environment: str, event_id: str = ""):
    """The subscription's status from the Server API, as a ``StoreState``.
    Outside any lock. 502 when Apple cannot say."""
    try:
        current = store.subscription_status(original_id, environment)
    except AppStoreUnavailable as exc:
        _log.warning("App Store: could not read subscription %s (%s)",
                     original_id[-8:], exc.reason)
        raise HTTPException(status_code=502, detail="Could not reach the App Store")
    state = state_from_status(current.status, current.transaction, current.renewal,
                              event_id=event_id)
    if state is None or state.external_id != original_id:
        # Logged by the translation. Unfinished on the device, so it comes
        # back once the server knows the state.
        raise HTTPException(status_code=502,
                            detail="Could not read the subscription's state")
    return state


@router.post("/transactions", response_model=BillingMeOut,
             summary="Record an App Store purchase")
def record_transaction(
    body: TransactionBody,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """A purchase or a restored purchase from the app (D10, D13).

    The app finishes the transaction only after a 200, so a 502 here leaves it
    to be sent again on the next launch. A 409 ``owned_by_other_account`` is
    final: the app finishes it and tells the user (D13).
    """
    store = _require_app_store()
    user_info_id = int(current_user["sub"])
    try:
        verified = store.verify_transaction(body.signed_transaction)
    except AppStoreInvalid as exc:
        _log.warning("App Store: transaction from account %s refused (%s)",
                     user_info_id, exc.reason)
        raise HTTPException(status_code=400, detail="Invalid transaction")
    except AppStoreUnavailable as exc:
        _log.warning("App Store: transaction from account %s not checked (%s)",
                     user_info_id, exc.reason)
        raise HTTPException(status_code=502, detail="Could not reach the App Store")

    transaction = verified.payload
    original_id = str(transaction.get("originalTransactionId") or "")
    if not original_id or transaction.get("type") != AUTO_RENEWABLE:
        raise HTTPException(status_code=400, detail="Not a subscription purchase")
    token = _account_token(transaction)

    # Refused before Apple is asked, and again under the lock before writing.
    with get_session() as sess:
        if _bound_elsewhere(sess, user_info_id, original_id, token):
            _log.warning("App Store: subscription %s is another account's — "
                         "refused for account %s", original_id[-8:], user_info_id)
            return _owned_by_other_account()

    state = _read_state(store, original_id, verified.environment)

    with get_session() as sess:
        subs.lock_account(sess, user_info_id)
        if sess.get(UserInfo, user_info_id) is None:
            sess.rollback()
            raise HTTPException(status_code=404, detail="User not found")
        if _bound_elsewhere(sess, user_info_id, original_id, token):
            sess.rollback()
            _log.warning("App Store: subscription %s became another account's "
                         "— refused for account %s", original_id[-8:], user_info_id)
            return _owned_by_other_account()
        applied = subs.apply_store_state(sess, user_info_id, state)
        if applied:
            sess.commit()
        else:
            sess.rollback()  # release the lock when nothing was written
    _log.info("App Store: %s → account %s plan=%s status=%s %s (%s)",
              original_id[-8:], user_info_id, state.plan, state.status,
              state.environment, "applied" if applied else "older than stored")
    return billing_me(current_user)


@router.post("/notifications", response_model=WebhookAck,
             summary="App Store Server Notifications v2")
def app_store_notification(body: NotificationBody):
    """Apply a notification (D10).

    Anything not acted on is still answered 200, or Apple sends it again for
    days. A notification for a subscription bound to no account — bought
    before the app sent it here, or of an account since deleted — is logged
    and answered 200: the app sends an unfinished purchase on its next launch.
    """
    store = _require_app_store()
    try:
        verified = store.verify_notification(body.signedPayload)
    except AppStoreInvalid as exc:
        _log.warning("App Store: notification refused (%s)", exc.reason)
        raise HTTPException(status_code=400, detail="Invalid notification")
    except AppStoreUnavailable as exc:
        _log.warning("App Store: notification not checked (%s)", exc.reason)
        raise HTTPException(status_code=502, detail="Could not reach the App Store")

    payload = verified.payload
    kind = "/".join(str(p) for p in (payload.get("notificationType"),
                                     payload.get("subtype")) if p)
    event_id = str(payload.get("notificationUUID") or "")
    transaction = verified.transaction
    if transaction is None or transaction.get("type") != AUTO_RENEWABLE:
        _log.info("App Store: notification %s (%s) is about no subscription — "
                  "ignoring", event_id, kind)
        return WebhookAck(received=True, applied=False)
    original_id = str(transaction.get("originalTransactionId") or "")
    token = _account_token(transaction)

    # D7: by the subscription first, then by the account it was bought under.
    with get_session() as sess:
        row = subs.get_store_row(sess, APP_STORE, original_id)
        owner = row.user_info_id if row is not None else _token_owner(sess, token)
    if owner is None:
        _log.info("App Store: notification %s (%s) for subscription %s matches "
                  "no account — ignoring", event_id, kind, original_id[-8:] or "(none)")
        return WebhookAck(received=True, applied=False)

    state = _read_state(store, original_id, verified.environment, event_id)

    with get_session() as sess:
        subs.lock_account(sess, owner)
        if sess.get(UserInfo, owner) is None:
            sess.rollback()
            _log.info("App Store: notification %s — account %s is gone, "
                      "ignoring", event_id, owner)
            return WebhookAck(received=True, applied=False)
        # Refuses, and logs, a row bound to another account meanwhile.
        applied = subs.apply_store_state(sess, owner, state)
        if applied:
            sess.commit()
        else:
            sess.rollback()  # release the lock when nothing was written
    _log.info("App Store: notification %s (%s) %s → account %s plan=%s status=%s (%s)",
              event_id, kind, original_id[-8:], owner, state.plan, state.status,
              "applied" if applied else "not applied")
    return WebhookAck(received=True, applied=applied)
