"""Google Play purchases and notifications (#581).

Routes:
    POST /api/billing/play/purchases     — the app reports a purchase → BillingMeOut
    POST /api/billing/play/notifications — Real-time Developer Notifications (Pub/Sub push)

Both answer 404 when Play is not configured (``play_store.configured``).

Nothing a client or a push says about a purchase is trusted as it is: the
token is read again from Google (``subscriptionsv2.get``) and only that answer
is stored (D6, E2). The read time, taken just before the call, is the ordering
guard (D3): a read started earlier never overwrites one started later.

Lock discipline as ``api.billing._handle_webhook``: Google is never called
while the account's lock is held. Read from Google, then lock, check, write,
commit — then acknowledge, outside the lock. Recording before acknowledging
means nothing is acknowledged that we failed to record; an acknowledgement
that fails answers 502, and the retry (the app's, or Pub/Sub's) reads the
purchase again and acknowledges it then.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlmodel import select
from starlette.concurrency import run_in_threadpool

from api.billing import BillingMeOut, WebhookAck, billing_me
from api.deps import get_current_user
from models.billing import Subscription
from models.db import get_session
from models.user import UserInfo
from src.billing import play_store
from src.billing import subscriptions as subs
from src.billing.play_events import (
    PlayPurchase,
    notification_from_push,
    purchase_from_resource,
)
from src.billing.plans import PLAY
from src.utils.logging import get_logger

_log = get_logger(__name__)

router = APIRouter(prefix="/api/billing/play", tags=["billing"])

#: The purchase is tied to another account (D7). The app completes it anyway:
#: it will never succeed here, and an unfinished one comes back on every launch.
OWNED_BY_OTHER_ACCOUNT = "owned_by_other_account"

#: A push body is a few hundred bytes; anything far larger is not one.
_PUSH_BODY_MAX = 64 * 1024


class PlayPurchaseBody(BaseModel):
    product_id: str = Field(max_length=200,
                            description="Play subscription id the app bought")
    purchase_token: str = Field(min_length=1, max_length=4096,
                                description="Play purchase token")


def _require_play() -> play_store.PlayClient:
    if not play_store.configured():
        # As for Stripe: on a server that does not sell through Play, this
        # route does not exist.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="Google Play billing is not enabled")
    try:
        return play_store.get_client()
    except play_store.PlayError:
        raise HTTPException(status_code=502, detail="Could not reach Google Play")


def _owned_by_other_account() -> JSONResponse:
    # Flat body with a top-level ``code``, like api.billing's 409s.
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": "This purchase belongs to another TraxJourney account.",
                 "code": OWNED_BY_OTHER_ACCOUNT},
    )


def _token_owner(sess, account_token: str) -> int | None:
    """The existing account a ``store_account_token`` belongs to, or None."""
    if not account_token:
        return None
    owner = sess.exec(
        select(Subscription.user_info_id)
        .where(Subscription.store_account_token == account_token)
    ).first()
    if owner is None or sess.get(UserInfo, owner) is None:
        return None
    return owner


def _apply(sess, user_info_id: int, purchase: PlayPurchase) -> bool:
    """Write the purchase, and end the one it replaced. Caller commits."""
    applied = subs.apply_store_state(sess, user_info_id, purchase.state)
    if purchase.linked is not None:
        subs.apply_store_state(sess, user_info_id, purchase.linked)
    return applied


def _should_acknowledge(purchase: PlayPurchase) -> bool:
    """Pending, and paid for: a purchase still pending payment, or one
    already over, is not acknowledged."""
    return (purchase.ack_pending and purchase.state is not None
            and purchase.state.status in subs.IN_FORCE_STATUSES)


def _fetch(client, token: str, revoked_at: float = 0.0) -> PlayPurchase:
    """Read the purchase from Google; the read's start is the guard (D3)."""
    fetched_at = time.time()
    resource = client.get(token)
    return purchase_from_resource(resource, token, fetched_at, revoked_at)


