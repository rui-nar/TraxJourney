"""Memory photos fetched from a URL in the background (#716, Decisions 3, 4).

``POST /api/memories/{id}/photos/from-url`` answers 202 and fetches later, so
the request cannot say what became of the photo. ``photo_fetch`` keeps, one
row per (memory, URL):

* ``queued`` — a first fetch, running. Stored, duplicate or failed for any
  other reason: the row is deleted. Refused for storage: ``left_out``.
* ``left_out`` — a plan kept the photo out: storage refused it in the
  background (``bytes`` is its size), or the route itself refused the fetch.
* ``retrying`` — a left-out photo posted again, running (review U2R1-1). It
  keeps the left-out row's ``bytes``. Stored or duplicate: deleted. Refused
  for storage: ``left_out`` with the new size. Any other outcome: ``left_out``
  again, so a failed retry never makes a missing photo look fetched.

:func:`summary` is the one read the app needs: whether fetches are still
running, and what was left out.

Posting a URL again replaces its row by a delete and an insert, so the row
gets a new id (``sqlite_autoincrement``): the task holding the old id then
finds it gone, and :func:`finish` records nothing for it.
"""
from __future__ import annotations

import hashlib
import time

from sqlalchemy import delete, or_, and_, update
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
RETRYING = "retrying"

# What a download came to, for :func:`finish`; a storage refusal is passed
# as the QuotaExceeded itself. STORED covers a duplicate too: the memory has
# the photo.
STORED = "stored"
FAILED = "failed"

# A queued row older than this is a task that died with the process: readers
# ignore it. The sweep deletes it after a day. A retrying row that old reads
# as left out: its retry died, the photo is still missing.
QUEUED_TTL_S = 60 * 60
QUEUED_SWEEP_S = 24 * 60 * 60
# A left-out row (and a retrying one) is reported for thirty days, then expires.
LEFT_OUT_TTL_S = 30 * 24 * 60 * 60

# Replacing a row races a concurrent post of the same URL on a backend that
# does not serialise writers: the loser's insert hits the unique constraint
# and is tried again.
_REPLACE_ATTEMPTS = 3


def url_hash(url: str) -> str:
    """SHA-256 hex of the URL without its query string and fragment, so a
    re-signed URL for the same photo keys the same row. The download uses the
    full URL."""
    bare = url.split("#", 1)[0].split("?", 1)[0]
    return hashlib.sha256(bare.encode("utf-8")).hexdigest()


def record(project_id: int, memory_id: int, account_id: int, url: str,
           status: str, now: float | None = None) -> int:
    """Write the row for (*memory_id*, *url*) with *status*, replacing the one
    that URL had, in a committed transaction of its own. Returns the new id.

    ``queued`` over a row that is ``left_out`` or ``retrying`` becomes
    ``retrying``, keeping that row's ``bytes``. ``left_out`` is a refusal by
    the route itself: it keeps the replaced row's ``bytes``, if any, since no
    new size is known.
    """
    digest = url_hash(url)
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            with get_session() as sess:
                # The delete is the transaction's first statement, so on
                # SQLite it takes the write lock before reading anything.
                old = sess.execute(
                    delete(DBPhotoFetch).where(
                        DBPhotoFetch.memory_id == memory_id,
                        DBPhotoFetch.url_hash == digest)
                    .returning(DBPhotoFetch.status, DBPhotoFetch.bytes)
                ).first()
                new_status, size = status, None
                if old is not None and old.status in (LEFT_OUT, RETRYING):
                    size = old.bytes
                    if status == QUEUED:
                        new_status = RETRYING
                row = DBPhotoFetch(
                    project_id=project_id, memory_id=memory_id, account_id=account_id,
                    url_hash=digest, status=new_status, bytes=size,
                    created_at=time.time() if now is None else now)
                sess.add(row)
                sess.commit()
                return row.id
        except IntegrityError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
    raise AssertionError("unreachable")


