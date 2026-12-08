"""Memory photos fetched from a URL in the background (#716, Decisions 3, 4).

``POST /api/memories/{id}/photos/from-url`` answers 202 and fetches later, so
the request cannot say what became of the photo. ``photo_fetch`` keeps what is
still running (``queued``) and what a plan left out (``left_out``), one row
per (memory, URL); a fetch that stores its photo, finds it a duplicate or
fails for any other reason deletes its row. :func:`summary` is the one read
the app needs: whether fetches are still running, and what was left out.

Posting a URL again replaces its row by a delete and an insert, so the row
gets a new id (``sqlite_autoincrement``): the task holding the old id then
finds it gone, and :func:`finish` records nothing for it.
"""
from __future__ import annotations

import hashlib
import time

from sqlalchemy import delete, func, or_, and_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from models.db import get_session
from models.project_db import DBMemory, DBPhotoFetch, DBProject
from src.billing.entitlements import ensure_storage_quota, quota_body
from src.billing.over_plan import ensure_can_add
from src.exceptions.errors import QuotaExceeded
from src.utils.logging import get_logger

_log = get_logger(__name__)

QUEUED = "queued"
LEFT_OUT = "left_out"

# A queued row older than this is a task that died with the process: readers
# ignore it. The sweep deletes it after a day.
QUEUED_TTL_S = 60 * 60
QUEUED_SWEEP_S = 24 * 60 * 60
# A left-out row is reported for thirty days, then expires.
LEFT_OUT_TTL_S = 30 * 24 * 60 * 60

# Replacing a row races a concurrent post of the same URL on a backend that
# does not serialise writers: the loser's insert hits the unique constraint
# and is tried again.
_REPLACE_ATTEMPTS = 3


def url_hash(url: str) -> str:
    """SHA-256 hex of the URL as posted."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def record(project_id: int, memory_id: int, account_id: int, url: str,
           status: str, now: float | None = None) -> int:
    """Write the row for (*memory_id*, *url*) with *status*, replacing the one
    that URL had, in a committed transaction of its own. Returns the new id.

    ``left_out`` here is a refusal by the route itself: no size is known.
    """
    digest = url_hash(url)
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            with get_session() as sess:
                sess.execute(delete(DBPhotoFetch).where(
                    DBPhotoFetch.memory_id == memory_id,
                    DBPhotoFetch.url_hash == digest))
                row = DBPhotoFetch(
                    project_id=project_id, memory_id=memory_id, account_id=account_id,
                    url_hash=digest, status=status,
                    created_at=time.time() if now is None else now)
                sess.add(row)
                sess.commit()
                return row.id
        except IntegrityError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
    raise AssertionError("unreachable")


def finish(fetch_id: int, refusal: QuotaExceeded | None = None,
           now: float | None = None) -> None:
    """End the fetch given *fetch_id*: ``left_out`` with the size of the photo
    that could not be stored when *refusal* is a storage refusal, deleted
    otherwise. A row that no longer exists (replaced by a later post, or gone
    with its memory) is not an error: nothing is recorded. Never raises — it
    runs at the end of a background task.
    """
    try:
        with get_session() as sess:
            if refusal is not None and refusal.resource == "storage":
                sess.execute(update(DBPhotoFetch).where(DBPhotoFetch.id == fetch_id).values(
                    status=LEFT_OUT,
                    bytes=max(int(refusal.needed) - int(refusal.used), 0),
                    created_at=time.time() if now is None else now))
            else:
                sess.execute(delete(DBPhotoFetch).where(DBPhotoFetch.id == fetch_id))
            sess.commit()
    except Exception:  # noqa: BLE001 — a background task must not die loudly
        _log.exception("Photo fetch %s: its record could not be updated", fetch_id)


def _live(now: float):
    """Rows readers count: queued for under an hour, left out for under
    thirty days."""
    return or_(
        and_(DBPhotoFetch.status == QUEUED, DBPhotoFetch.created_at >= now - QUEUED_TTL_S),
        and_(DBPhotoFetch.status == LEFT_OUT, DBPhotoFetch.created_at >= now - LEFT_OUT_TTL_S),
    )


def summary(sess, project_id: int, now: float | None = None) -> dict:
    """Where the trip's background fetches stand (Decision 4).

    ``pending`` and ``left_out`` for the trip and per memory (memory ids as
    strings, only memories with a non-zero count). With ``left_out`` > 0,
    ``quota``: the 402 body (``quota_body``) of the first refusal of the over-
    plan check for the trip, then of the storage check for the largest size
    recorded on the left-out rows (one byte when none has one). Absent when
    both pass: the account has room for what was left out.
    """
    now = time.time() if now is None else now
    rows = sess.exec(
        select(DBPhotoFetch.memory_id, DBPhotoFetch.status,
               func.count(DBPhotoFetch.id), func.max(DBPhotoFetch.bytes))
        # A row whose memory is gone counts for nothing.
        .join(DBMemory, DBMemory.id == DBPhotoFetch.memory_id)
        .where(DBPhotoFetch.project_id == project_id, _live(now))
        .group_by(DBPhotoFetch.memory_id, DBPhotoFetch.status)
    ).all()
    out: dict = {"pending": 0, "left_out": 0, "memories": {}}
    largest = None
    for memory_id, status, count, size in rows:
        key = "pending" if status == QUEUED else "left_out"
        out[key] += count
        per = out["memories"].setdefault(str(memory_id), {"pending": 0, "left_out": 0})
        per[key] += count
        if status == LEFT_OUT and size is not None:
            largest = size if largest is None else max(largest, size)
    if out["left_out"]:
        owner_id = sess.get(DBProject, project_id).user_info_id
        try:
            ensure_can_add(sess, owner_id, project_id, now=now)
            ensure_storage_quota(sess, owner_id, largest or 1, now=now)
        except QuotaExceeded as exc:
            out["quota"] = quota_body(exc)
    return out


def sweep(now: float | None = None) -> int:
    """The API's daily sweep: deletes queued rows older than a day and left-out
    rows older than thirty days. Returns how many it deleted. Never raises."""
    now = time.time() if now is None else now
    deleted = 0
    try:
        with get_session() as sess:
            result = sess.execute(delete(DBPhotoFetch).where(or_(
                and_(DBPhotoFetch.status == QUEUED,
                     DBPhotoFetch.created_at < now - QUEUED_SWEEP_S),
                and_(DBPhotoFetch.status == LEFT_OUT,
                     DBPhotoFetch.created_at < now - LEFT_OUT_TTL_S),
            )))
            sess.commit()
            deleted = result.rowcount
    except Exception:  # noqa: BLE001 — a scheduled job must not die loudly
        _log.exception("Photo fetch sweep failed")
    if deleted:
        _log.info("Photo fetch sweep: deleted %d expired record(s)", deleted)
    return deleted
