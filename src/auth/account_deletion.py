"""Full account deletion — every row and file owned by a user.

Shared by the self-service ``DELETE /api/auth/me`` and the admin-triggered
``DELETE /api/admin/users/{id}``. A single implementation avoids the two paths
drifting out of sync (or one of them leaking data the other cleans up).

DB rows are deleted first (children before parents, matching FK direction even
though SQLite enforcement is off in this project — Postgres deployments do
enforce it). On-disk files live under ``data/users/{id}/`` and must be purged
*outside* the DB session, mirroring the storage-walk pattern in
``src.admin.storage``.
"""
from __future__ import annotations

import shutil
import threading
import time
from dataclasses import dataclass, field

from sqlalchemy import or_, update
from sqlmodel import Session, select

from models.project_db import (
    DBEncounter,
    DBMemory,
    DBMemoryComment,
    DBMemoryLike,
    DBMemoryTranslation,
    DBPerson,
    DBPersonGroup,
    DBPhotoFetch,
    DBPhotoUpgradeScan,
    DBProject,
    DBProjectInvite,
    DBProjectItem,
    DBProjectMember,
    DBProjectPendingInvite,
    DBProjectSyncMeta,
    DBPosterJob,
    DBRouteJob,
    DBVideoJob,
    DBActivity,
    DBActivityGeoPrepared,
    DBShareMemoryContent,
    DBShareVisit,
    DBStravaCache,
    DBDeviceKey,
    DBJournalEntry,
    DBRecoveryWrap,
    delete_photo_upgrade_scans,
)
from models.billing import (
    PlanGrant,
    StoreSubscription,
    Subscription,
    SubscriptionRefund,
    UserUsage,
)
from models.user import (
    AppleToken,
    EmailVerification,
    ImmichToken,
    LocalUser,
    PasswordReset,
    PolarstepsToken,
    StravaToken,
    UserInfo,
)
from src.auth import apple
from src.auth.strava_deauth import deauthorize_strava
from src.project.member_journal import delete_member_journal, remove_journal_folders
from src.project.project_repo import ProjectRepo
from src.project.repo_core import bump_lock_version
from src.admin import storage as _storage_mod
from src.billing import play_store
from src.billing.gateway import GatewayError, get_gateway
from src.billing.play_events import purchase_from_resource
from src.billing.plans import APP_STORE, PLAY
from src.billing.refunds import withdrawal_window_open
from src.billing.subscriptions import IN_FORCE_STATUSES, lock_account
from src.billing.withdrawal import (
    DONE,
    FINAL,
    SETTLED,
    AccountGone,
    NotEligible,
    RefundInProgress,
    finish_pending,
    ledger_state,
    request_withdrawal,
    settle,
)
from src.exceptions.errors import AccountDeletionRefused
from src.utils.encryption_check import is_encrypted_envelope
from src.utils.logging import get_logger

_log = get_logger(__name__)

#: Refusal code for "may still bill, and no gateway to cancel it with".
BILLING_UNAVAILABLE = "billing_unavailable"

#: Provider statuses after which a subscription can never charge again.
#: Deliberately the complement of "may still bill" rather than a list of live
#: statuses: ``entitlements._LIVE_STATUSES`` answers "does this grant the plan",
#: which leaves out ``unpaid`` (invoices keep being generated), ``incomplete``
#: (the first invoice can still be paid) and ``paused`` (can resume) — all of
#: which could still take money from someone with no account left. An unknown
#: future status is cancelled too; cancelling one that turns out to be over
#: costs a round trip, not a refusal. ``none`` is a row that never had a
#: subscription (a free user, or an admin comp).
_ENDED_SUBSCRIPTION_STATUSES = frozenset({"", "none", "canceled", "incomplete_expired"})

#: The activity columns a client can encrypt: the list the #592 migration
#: (``b3e9d71c4a58``) reads to keep an encrypted row with its owner.
_ENCRYPTABLE_ACTIVITY_COLUMNS = (
    "name", "summary_polyline", "start_latlng_json", "end_latlng_json",
    "elevation_profile_json", "elevation_profile_low_res_json",
    "original_polyline", "original_elevation_profile_json",
    "original_start_latlng_json", "original_end_latlng_json",
)


def row_holds_envelope(row: DBActivity) -> bool:
    """Whether activity *row* holds a client-side E2EE envelope in any field:
    the exception to "the trip's owner owns every row" (#592, Decision 4)."""
    return any(is_encrypted_envelope(getattr(row, c))
               for c in _ENCRYPTABLE_ACTIVITY_COLUMNS)


