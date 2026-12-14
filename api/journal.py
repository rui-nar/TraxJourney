"""REST journal endpoints — CRUD and photo management for project journal entries.

Journal entries are private and per-user (issue #106): every project editor —
owner or travel companion — keeps their own entries, visible and editable only
by their author. They are never exposed in shared views.

Routes:
    POST   /api/journal                            — create a journal entry
    PUT    /api/journal/{id}                       — update a journal entry
    DELETE /api/journal/{id}                       — delete a journal entry + its photos
    POST   /api/journal/{id}/photos                — upload a photo
    POST   /api/journal/{id}/photos/from-url       — queue a photo download from URL
    DELETE /api/journal/{id}/photos/{uuid}         — delete a specific photo
    PUT    /api/journal/{id}/photos/{uuid}/replace — replace a photo's bytes in place
    GET    /api/journal/{id}/photos/{uuid}         — serve full-res photo
    GET    /api/journal/{id}/photos/{uuid}/thumb   — serve thumbnail
"""
from __future__ import annotations

import json
import os
import uuid as uuid_lib
from typing import Annotated, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from models.db import get_session
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from api.deps import get_current_user
from api.memories import LockVersionOut, advance_lock_version, raise_if_encryption_mismatch
from api.project_access import (
    assert_project_access,
    journal_visible_row_positions,
    row_position_for_index,
    resolve_trip,
    translate_insert_after,
)
from api.photo_locks import photo_lock
from api.photo_order import load_state, place
from api.photo_order import remove as remove_from_order
from api.photo_write import PHOTO_CONFLICT_DETAIL, PhotoWriteConflict, mutate_photos
from api.photo_replace import PhotoGone, replace_photo_bytes
from api.project_shared import bust_project_payloads, project_cache_ref
from models.project_db import DBJournalEntry, DBProject, DBProjectItem, DBProjectMember
from models.user import UserInfo
from src.models.value_bounds import Lat, Lon
from src.project.project_repo import bump_lock_version
from src.billing.entitlements import ensure_storage_quota, ensure_trip_days_quota
from src.billing.over_plan import ensure_can_add
from src.billing.usage import unlink_and_record
from src.utils.photo_paths import photo_file, photo_files, photo_folder
from src.utils.photo_store import InvalidPhoto, PhotoTooLarge, photo_media_type, prepare_photo, save_photo_files
from src.utils.safe_fetch import fetch_bytes
from src.exceptions.errors import QuotaExceeded
from src.utils.logging import get_logger

router = APIRouter(prefix="/api/journal", tags=["journal"])

_log = get_logger(__name__)

_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")

# Per-file cap on a photo upload, checked before the (CPU-bound) decode/resize
# work — see api/memories.py's _MAX_PHOTO_UPLOAD_BYTES for why 25MB.
_MAX_PHOTO_UPLOAD_BYTES = 25 * 1024 * 1024
# A photo fetched from a URL is held to the same limit as an upload.
_MAX_PHOTO_FETCH_BYTES = _MAX_PHOTO_UPLOAD_BYTES


# ── Response schemas ──────────────────────────────────────────────────────────

class IDOut(BaseModel):
    id: int = Field(description="ID of the newly created resource")


class UUIDOut(BaseModel):
    uuid: str = Field(description="UUID of the uploaded photo")


class QueuedOut(BaseModel):
    queued: bool = Field(description="True when the background download was scheduled")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _raise_if_author_mismatch(sess, user_info_id: int, description: Optional[str]) -> None:
    """Journal entries are author-private, so their text belongs under the
    author's key (decision 3 of docs/plans/E2EE_REMNANTS_PLAN.md)."""
    author = sess.get(UserInfo, user_info_id)
    raise_if_encryption_mismatch(bool(author is not None and author.encryption_enabled), description)