def finish(fetch_id: int, outcome: str | QuotaExceeded,
           now: float | None = None) -> None:
    """End the fetch given *fetch_id* with *outcome*: ``STORED``, ``FAILED``,
    or the storage refusal that kept the photo out.

    A storage refusal sets ``left_out`` with the size of the photo that could
    not be stored. ``STORED`` deletes the row. ``FAILED`` deletes a
    ``queued`` row and turns a ``retrying`` one back into ``left_out`` with
    its size. A row that no longer exists (replaced by a later post, or gone
    with its memory) is not an error: nothing is recorded. Never raises — it
    runs at the end of a background task.
    """
    now = time.time() if now is None else now
    try:
        with get_session() as sess:
            if isinstance(outcome, QuotaExceeded) and outcome.resource == "storage":
                sess.execute(update(DBPhotoFetch).where(DBPhotoFetch.id == fetch_id).values(
                    status=LEFT_OUT,
                    bytes=max(int(outcome.needed) - int(outcome.used), 0),
                    created_at=now))
            elif outcome == STORED:
                sess.execute(delete(DBPhotoFetch).where(DBPhotoFetch.id == fetch_id))
            else:
                sess.execute(delete(DBPhotoFetch).where(
                    DBPhotoFetch.id == fetch_id, DBPhotoFetch.status != RETRYING))
                sess.execute(update(DBPhotoFetch).where(
                    DBPhotoFetch.id == fetch_id, DBPhotoFetch.status == RETRYING,
                ).values(status=LEFT_OUT, created_at=now))
            sess.commit()
    except Exception:  # noqa: BLE001 — a background task must not die loudly
        _log.exception("Photo fetch %s: its record could not be updated", fetch_id)


def _reads_as(status: str, age: float) -> str | None:
    """``"pending"``, ``"left_out"`` or None (ignored) for a row of *status*
    written *age* seconds ago."""
    if status in (QUEUED, RETRYING) and age < QUEUED_TTL_S:
        return "pending"
    if status in (LEFT_OUT, RETRYING) and age < LEFT_OUT_TTL_S:
        return "left_out"
    return None


def summary(sess, project_id: int, now: float | None = None) -> dict:
    """Where the trip's background fetches stand (Decision 4).

    ``pending`` and ``left_out`` for the trip and per memory (memory ids as
    strings, only memories with a non-zero count). A ``queued`` row counts as
    pending for an hour, then for nothing; a ``retrying`` one as pending for
    an hour, then as left out; a ``left_out`` one as left out. Both expire
    after thirty days. With ``left_out`` > 0, ``quota``: the 402 body
    (``quota_body``) of the first refusal of the over-plan check for the
    trip, then of the storage check for the largest size recorded on the rows
    read as left out (one byte when none has one). Absent when both pass: the
    account has room for what was left out.
    """
    now = time.time() if now is None else now
    rows = sess.exec(
        select(DBPhotoFetch.memory_id, DBPhotoFetch.status,
               DBPhotoFetch.bytes, DBPhotoFetch.created_at)
        # A row whose memory is gone counts for nothing.
        .join(DBMemory, DBMemory.id == DBPhotoFetch.memory_id)
        .where(DBPhotoFetch.project_id == project_id,
               DBPhotoFetch.created_at >= now - LEFT_OUT_TTL_S)
    ).all()
    out: dict = {"pending": 0, "left_out": 0, "memories": {}}
    largest = None
    for memory_id, status, size, created_at in rows:
        key = _reads_as(status, now - created_at)
        if key is None:
            continue
        out[key] += 1
        per = out["memories"].setdefault(str(memory_id), {"pending": 0, "left_out": 0})
        per[key] += 1
        if key == "left_out" and size is not None:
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
    """The API's daily sweep: deletes queued rows older than a day, and
    left-out and retrying rows older than thirty days. Returns how many it
    deleted. Never raises."""
    now = time.time() if now is None else now
    deleted = 0
    try:
        with get_session() as sess:
            result = sess.execute(delete(DBPhotoFetch).where(or_(
                and_(DBPhotoFetch.status == QUEUED,
                     DBPhotoFetch.created_at < now - QUEUED_SWEEP_S),
                and_(DBPhotoFetch.status.in_((LEFT_OUT, RETRYING)),
                     DBPhotoFetch.created_at < now - LEFT_OUT_TTL_S),
            )))
            sess.commit()
            deleted = result.rowcount
    except Exception:  # noqa: BLE001 — a scheduled job must not die loudly
        _log.exception("Photo fetch sweep failed")
    if deleted:
        _log.info("Photo fetch sweep: deleted %d expired record(s)", deleted)
    return deleted