def cancel_live_subscription(sess: Session, user_info_id: int) -> list[str]:
    """Stop everything that could still bill the user, before deleting (#429).

    Must run before any row is deleted: if it raises, the account is left
    exactly as it was, so the user can retry — and a retry is safe because the
    gateway treats an already-ended subscription as success. Writes nothing.
    Returns the ids of the subscriptions it cancelled.

    For every Stripe customer the account has — on its account row and on
    each of its Stripe subscription rows (#482, D12) — the provider decides,
    not our cached rows: they can say "none" while a checkout page opened
    earlier is still waiting to be paid. So every open checkout of each
    customer is expired and every running subscription cancelled. Only a
    subscription row with no customer is cancelled by its own id.

    App Store and Play subscriptions are not handled here (#581).

    Raises :class:`AccountDeletionRefused` when something may still bill and
    could not be stopped — including when this deployment has no payment
    gateway configured, since deleting the account would then orphan a paying
    customer. A user who never reached the provider never touches the gateway,
    so deletion works on an instance without billing.
    """
    row = sess.exec(
        select(Subscription).where(Subscription.user_info_id == user_info_id)
    ).first()
    rows = sess.exec(
        select(StoreSubscription).where(
            StoreSubscription.user_info_id == user_info_id,
            StoreSubscription.store == "stripe",
        )
    ).all()
    customers = list(dict.fromkeys(
        c for c in [row.provider_customer_id if row else ""]
        + [r.customer_id for r in rows] if c))
    statuses = [r.status or "" for r in rows]
    may_bill = any(s not in _ENDED_SUBSCRIPTION_STATUSES for s in statuses)
    loose = [r.external_id for r in rows
             if not r.customer_id and (r.status or "") not in _ENDED_SUBSCRIPTION_STATUSES]
    if not customers and not loose:
        return []

    gateway = get_gateway()
    if gateway is None:
        if not may_bill:
            # Billing was switched off after this account reached the provider.
            # Nothing can be asked, and our last word is that nothing runs;
            # refusing would make the account undeletable for good.
            return []
        # 409, not 502: nothing upstream failed and retrying will not help —
        # the server is not in a state where this deletion can be done.
        _log.warning(
            "Deletion of account %s refused: statuses %r may still bill customers "
            "%r and billing is not configured. Resolve it as described under "
            "\"Deleting an account\" in docs/BILLING.md.",
            user_info_id, statuses, customers,
        )
        raise AccountDeletionRefused(
            "This account has a paid plan that this server cannot cancel, "
            "because billing is not configured here. The account was not "
            "deleted. Please contact the administrator.",
            status_code=409, code=BILLING_UNAVAILABLE,
        )
    try:
        cancelled = []
        for customer_id in customers:
            cancelled += gateway.cancel_all_for_customer(customer_id)
        for subscription_id in loose:
            gateway.cancel_subscription(subscription_id)
            cancelled.append(subscription_id)
        return cancelled
    except GatewayError as exc:
        # 502: the payment provider failed. Retrying later may succeed.
        raise AccountDeletionRefused(
            "The paid plan on this account could not be cancelled, so the "
            "account was not deleted and nothing was removed. Please try "
            "again in a few minutes.",
            status_code=502, code="subscription_cancel_failed",
        ) from exc


@dataclass(frozen=True)
class PlayCancellation:
    """What :func:`cancel_play_subscriptions` did.

    ``purchases``: the ``(token, product id)`` of each purchase settled, for
    :func:`recheck_play_cancellations` once the account is gone.
    ``went_through``: at least one cancel was accepted by Google — not only
    refused for a purchase that had stopped already (U6R2-2).
    """

    purchases: list[tuple[str, str]] = field(default_factory=list)
    went_through: bool = False


def cancel_play_subscriptions(sess: Session, user_info_id: int) -> PlayCancellation:
    """Stop every Play subscription of the account that may still renew (#581, D12).

    Like :func:`cancel_live_subscription`: before the account lock and before
    any row is deleted, writes nothing, and raises
    :class:`AccountDeletionRefused` — 502 ``subscription_cancel_failed`` when
    Google could not cancel one, 409 ``billing_unavailable`` when this server
    no longer sells through Play — so the account is left as it was and the
    user can retry. Returns what it did (:class:`PlayCancellation`).

    Google's cancel stops renewal; the period already paid for runs out. Our
    cached status decides which rows are asked about: every one that is not
    over, a cancelled one included, since the user may have restored it in
    the Play Store since. A cancel Google refuses is checked by reading the
    purchase again, as ``api.billing_play._acknowledge`` does: one that will
    not renew by now (cancelled before, expired, or no longer kept by Google)
    is success.
    """
    rows = sess.execute(
        select(StoreSubscription.external_id, StoreSubscription.product_id,
               StoreSubscription.status)
        .where(StoreSubscription.user_info_id == user_info_id,
               StoreSubscription.store == PLAY)
    ).all()
    live = [(r.external_id, r.product_id) for r in rows
            if (r.status or "") not in _ENDED_SUBSCRIPTION_STATUSES]
    if not live:
        return PlayCancellation()
    if not play_store.configured():
        # 409, as for Stripe without a gateway: retrying will not help.
        _log.warning(
            "Deletion of account %s refused: Play subscriptions %r may still "
            "renew and Google Play billing is not configured",
            user_info_id, [token[-8:] for token, _product in live],
        )
        raise AccountDeletionRefused(
            "This account has a paid plan that this server cannot cancel, "
            "because billing is not configured here. The account was not "
            "deleted. Please contact the administrator.",
            status_code=409, code=BILLING_UNAVAILABLE,
        )
    refused = AccountDeletionRefused(
        "The paid plan on this account could not be cancelled, so the "
        "account was not deleted and nothing was removed. Please try "
        "again in a few minutes.",
        status_code=502, code="subscription_cancel_failed",
    )
    try:
        client = play_store.get_client()
    except play_store.PlayError as exc:
        _log.error("Deletion of account %s refused: %s", user_info_id, exc)
        raise refused from exc
    cancelled = []
    went_through = False
    for token, product_id in live:
        try:
            client.cancel(product_id, token)
        except play_store.PlayError as exc:
            if not _play_will_not_renew(client, token):
                _log.warning("Deletion of account %s refused: Play subscription "
                             "%s not cancelled: %s", user_info_id, token[-8:], exc)
                raise refused from exc
            _log.info("Deletion of account %s: cancel of Play subscription %s "
                      "refused (%s), but it will not renew", user_info_id,
                      token[-8:], exc)
        else:
            went_through = True
            _log.info("Deletion of account %s: Play subscription %s cancelled",
                      user_info_id, token[-8:])
        cancelled.append((token, product_id))
    return PlayCancellation(cancelled, went_through)


def _start_daemon(target, *args) -> threading.Thread:
    """Run ``target(*args)`` on a daemon thread; return the thread."""
    thread = threading.Thread(target=target, args=args, daemon=True,
                              name="play-recheck")
    thread.start()
    return thread


#: How :func:`delete_user_and_data` runs the re-check after its commit (U6R2-1):
#: off the request thread, so a slow Google cannot make a deletion that is done
#: look failed to the app. Tests swap it to run the re-check in line.
run_recheck = _start_daemon