def _get_owned_journal(
    sess, journal_id: int, user_info_id: int, min_role: str = "editor"
) -> DBJournalEntry:
    """Return the entry iff the caller is its author (issue #106).

    Order matters: 404 for an unknown entry, 403 when the caller's tier on
    the parent project doesn't satisfy *min_role* (default "editor" — a
    viewer could never be an author anyway, since authoring requires editor+;
    read routes pass "viewer" for consistency), and 403 again when the entry
    belongs to another author — only the author may read/update/delete an
    entry or manage its photos. A NULL author is a legacy row owned by the
    project owner.
    """
    row = sess.get(DBJournalEntry, journal_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Journal entry not found")
    project_row = assert_project_access(sess, user_info_id, row.project_id, min_role=min_role)
    author = row.user_info_id if row.user_info_id is not None else project_row.user_info_id
    if author != user_info_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    return row


def _owner_dir_id(sess, row: DBJournalEntry) -> str:
    """Canonical photo-dir key for a journal entry: the trip OWNER's user id.

    A journal is private to its author, but its photos are stored in, and
    counted against, the trip owner's tree, as memory photos are (#726): the
    trip and its storage are the owner's, whoever writes to it. Same rule as
    api/memories.py's _owner_dir_id. ``sess.get`` hits the identity map, so
    this is free after ``_get_owned_journal`` already loaded the project.
    """
    return str(sess.get(DBProject, row.project_id).user_info_id)


def _find_by_client_token(sess, project_id: int, client_token: str) -> Optional[DBJournalEntry]:
    """Existing entry already carrying this idempotency token, if any."""
    return sess.exec(
        select(DBJournalEntry).where(
            DBJournalEntry.project_id == project_id,
            DBJournalEntry.client_token == client_token,
        )
    ).first()


def _resolve_geo(sess, project_id: int, date: str, geo_mode: str):
    if geo_mode == "custom":
        return None, None
    from models.project_db import DBActivity
    items = sess.exec(
        select(DBProjectItem).where(
            DBProjectItem.project_id == project_id,
            DBProjectItem.item_type == "activity",
        )
    ).all()
    if not items:
        return None, None
    activity_ids = [i.activity_id for i in items if i.activity_id is not None]
    if not activity_ids:
        return None, None
    act_rows = sess.exec(select(DBActivity).where(DBActivity.id.in_(activity_ids))).all()
    day_acts = [r for r in act_rows if (r.start_date_local or "")[:10] == date]
    if not day_acts:
        return None, None
    day_acts.sort(key=lambda r: r.start_date_local or "")
    if geo_mode == "start_of_day":
        row = day_acts[0]
        latlng = json.loads(row.start_latlng_json) if row.start_latlng_json else None
        if latlng and len(latlng) >= 2:
            return float(latlng[0]), float(latlng[1])
    elif geo_mode == "end_of_day":
        row = day_acts[-1]
        latlng = json.loads(row.end_latlng_json) if row.end_latlng_json else None
        if latlng and len(latlng) >= 2:
            return float(latlng[0]), float(latlng[1])
    return None, None


def _save_photo_files(owner_dir: str, journal_id: int, uuid_str: str, raw: bytes) -> None:
    # Decode, write and count the photo (src/utils/photo_store.py) in
    # *owner_dir*, the trip owner's tree (_owner_dir_id): the bytes, and the
    # quota, are the trip owner's, whoever wrote the entry (#726).
    # The quota is checked on the bytes stored, a HEIC photo's larger JPEG
    # (U8-R2-1); QuotaExceeded propagates with nothing written.
    folder = photo_folder(_DATA_DIR, owner_dir, "journal", journal_id)
    try:
        stored = prepare_photo(raw)
        with get_session() as sess:
            ensure_storage_quota(sess, int(owner_dir), len(stored))
        save_photo_files(owner_dir, folder, uuid_str, stored)
    except PhotoTooLarge as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"This photo is too large: {exc}.",
        ) from exc
    except InvalidPhoto as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid image file",
        ) from exc


def _delete_photo_files(owner_dir: str, journal_id: int, photo_uuids: List[str]) -> None:
    """Remove the full-res + thumbnail files of *photo_uuids* from *owner_dir*'s
    tree — the trip owner's, where they were written — and uncount them."""
    unlink_and_record(owner_dir, photo_files(
        photo_folder(_DATA_DIR, owner_dir, "journal", journal_id), photo_uuids))


