"""Session epochs: what ends an account's other sessions (#693, Decision 4).

Every session token carries the account's ``UserInfo.session_epoch`` as its
``sep`` claim, and :func:`api.deps.get_current_user` accepts a token only while
the two match. Incrementing the epoch, in the same transaction as a password
write, therefore ends every session issued before it. A token without ``sep``
(issued before this shipped) counts as 0.

**The epoch is cached in process memory** (Decision 5), so an authenticated
request reads the database once per account, not once per request. That is
correct because there is one API process (``entrypoint.sh``, E1); the RQ
workers never authenticate a request. A second API process would keep its own
cache and miss the other's bumps, so going wider means moving this state.

Two rules keep the cache from ever accepting a token the database would not:

- **A cached epoch never goes down.** A miss that read epoch N before a bump
  committed may store N after the bump stored N+1; keeping the larger value
  stops that miss from reviving every pre-bump token (review R1-1).
- **A deleted account stays deleted.** :func:`forget` leaves a tombstone that
  no later store replaces, so a miss that read the row before the deletion
  committed cannot bring it back (review R1-2, R2-1). Account ids are never
  reused (``sqlite_autoincrement``), so a tombstone is never wrong.
"""
from __future__ import annotations

import threading
from typing import Dict, Optional, Set

from sqlalchemy import update
from sqlmodel import Session, select

from models.db import get_session
from models.user import UserInfo


class _EpochCache:
    """User id → epoch, plus the ids of deleted accounts, behind one lock."""

    def __init__(self) -> None:
        self._epochs: Dict[int, int] = {}
        self._deleted: Set[int] = set()
        self._lock = threading.Lock()

    def get(self, user_id: int) -> tuple[bool, Optional[int]]:
        """``(known, epoch)``: known is False on a miss; epoch is None for a
        deleted account."""
        with self._lock:
            if user_id in self._deleted:
                return True, None
            if user_id in self._epochs:
                return True, self._epochs[user_id]
            return False, None

    def store(self, user_id: int, epoch: int) -> Optional[int]:
        """Record *epoch* unless a larger one or a tombstone is already there.
        Returns what the cache holds afterwards (None for a deleted account)."""
        with self._lock:
            if user_id in self._deleted:
                return None
            kept = max(self._epochs.get(user_id, epoch), epoch)
            self._epochs[user_id] = kept
            return kept

    def tombstone(self, user_id: int) -> None:
        with self._lock:
            self._epochs.pop(user_id, None)
            self._deleted.add(user_id)

    def clear(self) -> None:
        with self._lock:
            self._epochs.clear()
            self._deleted.clear()


_cache = _EpochCache()


def _read_epoch(user_id: int) -> Optional[int]:
    """The account's epoch in the database; None when it has no row."""
    with get_session() as sess:
        return sess.exec(
            select(UserInfo.session_epoch).where(UserInfo.id == user_id)
        ).first()


def current_epoch(user_id: int) -> Optional[int]:
    """The account's current epoch, from the cache or else the database. None
    when the account does not exist or was deleted.

    A missing row is not cached: it only happens for a deleted account, which
    is rejected either way, or after a restart dropped its tombstone.
    """
    known, epoch = _cache.get(user_id)
    if known:
        return epoch
    read = _read_epoch(user_id)
    if read is None:
        return None
    # A bump or a deletion may have landed since the read: store() keeps the
    # larger epoch and never replaces a tombstone, and its answer is the one
    # to use.
    return _cache.store(user_id, read)


def bump(sess: Session, user_info: UserInfo) -> int:
    """Increment the account's epoch in *sess*'s transaction; the caller
    commits, then calls :func:`remember` with the result.

    The increment is done in SQL, not read-modify-write, so two writers racing
    on one account (a password change and an admin reset) end on two distinct
    epochs: the later one ends the earlier one's session too. The flush takes
    the row's write lock, so the value read back is this transaction's own.
    """
    sess.execute(
        update(UserInfo)
        .where(UserInfo.id == user_info.id)
        .values(session_epoch=UserInfo.session_epoch + 1)
    )
    sess.refresh(user_info, ["session_epoch"])
    return user_info.session_epoch


def remember(user_id: int, epoch: int) -> None:
    """Record a bumped epoch, once its transaction has committed. Never lowers
    the cached value and never revives a deleted account."""
    _cache.store(user_id, epoch)


def forget(user_id: int) -> None:
    """Mark the account deleted, once its deletion has committed. Every later
    lookup answers None, whatever a miss or a :func:`remember` stores after."""
    _cache.tombstone(user_id)


def reset() -> None:
    """Empty the cache. For tests: every test builds a fresh database whose
    ids restart at 1, so one test's epochs and tombstones would otherwise
    apply to the next one's accounts."""
    _cache.clear()