def recheck_play_cancellations(user_info_id: int,
                               cancelled: list[tuple[str, str]]) -> None:
    """After the account is gone, cancel again what renews again (U6R1-1).

    A purchase the user restored in the Play Store between the deletion's
    cancel and its lock looks to the deletion exactly as it did when settled,
    so nothing there can tell. Google is never called under the lock, so each
    cancelled purchase is read once more here, after the commit, and one that
    is in force and will renew is cancelled again (WARNING). Never raises: the
    account is already deleted. A failure is logged at ERROR with what finds
    the order in the Play Console, for the owner to cancel it there.
    """
    if not cancelled:
        return
    try:
        client = play_store.get_client()
    except Exception as exc:  # never raises: the account is gone
        for token, product_id in cancelled:
            _log.error("Deleted account %s: Play subscription %s (product %s) not "
                       "re-checked after the deletion: %s — check it in the Play "
                       "Console", user_info_id, token[-8:], product_id, exc)
        return
    for token, product_id in cancelled:
        order = ""
        try:
            resource = client.get(token)
            order = str(resource.get("latestOrderId") or "")
            purchase = purchase_from_resource(resource, token, time.time())
            state = purchase.state
            if (state is None or state.status not in IN_FORCE_STATUSES
                    or state.cancel_at_period_end):
                continue
            _log.warning("Deleted account %s: Play subscription %s (order %s) "
                         "renews again after the deletion's cancel — cancelling "
                         "it again", user_info_id, token[-8:], order or "?")
            client.cancel(purchase.product_id or product_id, token)
        except play_store.InvalidPurchase:
            continue  # Google no longer keeps it: nothing left to renew
        except Exception as exc:  # PlayError, or anything else: never raises
            _log.error("Deleted account %s: Play subscription %s (product %s, "
                       "order %s) may still renew and could not be cancelled "
                       "again: %s — cancel it in the Play Console",
                       user_info_id, token[-8:], product_id, order or "?", exc)


def _play_will_not_renew(client, token: str) -> bool:
    """Whether Google says purchase *token* can no longer renew."""
    try:
        purchase = purchase_from_resource(client.get(token), token, time.time())
    except play_store.InvalidPurchase:
        return True  # Google no longer keeps it: nothing left to renew
    except play_store.PlayError:
        return False
    state = purchase.state
    return state is not None and (
        state.status in _ENDED_SUBSCRIPTION_STATUSES or bool(state.cancel_at_period_end))


def _window_state(sess: Session, user_info_id: int) -> tuple | None:
    """``(customer, contract start, contract subscription)``.

    Read as columns, fresh from the database, not off an ORM row the session
    may have loaded earlier with attributes a webhook has since changed.
    """
    row = sess.execute(
        select(
            Subscription.provider_customer_id,
            Subscription.contract_started_at,
            Subscription.contract_subscription_id,
        ).where(Subscription.user_info_id == user_info_id)
    ).first()
    return tuple(row) if row is not None else None


def record_deletion_withdrawal(sess: Session, user_info_id: int, now: float) -> None:
    """A deletion inside the window is a withdrawal: record it first (#441).

    Before anything is cancelled, like ``POST /withdraw``: the current
    contract's ledger row, with the request time and the contract's invoice
    frozen. A cancellation that then fails leaves it pending, and the
    deletion retried — even after the deadline — completes the same
    withdrawal. A contract whose start is not on record yet is handled after
    the cancellation, from Stripe (:func:`refund_inside_window`).
    """
    state = _window_state(sess, user_info_id)
    if state is None:
        return
    customer_id, start, subscription_id = state
    if not customer_id or not subscription_id or not start:
        return
    ledger = ledger_state(sess, subscription_id)
    if ledger in FINAL or (not ledger and not withdrawal_window_open(start, now)):
        return
    gateway = get_gateway()
    if gateway is None:
        return
    try:
        request_withdrawal(gateway, user_info_id=user_info_id, customer_id=customer_id,
                           subscription_id=subscription_id, contract_start=start,
                           requested_at=now)
    except AccountGone:
        return
    except RefundInProgress as exc:
        raise AccountDeletionRefused(
            "A refund for your plan is being processed right now, so the "
            "account was not deleted yet. Please try again in a few minutes.",
            status_code=409, code="refund_in_progress",
        ) from exc
    except GatewayError as exc:
        _log.error("Deletion of account %s refused: the withdrawal could not be "
                   "recorded at Stripe: %s", user_info_id, exc)
        raise AccountDeletionRefused(
            "The billing service could not be reached, so nothing was cancelled "
            "and the account was not deleted. Please try again in a few minutes.",
            status_code=502, code="refund_failed",
        ) from exc