@router.post("/purchases", response_model=BillingMeOut,
             summary="Verify a Google Play purchase")
def play_purchase(
    body: PlayPurchaseBody,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Read the purchase from Google, bind it to the caller, record it,
    acknowledge it if nobody has, and answer the caller's billing state.

    Binding (D7): a purchase made under another existing account's token, or
    already recorded for another account, is 409 ``owned_by_other_account``
    and nothing is written. A token of no account (deleted), the caller's, or
    none at all (an older purchase restored) binds to the caller.
    """
    client = _require_play()
    user_info_id = int(current_user["sub"])
    token = body.purchase_token
    try:
        purchase = _fetch(client, token)
    except play_store.InvalidPurchase as exc:
        _log.warning("Play purchase for account %s refused: %s", user_info_id, exc)
        raise HTTPException(status_code=400, detail="Not a valid Google Play purchase")
    except play_store.PlayError as exc:
        _log.warning("Play purchase for account %s: %s", user_info_id, exc)
        raise HTTPException(status_code=502, detail="Could not reach Google Play")
    if purchase.state is None:
        # A state we do not map (logged): retried until a release knows it.
        raise HTTPException(status_code=502, detail="Could not verify the purchase")
    if body.product_id and purchase.product_id and body.product_id != purchase.product_id:
        _log.warning("Play purchase %s: app said %s, Google says %s — keeping Google's",
                     token[-8:], body.product_id, purchase.product_id)

    with get_session() as sess:
        subs.lock_account(sess, user_info_id)
        if sess.get(UserInfo, user_info_id) is None:
            sess.rollback()
            raise HTTPException(status_code=404, detail="User not found")
        owner = _token_owner(sess, purchase.account_token)
        row = subs.get_store_row(sess, PLAY, token)
        other = (owner if owner not in (None, user_info_id)
                 else row.user_info_id if row is not None
                 and row.user_info_id != user_info_id else None)
        if other is not None:
            sess.rollback()
            _log.warning("Play purchase %s belongs to account %s, not %s — refused",
                         token[-8:], other, user_info_id)
            return _owned_by_other_account()
        applied = _apply(sess, user_info_id, purchase)
        sess.commit()
    if applied:
        _log.info("Billing: play %s → account %s plan=%s status=%s",
                  token[-8:], user_info_id, purchase.state.plan, purchase.state.status)

    if _should_acknowledge(purchase):
        _acknowledge(client, purchase, body.product_id)
    return billing_me(current_user)


def _acknowledge(client, purchase: PlayPurchase, fallback_product: str = "") -> None:
    """Acknowledge the purchase; 502 unless it ends up acknowledged.

    The app's route and the purchase's push can both read it pending and both
    acknowledge; Google may refuse the second. So a refusal is checked by
    reading the purchase again: acknowledged by now is success (U4R1-2).
    """
    token = purchase.token
    product = purchase.product_id or fallback_product
    try:
        client.acknowledge(product, token)
    except play_store.PlayError as exc:
        try:
            done = not purchase_from_resource(
                client.get(token), token, time.time()).ack_pending
        except play_store.PlayError:
            done = False
        if done:
            _log.info("Play purchase %s: acknowledge refused (%s), but it is "
                      "acknowledged already", token[-8:], exc)
            return
        _log.warning("Play purchase %s: could not acknowledge: %s", token[-8:], exc)
        raise HTTPException(status_code=502, detail="Could not reach Google Play")
    _log.info("Billing: play %s acknowledged", token[-8:])


@router.post("/notifications", response_model=WebhookAck,
             summary="Google Play Real-time Developer Notification")
async def play_notification(request: Request):
    """Apply a Real-time Developer Notification, pushed by Pub/Sub.

    Trusted only after the push's OIDC token checks out (401 otherwise),
    before the body is parsed. Only the body is read here, on the event loop,
    and no further than :data:`_PUSH_BODY_MAX` (413 beyond it), since nobody
    is authenticated yet (U4R2-1). Everything after it runs in the threadpool,
    like the Stripe webhook: the token check fetches Google's certificates,
    and the rest calls Google and can wait for an account's lock (U4R1-1).
    Anything not acted on is answered 200, or Pub/Sub would deliver it again
    and again.
    """
    client = _require_play()
    authorization = request.headers.get("authorization", "")
    payload = await _read_capped(request)
    return await run_in_threadpool(_handle_notification, client, authorization,
                                   payload)


async def _read_capped(request: Request) -> bytes:
    """The body, or 413 as soon as it passes :data:`_PUSH_BODY_MAX`.

    A declared length over the cap is refused before anything is read; an
    undeclared one is read as a stream and refused once past it, as
    ``api.auth.apple_callback`` does.
    """
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > _PUSH_BODY_MAX:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                            detail="Request too large")
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > _PUSH_BODY_MAX:
            raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                                detail="Request too large")
    return bytes(raw)


def _handle_notification(client, authorization: str, payload: bytes) -> WebhookAck:
    """The blocking part of :func:`play_notification`: check, then apply."""
    try:
        play_store.verify_push(authorization)
    except play_store.PushRejected as exc:
        _log.warning("Play push refused: %s", exc)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Invalid push token")
    try:
        envelope = json.loads(payload or b"{}")
    except ValueError:
        _log.warning("Play push: body is not JSON — ignored")
        return WebhookAck(received=True, applied=False)
    notification = notification_from_push(envelope, play_store.package_name())
    if notification is None:
        return WebhookAck(received=True, applied=False)
    if notification.kind == "test":
        _log.info("Play push %s: test notification", notification.message_id)
        return WebhookAck(received=True, applied=False)

    token = notification.token
    try:
        purchase = _fetch(client, token, notification.revoked_at)
    except play_store.InvalidPurchase as exc:
        # Google no longer keeps it (a purchase long expired): nothing to read,
        # and asking again will not change that.
        _log.info("Play push %s: %s — ignored", notification.message_id, exc)
        return WebhookAck(received=True, applied=False)
    except play_store.PlayError as exc:
        _log.warning("Play push %s: %s", notification.message_id, exc)
        raise HTTPException(status_code=502, detail="Could not reach Google Play")
    if purchase.state is None:
        return WebhookAck(received=True, applied=False)  # logged; not applied (D4)

    # The account: the one the purchase is recorded for, else the one whose
    # token it was bought under (D7).
    with get_session() as sess:
        row = subs.get_store_row(sess, PLAY, token)
        owner = (row.user_info_id if row is not None
                 else _token_owner(sess, purchase.account_token))
    if owner is None:
        # One still renewing may be billing a deleted account (U6R1-1), or
        # belong to another deployment: not cancelled here, but worth a look.
        renews = (purchase.state.status in subs.IN_FORCE_STATUSES
                  and not purchase.state.cancel_at_period_end)
        _log.log(logging.WARNING if renews else logging.INFO,
                 "Play push %s: purchase %s matches no account%s — ignored",
                 notification.message_id, token[-8:],
                 " and will renew" if renews else "")
        return WebhookAck(received=True, applied=False)

    with get_session() as sess:
        subs.lock_account(sess, owner)
        if sess.get(UserInfo, owner) is None:
            sess.rollback()
            _log.info("Play push %s: account %s is gone — ignored",
                      notification.message_id, owner)
            return WebhookAck(received=True, applied=False)
        applied = _apply(sess, owner, purchase)
        sess.commit()
    if applied:
        _log.info("Billing: play %s → account %s plan=%s status=%s (push %s, type %s)",
                  token[-8:], owner, purchase.state.plan, purchase.state.status,
                  notification.message_id, notification.notification_type)

    # Bound to an account and still pending: acknowledged here too, so an app
    # killed after paying cannot cost the user an automatic refund (R1-4).
    if _should_acknowledge(purchase):
        _acknowledge(client, purchase, notification.product_id)
    return WebhookAck(received=True, applied=applied)