def _write_journal_photo(
    journal_id: int, uuid_str: str, order: Optional[int] = None, epoch: Optional[int] = None,
    *, owner_dir: Optional[str] = None,
) -> bool:
    """Place *uuid_str*, whose files are already written under *owner_dir*
    (the trip owner's tree, whoever authored the entry: #726), in a journal
    entry's photo list. Returns False when it could not be placed.

    Mirrors api/memories.py's _write_memory_photo (issue #237): *order* is a
    rank, inserted among the ranked photos and never over another one; with
    no *order* the photo is appended (``api/photo_order.py``). The list stays
    dense — no placeholders. Guarded by a per-entry lock. When the entry is
    gone (deleted while the files were written; ids are never reused), or
    *epoch* is given and differs from the stored one, the photo's files are
    deleted — and uncounted — instead. Nothing bumps a journal entry's epoch
    today; it is checked so the two modules keep one rule.

    The write is a compare-and-set (``api/photo_write.py``). When the list
    keeps changing under it, the files are deleted the same way and
    ``PhotoWriteConflict`` propagates.
    """
    def place_photo(photos, state, row):
        if epoch is not None and state["epoch"] != epoch:
            return None
        return place([p for p in photos if p], state, uuid_str, order)

    with photo_lock("journal", journal_id):
        try:
            placed = mutate_photos("journal", journal_id, place_photo)
        except PhotoWriteConflict:
            # Refused like any other placement, but the caller says why.
            if owner_dir is not None:
                _delete_photo_files(owner_dir, journal_id, [uuid_str])
            raise
        if placed is None:
            if owner_dir is not None:
                _delete_photo_files(owner_dir, journal_id, [uuid_str])
            return False
        bust_project_payloads(placed.cache_ref)
    return True


def _download_photo_from_url(
    journal_id: int, url: str, owner_dir: str, project_id: Optional[int] = None,
    order: Optional[int] = None, epoch: Optional[int] = None,
) -> None:
    # *owner_dir* is the trip owner's id, resolved by the request
    # (_owner_dir_id): the photo is stored in, and counted against, their tree.
    try:
        # The client picks this URL: fetch it only from a public address
        # (src/utils/safe_fetch), capped like a direct upload.
        content = fetch_bytes(url, max_bytes=_MAX_PHOTO_FETCH_BYTES, total_timeout=60)
    except Exception:
        _log.exception(
            "Photo download failed for journal entry: journal_id=%s project_id=%s owner_dir=%s url=%s",
            journal_id, project_id, owner_dir, url,
        )
        return
    uuid_str = str(uuid_lib.uuid4())
    # Background task — no request left to answer 402 on, so it declines to store.
    try:
        _save_photo_files(owner_dir, journal_id, uuid_str, content)
    except QuotaExceeded:
        _log.info("Skipped photo download for user %s: storage quota reached", owner_dir)
        return
    try:
        _write_journal_photo(journal_id, uuid_str, order, epoch, owner_dir=owner_dir)
    except PhotoWriteConflict:
        _log.error("Photo download for journal entry %s not placed: its photo list kept changing", journal_id)


# ── Schemas ───────────────────────────────────────────────────────────────────

class JournalBody(BaseModel):
    trip_id: str = Field(description="trip_id of the trip the journal entry belongs to")
    date: str = Field(description="Date of the entry (YYYY-MM-DD)")
    geo_mode: str = Field("start_of_day", description="How to resolve coordinates: 'start_of_day', 'end_of_day', or 'custom'")
    time: Optional[str] = Field(None, description="Optional time of day (HH:MM)")
    description: Optional[str] = Field(None, description="Journal entry text")
    lat: Optional[Lat] = Field(None, description="Latitude (required when geo_mode='custom')")
    lon: Optional[Lon] = Field(None, description="Longitude (required when geo_mode='custom')")
    insert_after_index: Optional[int] = Field(None, description="Position in the project item list to insert after")
    client_token: Optional[str] = Field(
        None, description="Idempotency token: retrying a save with the same token "
                           "returns the entry already created for it instead of a duplicate",
    )