def refund_inside_window(sess: Session, user_info_id: int, now: float) -> None:
    """Refund pro rata what deletion cancelled, inside the withdrawal window (#441).

    Runs after :func:`cancel_live_subscription` — so every cancellation has
    landed — and before any row is deleted:

    * every **pending** refund of the customer is completed, of any contract:
      its cancellation landed in time, so it is owed whatever came after;
    * the current contract's subscription is refunded if its window is open
      and its refund is not in the ledger yet. A ``done``, ``owed`` or
      ``settled`` refund is final and is not sent to Stripe again.

    Everything goes through the ledger (``src.billing.withdrawal.settle``), so
    a refund is made once, whatever else refunded it or is refunding it now.

    When the row has no contract start yet — the payment's webhook has not
    arrived — the start is taken from Stripe: the customer's most recently
    started paid-for subscription.

    Refuses the deletion (:class:`AccountDeletionRefused`) with 502 on a
    transient failure and 409 while another request is refunding; nothing is
    deleted and the user can retry. A refund recorded as *owed* does not
    refuse it: that record outlives the account, for the owner to settle
    (owner decision 2026-09-26).
    """
    state = _window_state(sess, user_info_id)
    if state is None:
        return
    customer_id, start, subscription_id = state
    # Every webhook that records a purchase names the customer, so a contract
    # always has one.
    if not customer_id:
        return
    gateway = get_gateway()
    if gateway is None:
        if start and subscription_id and withdrawal_window_open(start, now):
            # Only reachable when nothing may still bill (cancel_live_
            # subscription refused otherwise) and billing was switched off.
            _log.warning(
                "Deletion of account %s inside the withdrawal window: billing "
                "is not configured, so customer %s must be refunded by hand",
                user_info_id, customer_id,
            )
        return
    refunds = []
    try:
        if not start:
            latest = gateway.latest_subscription(customer_id)
            if latest is not None:
                subscription_id, start = latest
        refunds += finish_pending(gateway, user_info_id=user_info_id,
                                  customer_id=customer_id, now=now)
        if (subscription_id and ledger_state(sess, subscription_id) == ""
                and withdrawal_window_open(start, now)):
            try:
                refunds.append(settle(
                    gateway, user_info_id=user_info_id, customer_id=customer_id,
                    subscription_id=subscription_id, contract_start=start,
                    requested_at=now, now=now))
            except NotEligible:
                pass
    except RefundInProgress as exc:
        raise AccountDeletionRefused(
            "A refund for your plan is being processed right now, so the "
            "account was not deleted yet. Please try again in a few minutes.",
            status_code=409, code="refund_in_progress",
        ) from exc
    except AccountGone:
        return  # a concurrent deletion of this account got there first
    except GatewayError as exc:
        # ERROR, not a warning: a refusal Stripe keeps giving blocks the
        # deletion until someone looks (docs/BILLING.md, "Owed refunds").
        _log.error("Deletion of account %s refused: the refund failed and is "
                   "retried on the next attempt: %s", user_info_id, exc)
        raise AccountDeletionRefused(
            "Your paid plan was cancelled, but the refund for the unused part "
            "could not be issued, so the account was not deleted. Please try "
            "again later: it will still be refunded after the 14 days, and "
            "never twice.",
            status_code=502, code="refund_failed",
        ) from exc
    for refund in refunds:
        if refund.amount_cents or refund.owed_cents:
            _log.info("Deletion of account %s: refunded %s %s, owed %s",
                      user_info_id, refund.amount_cents, refund.currency,
                      refund.owed_cents)


#: The Stripe steps' refusals once this deletion has cancelled a Play
#: subscription (U6R1-2): "nothing was cancelled" would no longer be true.
_REFUSED_AFTER_PLAY = {
    "refund_failed": (
        "Your Google Play subscription was cancelled, but the billing service "
        "could not be reached, so the account was not deleted. Please try "
        "again in a few minutes."),
    "refund_in_progress": (
        "Your Google Play subscription was cancelled, but a refund for your "
        "plan is being processed right now, so the account was not deleted "
        "yet. Please try again in a few minutes."),
    "subscription_cancel_failed": (
        "Your Google Play subscription was cancelled, but your other paid "
        "plan could not be cancelled, so the account was not deleted. Please "
        "try again in a few minutes."),
    BILLING_UNAVAILABLE: (
        "Your Google Play subscription was cancelled, but this account also "
        "has a paid plan that this server cannot cancel, because billing is "
        "not configured here. The account was not deleted. Please contact the "
        "administrator."),
}


def _billing_state(sess: Session, user_info_id: int) -> tuple | None:
    """What deletion settles billing from: the account's Stripe customers, and
    its subscriptions in every store as ``(store, id, status, stops)``. None
    without any.

    ``stops`` is a Play subscription that will not renew: what deletion's own
    cancel leaves there (#581, D12), since Google's cancel stops renewal
    rather than ending the subscription. Always False elsewhere, where the
    status alone says whether a subscription can still bill.

    Read as columns, not as ORM rows: the session's identity map would hand
    back the objects loaded earlier, with their stale attributes.
    """
    account = sess.execute(
        select(Subscription.provider_customer_id)
        .where(Subscription.user_info_id == user_info_id)
    ).first()
    rows = sess.execute(
        select(StoreSubscription.store, StoreSubscription.external_id,
               StoreSubscription.status, StoreSubscription.customer_id,
               StoreSubscription.cancel_at_period_end)
        .where(StoreSubscription.user_info_id == user_info_id)
    ).all()
    if account is None and not rows:
        return None
    customers = {c for c in [account[0] if account else ""]
                 + [r.customer_id for r in rows] if c}
    return (frozenset(customers),
            frozenset((r.store, r.external_id, r.status or "",
                       r.store == PLAY and bool(r.cancel_at_period_end))
                      for r in rows))


def _billing_moved(settled: tuple | None, current: tuple | None) -> bool:
    """True when billing changed in a way that might leave something billing.

    Deletion's own cancellation makes Stripe send
    ``customer.subscription.deleted``, which can land before the deletion takes
    the lock and record that subscription as ``canceled`` — on its own row,
    new or not. That is the cancellation succeeding, not a reason to refuse.
    Its Play cancel likewise lands as a subscription that will not renew,
    whatever its status (one in a grace period turns ``active`` until it runs
    out). What must stop the deletion is a customer it never settled, or a
    subscription that appeared or moved to a state that can still bill
    (#482, #581, D12). Billing state that vanished is treated as moved: only a
    deletion removes it, and a deleted account is caught before this is asked.
    """
    if current == settled:
        return False
    if current is None:
        return True
    customers, rows = current
    settled_customers, settled_rows = settled if settled else (frozenset(), frozenset())
    if customers - settled_customers:
        return True
    return any(status not in _ENDED_SUBSCRIPTION_STATUSES and not stops
               for _store, _id, status, stops in rows - settled_rows)


def _unhook_split_pieces(sess: Session, head_id: int) -> None:
    """Unhook the split pieces of *head_id*, a row about to be deleted.

    Each piece is re-rooted on its nearest ancestor that its own trip holds,
    or, when the trip holds none, detached (split columns cleared), as the
    #592 migration repairs a family: no split link may name a missing row or
    cross trips (plan Decision 10).
    """
    links = {aid: (root, parent) for aid, root, parent in sess.exec(
        select(DBActivity.id, DBActivity.split_root_id, DBActivity.split_parent_id)
        .where((DBActivity.split_root_id == head_id)
               | (DBActivity.split_parent_id == head_id))
    ).all()}
    if not links:
        return
    holder = dict(sess.exec(
        select(DBProjectItem.activity_id, DBProjectItem.project_id)
        .where(DBProjectItem.activity_id.in_(sorted(links)))
    ).all())
    resolved: dict[int, tuple] = {}

    def resolve(aid: int) -> tuple:
        """``(root, parent)`` of piece *aid* once the head is gone."""
        if aid not in resolved:
            resolved[aid] = (None, None)    # guards a cyclic chain
            trip = holder.get(aid)
            seen: set[int] = set()
            ancestor = links[aid][1]
            while (ancestor in links and ancestor not in seen
                   and (trip is None or holder.get(ancestor) != trip)):
                seen.add(ancestor)
                ancestor = links[ancestor][1]
            if ancestor in links and trip is not None and holder.get(ancestor) == trip:
                top, _parent = resolve(ancestor)
                resolved[aid] = (top if top is not None else ancestor, ancestor)
        return resolved[aid]

    for aid in sorted(links):
        root, parent = resolve(aid)
        values = {"split_root_id": root, "split_parent_id": parent}
        if root is None:
            values["split_base_name"] = None
        sess.execute(update(DBActivity).where(DBActivity.id == aid).values(**values))


def _revoke_apple(user_info_id: int, refresh_token: str, client_id: str) -> None:
    """Revoke the account's Apple refresh token, best effort (#580).

    Never raises: Apple not configured here, a key that cannot sign and a
    failed revoke are each logged — class and fixed label, never the token —
    and the deletion goes on.
    """
    config = apple.load_apple_config()
    if not config.configured:
        _log.warning("Deletion of account %s: Apple token not revoked, Apple "
                     "sign-in is not configured (reason=not_configured)", user_info_id)
        return
    try:
        secret = apple.client_secret(config.team_id, config.key_id,
                                     config.private_key, client_id)
    except Exception as exc:
        _log.warning("Deletion of account %s: Apple token not revoked: %s "
                     "(reason=client_secret)", user_info_id, type(exc).__name__)
        return
    if not apple.revoke(refresh_token, client_id, secret):
        _log.warning("Deletion of account %s: Apple token not revoked "
                     "(reason=revoke_failed)", user_info_id)


def _evict_share_links(tokens: list[str], touched_project_ids: list[int]) -> None:
    """After the deletion's commit: drop what the share links still hold (#735).

    The deleted trips' links lose their cached lookups, then their tiles, as
    a revoke does (``api.project_shares._evict_revoked``): a tile eviction
    that fails is logged by exception type only (its text carries the path,
    token and all) and the deletion stands. The other users' trips the
    deletion took rows out of get their geo cache busted, which moves their
    links' generation.
    """
    from api.geo import bust_geo_cache
    from api.share import invalidate_share_cache
    from src.tile_renderer import invalidate_tile_cache

    for token in tokens:
        invalidate_share_cache(token)
    for token in tokens:
        try:
            invalidate_tile_cache(token)
        except Exception as exc:
            _log.warning("account deletion: clearing a share link's tiles failed (%s)",
                         type(exc).__name__)
    for project_id in touched_project_ids:
        bust_geo_cache(project_id)