class JournalUpdateBody(BaseModel):
    date: str = Field(description="Date of the entry (YYYY-MM-DD)")
    geo_mode: str = Field("start_of_day", description="How to resolve coordinates")
    time: Optional[str] = Field(None, description="Optional time of day (HH:MM)")
    description: Optional[str] = Field(None, description="Journal entry text")
    lat: Optional[Lat] = Field(None, description="Latitude (required when geo_mode='custom')")
    lon: Optional[Lon] = Field(None, description="Longitude (required when geo_mode='custom')")
    lock_version: Optional[int] = Field(
        None, description="The trip's lock_version last seen by the caller. When given, the "
                          "update is refused with 409 stale_write if the trip changed since. "
                          "Omit to update unconditionally.")


class PhotoFromUrlIn(BaseModel):
    url: str = Field(description="Public URL of the image to download")
    order: Optional[int] = Field(
        None, ge=0, le=9999,
        description="Intended position of this photo within the entry's photo list; "
                    "preserved even if concurrent downloads complete out of order. Omit to append.",
    )


# ── CRUD ─────────────────────────────────────────────────────────────────────

@router.post("/", status_code=status.HTTP_201_CREATED, response_model=IDOut,
             summary="Create a journal entry")
def create_journal(
    body: JournalBody,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Create a new private journal entry and insert it at the requested position."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        project_row = resolve_trip(sess, user_info_id, body.trip_id, min_role="editor")
        project_id = project_row.id
        owner_id = project_row.user_info_id

        if body.client_token is not None:
            # A retry of the same save action (client timeout, user tapping
            # Save again) resends the same token: return the entry already
            # created for it instead of a duplicate.
            existing = _find_by_client_token(sess, project_id, body.client_token)
            if existing is not None:
                return {"id": existing.id}

        _raise_if_author_mismatch(sess, user_info_id, body.description)

        # The trip's owner over their plan: nothing is added to it (#718).
        ensure_can_add(sess, owner_id, project_id)
        # Plan limit on trip length (issue #121) — an entry dated outside the
        # trip's current span stretches it.
        ensure_trip_days_quota(sess, project_id, owner_id, body.date)

        lat, lon = body.lat, body.lon
        if body.geo_mode != "custom":
            lat, lon = _resolve_geo(sess, project_id, body.date, body.geo_mode)

        # Make this insert visible to the optimistic lock, so a structural
        # rewrite loaded before it cannot erase the row (issue #173). First
        # write of the transaction, as in src/project/member_journal.py: it
        # takes the write lock, then the author is checked again (#726). A
        # removal that committed since resolve_trip would otherwise leave an
        # entry of a non-member that nobody can read or delete; one that
        # comes later finds this entry and deletes it.
        bump_lock_version(sess, project_id)
        still_owner = sess.execute(
            select(DBProject.user_info_id).where(DBProject.id == project_id)
        ).scalar_one_or_none() == user_info_id
        if not still_owner and sess.execute(
            select(DBProjectMember.id).where(
                DBProjectMember.project_id == project_id,
                DBProjectMember.user_info_id == user_info_id,
            )
        ).first() is None:
            sess.rollback()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

        row = DBJournalEntry(
            project_id=project_id,
            user_info_id=user_info_id,
            date=body.date,
            time=body.time,
            description=body.description,
            photos_json="[]",
            geo_mode=body.geo_mode,
            lat=lat,
            lon=lon,
            client_token=body.client_token,
        )
        sess.add(row)
        try:
            # This flush is where the partial unique index actually fires the
            # INSERT (needed early to get row.id for the project item below)
            # — not the later sess.commit(). Two concurrent requests carrying
            # the same client_token can both pass the _find_by_client_token
            # check above; the loser lands here. Recover the same "already
            # created" response the check would have given had it run a
            # moment later (mirrors api/memories.py's Polarsteps race fix).
            # Any other integrity error is a real bug and must still surface.
            sess.flush()
        except IntegrityError as exc:
            sess.rollback()
            if body.client_token is None or "client_token" not in str(exc.orig):
                raise
            winner = _find_by_client_token(sess, project_id, body.client_token)
            if winner is None:
                raise
            return {"id": winner.id}

        existing_items = sess.exec(
            select(DBProjectItem)
            .where(DBProjectItem.project_id == project_id)
            .order_by(DBProjectItem.position)
        ).all()
        # insert_after_index is an index into the caller's *visible* item list
        # (other users' journal items are hidden) — translate it (issue #106).
        visible = journal_visible_row_positions(sess, existing_items, user_info_id, owner_id)
        insert_at = translate_insert_after(visible, body.insert_after_index, len(existing_items))
        # It lands a *list index*, and positions are not dense — a segment
        # delete removes one row without renumbering — so translate it into a
        # position value before comparing it against one.
        insert_pos = row_position_for_index(existing_items, insert_at)

        for item in existing_items:
            if item.position >= insert_pos:
                item.position += 1
                sess.add(item)

        db_item = DBProjectItem(
            project_id=project_id,
            position=insert_pos,
            uid=uuid_lib.uuid4().hex,
            item_type="journal",
            journal_id=row.id,
        )
        sess.add(db_item)
        cache_ref = project_cache_ref(sess, project_id)
        sess.commit()
        journal_id = row.id
        bust_project_payloads(cache_ref)

    return {"id": journal_id}


@router.put("/{journal_id}", response_model=LockVersionOut, summary="Update a journal entry")
def update_journal(
    journal_id: int,
    body: JournalUpdateBody,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Update the text and metadata of an existing journal entry. Returns the
    trip's new lock_version."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = _get_owned_journal(sess, journal_id, user_info_id)
        _raise_if_author_mismatch(sess, user_info_id, body.description)
        project = sess.get(DBProject, row.project_id)
        ensure_trip_days_quota(
            sess, row.project_id, project.user_info_id if project else 0, body.date
        )

        lat, lon = body.lat, body.lon
        if body.geo_mode != "custom":
            lat, lon = _resolve_geo(sess, row.project_id, body.date, body.geo_mode)

        lock_version = advance_lock_version(sess, row.project_id, body.lock_version)
        row.date = body.date
        row.time = body.time
        row.description = body.description
        row.geo_mode = body.geo_mode
        row.lat = lat
        row.lon = lon
        sess.add(row)
        cache_ref = project_cache_ref(sess, row.project_id)
        sess.commit()
        bust_project_payloads(cache_ref)
    return {"lock_version": lock_version}


@router.delete("/{journal_id}", status_code=status.HTTP_204_NO_CONTENT,
               summary="Delete a journal entry")
def delete_journal(
    journal_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Delete a journal entry and all its photos from disk."""
    user_info_id = int(current_user["sub"])
    # Under the photo lock from before the list is read until after the
    # commit, so no placement lands in between (it lands before, and goes
    # with the entry, or finds it gone and removes its own files).
    with photo_lock("journal", journal_id), get_session() as sess:
        row = _get_owned_journal(sess, journal_id, user_info_id)

        photos: List[str] = json.loads(row.photos_json or "[]")
        owner_dir = _owner_dir_id(sess, row)
        photo_path = photo_folder(_DATA_DIR, owner_dir, "journal", journal_id)
        unlink_and_record(owner_dir, photo_files(photo_path, photos))
        if photo_path.exists():
            try:
                photo_path.rmdir()
            except OSError:
                pass

        item_row = sess.exec(
            select(DBProjectItem).where(DBProjectItem.journal_id == journal_id)
        ).first()
        if item_row:
            sess.delete(item_row)
        # Make this delete visible to the optimistic lock too: a structural
        # rewrite that loaded before it would otherwise pass the CAS and
        # re-insert the item row from its snapshot, leaving a row pointing at
        # content that no longer exists (issue #173; foreign keys are off).
        bump_lock_version(sess, row.project_id)

        cache_ref = project_cache_ref(sess, row.project_id)
        sess.delete(row)
        sess.commit()
        bust_project_payloads(cache_ref)


# ── Photos ────────────────────────────────────────────────────────────────────


def _upload_owner_dir(journal_id: int, user_info_id: int) -> str:
    """The upload's access and plan checks; the owner whose tree it goes to."""
    with get_session() as sess:
        row = _get_owned_journal(sess, journal_id, user_info_id)
        owner_dir = _owner_dir_id(sess, row)
        ensure_can_add(sess, int(owner_dir), row.project_id)
    return owner_dir


@router.post("/{journal_id}/photos", status_code=status.HTTP_201_CREATED,
             response_model=UUIDOut, summary="Upload a photo")
async def upload_photo(
    journal_id: int,
    file: Annotated[UploadFile, File()],
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Upload a JPEG photo to a journal entry; a 400×400 thumbnail is generated automatically."""
    user_info_id = int(current_user["sub"])
    # Every database step of this coroutine goes to the thread pool (#759):
    # on the event loop, one waiting for SQLite's write lock would stall every
    # other request to the API.
    owner_dir = await run_in_threadpool(_upload_owner_dir, journal_id, user_info_id)
    raw = await file.read()
    if len(raw) > _MAX_PHOTO_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Photo exceeds the {_MAX_PHOTO_UPLOAD_BYTES // (1024 * 1024)}MB upload limit",
        )
    # _save_photo_files checks the quota on the bytes it will store.
    photo_uuid = str(uuid_lib.uuid4())
    # JPEG decode + LANCZOS thumbnail resize is CPU-bound; run it off the event
    # loop so one upload doesn't stall every other in-flight request (mirrors
    # the read-path thumbnail server's own move to a thread — see the
    # semaphore comment in api/memories.py — but here via FastAPI's thread
    # pool instead of a sync route, since the rest of this handler stays async).
    await run_in_threadpool(_save_photo_files, owner_dir, journal_id, photo_uuid, raw)
    try:
        placed = await run_in_threadpool(
            _write_journal_photo, journal_id, photo_uuid, owner_dir=owner_dir)
    except PhotoWriteConflict:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=PHOTO_CONFLICT_DETAIL)
    if not placed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Journal entry not found")
    return {"uuid": photo_uuid}


@router.post("/{journal_id}/photos/from-url", status_code=202,
             response_model=QueuedOut, summary="Queue a photo download from URL")
def queue_photo_from_url(
    journal_id: int,
    body: PhotoFromUrlIn,
    background_tasks: BackgroundTasks,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Enqueue a background download of a photo from a public URL.

    A plain ``def``, run in the thread pool: it reads the database and awaits
    nothing (#729, as the memory route).
    """
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = _get_owned_journal(sess, journal_id, user_info_id)
        project_id = row.project_id
        owner_dir = _owner_dir_id(sess, row)
        ensure_can_add(sess, int(owner_dir), project_id)
        # Kept in step with memories (#237), where a re-import's clear bumps
        # the epoch; nothing bumps a journal entry's, so this always matches.
        epoch = load_state(row.photo_order_json)["epoch"]
    background_tasks.add_task(
        _download_photo_from_url, journal_id, body.url, owner_dir, project_id, body.order, epoch,
    )
    return {"queued": True}


@router.delete("/{journal_id}/photos/{photo_uuid}", status_code=status.HTTP_204_NO_CONTENT,
               summary="Delete a photo")
def delete_photo(
    journal_id: int,
    photo_uuid: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Remove a photo from a journal entry and delete its files from disk."""
    user_info_id = int(current_user["sub"])

    def drop(photos, state, row):
        if photo_uuid not in photos:
            return None
        return remove_from_order(photos, state, photo_uuid)

    with photo_lock("journal", journal_id):
        with get_session() as sess:
            owner_dir = _owner_dir_id(sess, _get_owned_journal(sess, journal_id, user_info_id))
        try:
            removed = mutate_photos("journal", journal_id, drop)
        except PhotoWriteConflict:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=PHOTO_CONFLICT_DETAIL)
        if removed is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo not found")
        bust_project_payloads(removed.cache_ref)
        # Only once the list no longer names the photo.
        _delete_photo_files(owner_dir, journal_id, [photo_uuid])



def _replace_owner_dir(journal_id: int, old_uuid: str, user_info_id: int) -> str:
    """A replace's access check and the photo it names; the owner's tree."""
    with get_session() as sess:
        row = _get_owned_journal(sess, journal_id, user_info_id)
        photos: List[str] = json.loads(row.photos_json or "[]")
        if old_uuid not in photos:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo not found")
        owner_dir = _owner_dir_id(sess, row)
    return owner_dir

@router.put("/{journal_id}/photos/{old_uuid}/replace", status_code=status.HTTP_200_OK,
            response_model=UUIDOut, summary="Replace a photo")
async def replace_photo(
    journal_id: int,
    old_uuid: str,
    file: Annotated[UploadFile, File()],
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Replace a photo's bytes with a higher-quality upload, keeping its position in photos_json."""
    user_info_id = int(current_user["sub"])
    # In the thread pool, as every database step of an upload (#759).
    owner_dir = await run_in_threadpool(_replace_owner_dir, journal_id, old_uuid, user_info_id)

    raw = await file.read()
    if len(raw) > _MAX_PHOTO_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Photo exceeds the {_MAX_PHOTO_UPLOAD_BYTES // (1024 * 1024)}MB upload limit",
        )
    # Storage, hashes, files and the list write: api/photo_replace.py. The
    # decode is CPU-bound, so it runs off the event loop. Journal photos live
    # in, and count against, the trip owner's tree (#726).
    try:
        new_uuid = await run_in_threadpool(
            replace_photo_bytes, "journal", journal_id, old_uuid, raw, owner_dir=owner_dir)
    except PhotoGone:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo not found")
    except PhotoWriteConflict:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=PHOTO_CONFLICT_DETAIL)
    except PhotoTooLarge as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"This photo is too large: {exc}.",
        ) from exc
    except InvalidPhoto as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid image file",
        ) from exc
    return {"uuid": new_uuid}


@router.get("/{journal_id}/photos/{photo_uuid}", summary="Serve full-resolution photo")
def serve_photo(
    journal_id: int,
    photo_uuid: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Return the full-resolution JPEG for a journal photo."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = _get_owned_journal(sess, journal_id, user_info_id, min_role="viewer")
        photos: List[str] = json.loads(row.photos_json or "[]")
        if photo_uuid not in photos:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo not found")
        owner_dir = _owner_dir_id(sess, row)

    full_path = photo_file(
        photo_folder(_DATA_DIR, owner_dir, "journal", journal_id), photo_uuid)
    if full_path is None or not full_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    return FileResponse(str(full_path), media_type=photo_media_type(full_path))


@router.get("/{journal_id}/photos/{photo_uuid}/thumb", summary="Serve photo thumbnail")
def serve_photo_thumb(
    journal_id: int,
    photo_uuid: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Return the 400×400 thumbnail JPEG; falls back to full-res if thumb is missing."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = _get_owned_journal(sess, journal_id, user_info_id, min_role="viewer")
        photos: List[str] = json.loads(row.photos_json or "[]")
        if photo_uuid not in photos:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo not found")
        owner_dir = _owner_dir_id(sess, row)

    photo_path = photo_folder(_DATA_DIR, owner_dir, "journal", journal_id)
    thumb_path = photo_file(photo_path, photo_uuid, "_thumb")
    if thumb_path is None or not thumb_path.exists():
        full_path = photo_file(photo_path, photo_uuid)
        if full_path is not None and full_path.exists():
            return FileResponse(str(full_path), media_type=photo_media_type(full_path))
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    return FileResponse(str(thumb_path), media_type="image/jpeg")