def delete_user_and_data(sess: Session, user_info_id: int) -> None:
    """Delete a ``UserInfo`` and every row it owns, directly or via a project.

    Cancels any Stripe or Play subscription that may still bill first — and,
    inside the withdrawal window, refunds a Stripe one's unused part — and raises
    :class:`AccountDeletionRefused`, with nothing deleted, if either fails.

    Commits internally. Does not touch the filesystem — call
    :func:`purge_user_files` afterwards, outside any DB session.
    """
    settled = _billing_state(sess, user_info_id)
    now = time.time()
    # Play first: its cancel only stops renewal, so a Stripe step refusing
    # afterwards leaves less undone than the other way round.
    play = cancel_play_subscriptions(sess, user_info_id)
    try:
        record_deletion_withdrawal(sess, user_info_id, now)
        cancel_live_subscription(sess, user_info_id)
    except AccountDeletionRefused as exc:
        if not play.went_through or exc.code not in _REFUSED_AFTER_PLAY:
            raise
        raise AccountDeletionRefused(
            _REFUSED_AFTER_PLAY[exc.code], status_code=exc.status_code,
            code=exc.code) from exc
    refund_inside_window(sess, user_info_id, now)
    # Revoke the app at Strava (issue #440) once billing is settled, so a
    # refused deletion leaves Strava connected; before the account lock, like
    # the Stripe calls above, since it is a network round trip.
    # Only the token fields are kept, so no ORM row is held across the call.
    # Best effort — the token row goes below whatever Strava answered.
    strava_token = sess.exec(
        select(StravaToken).where(StravaToken.user_info_id == user_info_id)
    ).first()
    revoked_refresh = None
    if strava_token is not None:
        access, revoked_refresh = strava_token.access_token, strava_token.refresh_token
        deauthorize_strava(user_info_id, access, revoked_refresh)
    # Revoke the Apple token the same way (#580): plain fields, no lock, best
    # effort. Apple only accepts it under the client_id it was issued to (D5).
    apple_token = sess.execute(
        select(AppleToken.refresh_token, AppleToken.client_id)
        .where(AppleToken.user_info_id == user_info_id)
    ).first()
    revoked_apple = None
    if apple_token is not None and apple_token.refresh_token:
        revoked_apple = apple_token.refresh_token
        _revoke_apple(user_info_id, revoked_apple, apple_token.client_id)
    # Stripe was called without holding any lock (never hold SQLite's write
    # lock across the network). A webhook can land in that window and record
    # a first purchase on the row — a customer this deletion never cancelled.
    # So take the lock the webhook takes too, and only go on if billing is
    # still what was settled; otherwise roll back and let the retry cancel it.
    lock_account(sess, user_info_id)
    if sess.execute(
        select(UserInfo.id).where(UserInfo.id == user_info_id)
    ).first() is None:
        # A concurrent deletion of the same account won the lock and has
        # committed. What this call was asked to do is done; reporting "billing
        # changed" (or an error at all) would tell the user their account is
        # still there.
        sess.rollback()
        return
    if _billing_moved(settled, _billing_state(sess, user_info_id)):
        sess.rollback()
        raise AccountDeletionRefused(
            "Your billing changed while the account was being deleted, so "
            "nothing was removed. Please try again.",
            status_code=409, code="billing_changed",
        )
    # The server cannot cancel an App Store subscription (D12): it renews
    # until the user cancels it in the App Store, as the delete dialog said.
    for original_id, status in sess.execute(
        select(StoreSubscription.external_id, StoreSubscription.status)
        .where(StoreSubscription.user_info_id == user_info_id,
               StoreSubscription.store == APP_STORE)
    ).all():
        if (status or "") not in _ENDED_SUBSCRIPTION_STATUSES:
            _log.info("Deletion of account %s: App Store subscription %s is not "
                      "cancelled; it renews until cancelled in the App Store",
                      user_info_id, original_id[-8:])
    # A Strava refresh in flight may have rotated the tokens while Strava was
    # being called above (review R3-1): its callback commits the new ones,
    # and the row would go below still valid. Re-read under the lock — every
    # later write queues behind it — and, if the refresh token is not the one
    # revoked, revoke the row's tokens after the final commit, never here.
    # Columns, not the entity: the row object loaded above is in the identity
    # map and a re-select would hand back its stale attributes.
    rotated = None
    current_token = sess.execute(
        select(StravaToken.access_token, StravaToken.refresh_token)
        .where(StravaToken.user_info_id == user_info_id)
    ).first()
    if current_token is not None and current_token.refresh_token != revoked_refresh:
        rotated = (current_token.access_token, current_token.refresh_token)
    # An Apple sign-in on another device can likewise commit a new refresh
    # token while Apple was being called (review U3R1-1), possibly under the
    # other client_id (bundle id vs Services ID). Same re-read, same rule;
    # the revoke uses the client_id read here, not the one revoked above.
    rotated_apple = None
    current_apple = sess.execute(
        select(AppleToken.refresh_token, AppleToken.client_id)
        .where(AppleToken.user_info_id == user_info_id)
    ).first()
    if (current_apple is not None and current_apple.refresh_token
            and current_apple.refresh_token != revoked_apple):
        rotated_apple = (current_apple.refresh_token, current_apple.client_id)

    project_ids = sess.exec(
        select(DBProject.id).where(DBProject.user_info_id == user_info_id)
    ).all()
    memory_ids = sess.exec(
        select(DBMemory.id).where(DBMemory.project_id.in_(project_ids))
    ).all() if project_ids else []
    # Read before the trips go: their links' cached lookups and tiles are
    # dropped after the commit (#735).
    share_tokens = [t for pair in sess.execute(
        select(DBProject.share_token, DBProject.share_token_no_memories)
        .where(DBProject.id.in_(project_ids))
    ).all() for t in pair if t] if project_ids else []

    def _delete_all(model, *conditions) -> None:
        for row in sess.exec(select(model).where(*conditions)).all():
            sess.delete(row)

    if memory_ids:
        _delete_all(DBMemoryComment, DBMemoryComment.memory_id.in_(memory_ids))
        _delete_all(DBMemoryLike, DBMemoryLike.memory_id.in_(memory_ids))
        _delete_all(DBMemoryTranslation, DBMemoryTranslation.memory_id.in_(memory_ids))
        _delete_all(DBShareMemoryContent, DBShareMemoryContent.memory_id.in_(memory_ids))
    # Comments/likes/visits this user made on other people's shared projects.
    _delete_all(DBMemoryComment, DBMemoryComment.user_info_id == user_info_id)
    _delete_all(DBMemoryLike, DBMemoryLike.user_info_id == user_info_id)
    _delete_all(DBShareVisit, DBShareVisit.user_info_id == user_info_id)

    # Travel-companion footprint (issue #106): rows this user left in OTHER
    # users' projects, and membership/invite rows in both directions. Items
    # first (they reference the journal entries / encrypted activities being
    # removed). The journal entries this user wrote in other owners' trips
    # have their photos in those owners' folders (#726), not under
    # ``data/users/{id}/``: they go through delete_member_journal, which
    # advances each trip's lock before reading the entries, and their folders
    # are removed after the commit, the bytes given back to each owner. The
    # entries of this user's own trips go with the project block below, their
    # files with purge_user_files. On SQLite the trips are listed under
    # lock_account's write lock, so no entry of this user lands in another
    # trip meanwhile.
    journal_trip_ids = sorted(set(sess.exec(
        select(DBJournalEntry.project_id)
        .join(DBProject, DBProject.id == DBJournalEntry.project_id)
        .where(DBJournalEntry.user_info_id == user_info_id,
               DBProject.user_info_id != user_info_id)
    ).all()))
    # Activity rows (#592, plan Decision 4). A row belongs to the one trip
    # holding it and is owned by that trip's owner, so the rows of this user's
    # own trips go with those trips, whoever owns them, and the rows this user
    # brought into other users' trips stay there, the trip owner's. The one
    # exception is a row holding encrypted fields: it keeps the account whose
    # key encrypted it, nobody else can read it, so it goes with that account,
    # its items too (review R2-5).
    own_trip_rows = set(sess.exec(
        select(DBProjectItem.activity_id).where(
            DBProjectItem.project_id.in_(project_ids),
            DBProjectItem.activity_id.is_not(None))
    ).all()) if project_ids else set()
    owned_rows = set(sess.exec(
        select(DBActivity.id).where(DBActivity.user_info_id == user_info_id)
    ).all())
    held_elsewhere = sess.exec(
        select(DBProjectItem.activity_id, DBProjectItem.project_id,
               DBProject.user_info_id)
        .join(DBProject, DBProject.id == DBProjectItem.project_id)
        .where(DBProjectItem.activity_id.in_(sorted(owned_rows)),
               DBProject.user_info_id != user_info_id)
        .order_by(DBProjectItem.project_id, DBProjectItem.activity_id)
    ).all() if owned_rows else []
    encrypted = {row.id for row in sess.exec(select(DBActivity).where(
        DBActivity.id.in_(sorted({aid for aid, _pid, _owner in held_elsewhere})))).all()
        if row_holds_envelope(row)} if held_elsewhere else set()
    withdrawn = [(aid, pid) for aid, pid, _owner in held_elsewhere if aid in encrypted]
    # A plaintext row still owned here breaks Decision 4 (every writer hands
    # it to the trip owner): it is handed over now, as that writer would have.
    handed_over: dict[int, int] = {}
    for aid, _pid, trip_owner in held_elsewhere:
        if aid not in encrypted:
            handed_over.setdefault(aid, trip_owner)
    # The item rows about to go can belong to *other* users' shared projects
    # (issue #106). Collect those projects before deleting, so the lock can be
    # advanced for each: a structural save_project that loaded before this
    # deletion would otherwise pass its compare-and-swap and re-insert the item
    # rows from its snapshot, pointing at journal entries and activities that no
    # longer exist. Same hazard the delete_* endpoints carry (issue #173).
    touched_project_ids: set[int] = {pid for _aid, pid in withdrawn}
    # Bump before the deletes, not after: bump_lock_version issues a Core
    # UPDATE, which autoflushes whatever is pending, so bumping last would take
    # the item rows before the project row — the inverse of save_project's
    # order, and the lock-order inversion issue #398 documents. Harmless on
    # SQLite (single writer) but free to get right here. delete_member_journal
    # bumps its trip itself, so each trip is advanced once.
    deleted_journals = [delete_member_journal(sess, pid, user_info_id)
                        for pid in journal_trip_ids]
    for touched in touched_project_ids - set(journal_trip_ids):
        bump_lock_version(sess, touched)
    touched_project_ids.update(journal_trip_ids)
    if touched_project_ids:
        # Their cached totals counted what goes (review U7R1-1).
        sess.execute(update(DBProject)
                     .where(DBProject.id.in_(sorted(touched_project_ids)))
                     .values(stats_json=None))  # recomputed on the next read
    for aid, pid in withdrawn:
        _log.info("Deletion of account %s: encrypted activity %s removed from "
                  "trip %s, which only that account could read",
                  user_info_id, aid, pid)
    if encrypted:
        _delete_all(DBProjectItem, DBProjectItem.activity_id.in_(sorted(encrypted)))
    for aid, trip_owner in sorted(handed_over.items()):
        _log.warning("Deletion of account %s: plaintext activity %s it still "
                     "owned in a trip of account %s is handed to that account",
                     user_info_id, aid, trip_owner)
        sess.execute(update(DBActivity).where(DBActivity.id == aid)
                     .values(user_info_id=trip_owner))
    _delete_all(DBProjectMember, DBProjectMember.user_info_id == user_info_id)
    _delete_all(DBProjectInvite, DBProjectInvite.created_by == user_info_id)
    # Pending invites (issue #110) point at the sender via invited_by, so they
    # outlive them as dangling rows unless removed here.
    _delete_all(DBProjectPendingInvite,
                DBProjectPendingInvite.invited_by == user_info_id)
    _delete_all(EmailVerification,
                EmailVerification.user_info_id == user_info_id)
    _delete_all(PasswordReset, PasswordReset.user_info_id == user_info_id)
    if project_ids:
        _delete_all(DBProjectMember, DBProjectMember.project_id.in_(project_ids))
        _delete_all(DBProjectInvite, DBProjectInvite.project_id.in_(project_ids))
        _delete_all(DBProjectPendingInvite,
                    DBProjectPendingInvite.project_id.in_(project_ids))

    # Jobs this user started, on their own trips or as a companion on someone
    # else's, removed before the projects they point at. Their output files
    # live under ``data/users/{id}/`` (posters/, videos/) and go with
    # purge_user_files. Jobs another user started on this user's trips are
    # that user's rows, with files under that user's folder, and stay.
    _delete_all(DBPosterJob, DBPosterJob.user_info_id == user_info_id)
    _delete_all(DBVideoJob, DBVideoJob.user_info_id == user_info_id)
    _delete_all(DBRouteJob, DBRouteJob.user_info_id == user_info_id)
    # Photo-upgrade scans (issue #33, D8): this user's own, on any trip, and
    # every scan of this user's trips, which go with the trips. Their album
    # photos and suggestions with them.
    scan_owned = DBPhotoUpgradeScan.user_info_id == user_info_id
    if project_ids:
        scan_owned = or_(scan_owned,
                         DBPhotoUpgradeScan.project_id.in_(project_ids))
    delete_photo_upgrade_scans(sess, scan_owned)
    # Background photo fetch records (#716): those of this user's trips, and
    # any measured against this user's storage.
    fetch_owned = DBPhotoFetch.account_id == user_info_id
    if project_ids:
        fetch_owned = or_(fetch_owned, DBPhotoFetch.project_id.in_(project_ids))
    _delete_all(DBPhotoFetch, fetch_owned)

    if project_ids:
        _delete_all(DBMemory, DBMemory.project_id.in_(project_ids))
        _delete_all(DBJournalEntry, DBJournalEntry.project_id.in_(project_ids))
        _delete_all(DBEncounter, DBEncounter.project_id.in_(project_ids))
        _delete_all(DBPerson, DBPerson.project_id.in_(project_ids))
        _delete_all(DBPersonGroup, DBPersonGroup.project_id.in_(project_ids))
        _delete_all(DBShareVisit, DBShareVisit.project_id.in_(project_ids))
        _delete_all(DBProjectSyncMeta, DBProjectSyncMeta.project_id.in_(project_ids))
        _delete_all(DBProjectItem, DBProjectItem.project_id.in_(project_ids))
        _delete_all(DBProject, DBProject.id.in_(project_ids))
    # Entries of this user that no trip holds any more, which neither of the
    # two paths above reaches.
    _delete_all(DBJournalEntry, DBJournalEntry.user_info_id == user_info_id)

    # Every item naming them is gone now: the rows of this user's own trips,
    # their encrypted rows in other trips, and their rows no trip holds.
    ProjectRepo().delete_unreferenced_activities(sess, own_trip_rows | owned_rows)
    # What still names this user is a split head kept because pieces another
    # trip holds name it (delete_unreferenced_activities keeps a family whole).
    # An encrypted one goes with the account like every other encrypted row
    # (review U7R1-2), its pieces unhooked from it. A plaintext one goes to the
    # owner of such a piece, so no row is left owned by an account that no
    # longer exists.
    for aid in sess.exec(
        select(DBActivity.id).where(DBActivity.user_info_id == user_info_id)
    ).all():
        if row_holds_envelope(sess.get(DBActivity, aid)):
            _log.info("Deletion of account %s: encrypted activity %s, the head "
                      "of split pieces, is deleted and its pieces unhooked",
                      user_info_id, aid)
            _unhook_split_pieces(sess, aid)
            _delete_all(DBActivityGeoPrepared, DBActivityGeoPrepared.activity_id == aid)
            _delete_all(DBActivity, DBActivity.id == aid)
            continue
        heir = sess.exec(select(DBActivity.user_info_id).where(
            DBActivity.split_root_id == aid,
            DBActivity.user_info_id != user_info_id)).first()
        if heir is None:
            _delete_all(DBActivityGeoPrepared, DBActivityGeoPrepared.activity_id == aid)
            _delete_all(DBActivity, DBActivity.id == aid)
            continue
        _log.warning("Deletion of account %s: activity %s, the head of split "
                     "pieces another account holds, is handed to account %s",
                     user_info_id, aid, heir)
        sess.execute(update(DBActivity).where(DBActivity.id == aid)
                     .values(user_info_id=heir))
    # The rows imported through this user's Strava connection stay in their
    # trips, with no Strava account to refresh them from (Decision 5).
    sess.execute(update(DBActivity)
                 .where(DBActivity.strava_user_id == user_info_id)
                 .values(strava_user_id=None))
    _delete_all(DBStravaCache, DBStravaCache.user_info_id == user_info_id)
    _delete_all(StravaToken, StravaToken.user_info_id == user_info_id)
    _delete_all(AppleToken, AppleToken.user_info_id == user_info_id)
    _delete_all(PolarstepsToken, PolarstepsToken.user_info_id == user_info_id)
    _delete_all(DBDeviceKey, DBDeviceKey.user_info_id == user_info_id)
    _delete_all(DBRecoveryWrap, DBRecoveryWrap.user_info_id == user_info_id)
    _delete_all(ImmichToken, ImmichToken.user_info_id == user_info_id)
    # Billing rows (issue #121). Any subscription that could still bill was
    # cancelled at the provider by cancel_live_subscription above (issue #429),
    # or at Google by cancel_play_subscriptions; App Store rows go too (D12).
    # The refund ledger (#441) is keyed by Stripe customer, not by account:
    # finished refunds (done, settled) go with the account; one recorded as
    # owed stays until the owner settles it, as the privacy policy says.
    customer_ids = sorted({c for c in [*sess.exec(
        select(Subscription.provider_customer_id)
        .where(Subscription.user_info_id == user_info_id)
    ).all(), *sess.exec(
        select(StoreSubscription.customer_id)
        .where(StoreSubscription.user_info_id == user_info_id)
    ).all()] if c})
    if customer_ids:
        _delete_all(SubscriptionRefund,
                    SubscriptionRefund.customer_id.in_(customer_ids),
                    SubscriptionRefund.state.in_((DONE, SETTLED)))
    _delete_all(StoreSubscription, StoreSubscription.user_info_id == user_info_id)
    _delete_all(PlanGrant, PlanGrant.user_info_id == user_info_id)
    _delete_all(Subscription, Subscription.user_info_id == user_info_id)
    _delete_all(UserUsage, UserUsage.user_info_id == user_info_id)

    user_info = sess.get(UserInfo, user_info_id)
    local_auth_id = user_info.local_auth_id if user_info else None
    if user_info is not None:
        sess.delete(user_info)
    sess.flush()

    if local_auth_id is not None:
        local_user = sess.get(LocalUser, local_auth_id)
        if local_user is not None:
            sess.delete(local_user)

    sess.commit()
    _evict_share_links(share_tokens, sorted(touched_project_ids))
    # Committed, so no write lock is held: each folder is removed under its
    # entry's photo lock (src/project/member_journal.py).
    for deleted in deleted_journals:
        remove_journal_folders(deleted)
    if rotated is not None:
        deauthorize_strava(user_info_id, *rotated)
    if rotated_apple is not None:
        _revoke_apple(user_info_id, *rotated_apple)
    # Committed: the account is gone. The re-check calls Google, up to twice
    # per purchase, so it runs on its own thread; it only logs (U6R2-1).
    if play.purchases:
        run_recheck(recheck_play_cancellations, user_info_id, play.purchases)


def purge_user_files(user_id: int) -> None:
    """Remove ``data/users/{id}/`` (photos, avatars, …). No-op if absent."""
    shutil.rmtree(_storage_mod._user_dir(user_id), ignore_errors=True)
