"""REST memories endpoints — CRUD and photo management for project memories.

Routes:
    POST   /api/memories                            — create a memory
    PUT    /api/memories/{id}                       — update a memory
    DELETE /api/memories/{id}                       — delete a memory + its photos
    POST   /api/memories/{id}/photos                — upload a photo
    POST   /api/memories/{id}/photos/resync         — prepare a Polarsteps photo re-sync
    DELETE /api/memories/{id}/photos/{uuid}         — delete a specific photo
    PUT    /api/memories/{id}/photos/{uuid}/replace — replace a photo's bytes in place
    GET    /api/memories/{id}/photos/{uuid}         — serve full-res photo
    GET    /api/memories/{id}/photos/{uuid}/thumb   — serve thumbnail
    GET    /api/memories/{id}/comments              — list comments (threaded)
    POST   /api/memories/{id}/comments              — add a comment
    DELETE /api/memories/{id}/comments/{cid}        — delete a comment
    GET    /api/memories/{id}/likes                 — get like count and likers
    POST   /api/memories/{id}/like                  — like a memory
    DELETE /api/memories/{id}/like                  — unlike a memory
    GET    /api/memories/{id}/translations/{lang}   — get translated memory text
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import threading
import uuid as uuid_lib
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Dict, List, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from models.db import get_session
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete as sa_delete, inspect
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from api.deps import get_current_user
from api.members import public_name
from api.project_access import (
    assert_project_access,
    journal_visible_row_positions,
    row_position_for_index,
    resolve_trip,
    translate_insert_after,
)
from api.photo_locks import photo_lock
from api.photo_order import clear, fill_hashes, has_hash, load_state, place, uuid_with_hash
from api.photo_order import remove as remove_from_order
from api.photo_order import rerank as rerank_in_order
from api.photo_write import PHOTO_CONFLICT_DETAIL, PhotoWriteConflict, mutate_photos
from api.photo_replace import PhotoGone, replace_photo_bytes
from api.project_shared import bust_project_payloads, project_cache_ref
from api.translations import translate_text
from models.project_db import (
    DBMemory, DBMemoryComment, DBMemoryLike, DBMemoryTranslation, DBPhotoFetch, DBProject, DBProjectItem,
)
from models.user import UserInfo
from src.models.value_bounds import Lat, Lon
from src.billing.entitlements import ensure_storage_quota, ensure_trip_days_quota
from src.billing.over_plan import ensure_can_add
from src.billing.usage import unlink_and_record
from src.utils import photo_fetches
from src.utils.photo_paths import photo_file, photo_files, photo_folder
from src.utils.photo_store import InvalidPhoto, PhotoTooLarge, photo_media_type, prepare_photo, save_photo_files
from src.utils.safe_fetch import fetch_bytes
from src.exceptions.errors import QuotaExceeded
from src.models.memory import Memory
from src.project.memory_match import step_key
from src.project.project_repo import bump_lock_version
from src.project.repo_core import StaleWriteError, check_and_bump_lock_version
from src.utils.encryption_check import is_encrypted_envelope as _is_encrypted_envelope
from src.utils.photo_privacy import UndecodablePhoto, ensure_share_copy, remove_share_copy

router = APIRouter(prefix="/api/memories", tags=["memories"])

_log = logging.getLogger(__name__)

_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")

# Per-file cap on a photo upload, checked before the (CPU-bound) decode/resize
# work. The flutter_client photo picker (flutter_client/lib/src/photos) applies
# no size limit of its own, so this is the only backstop against an
# arbitrarily large upload; 25MB is generous for a phone camera JPEG (typically
# a few MB) while still bounding the memory/CPU one request can consume.
_MAX_PHOTO_UPLOAD_BYTES = 25 * 1024 * 1024
# A photo fetched from a URL is held to the same limit as an upload.
_MAX_PHOTO_FETCH_BYTES = _MAX_PHOTO_UPLOAD_BYTES

# A burst of concurrent thumbnail requests — e.g. opening the trip map for a
# photo-heavy project, which fires one request per marker with no throttling
# on the client — repeatedly OOM-killed the production API container. Sync
# routes run in FastAPI's thread pool (default capacity 40), so an unbounded
# burst piles up threads faster than the container's memory limit can
# absorb. Capping in-flight requests here trades a fast, cheap 503 for that
# crash; the client-side fix (map_panel.dart's _MarkerThumbImage) is the
# real throttle — this is a safety net for any other caller.
_THUMB_MAX_CONCURRENT = 24
_thumb_semaphore = threading.BoundedSemaphore(_THUMB_MAX_CONCURRENT)


# ── Response schemas ──────────────────────────────────────────────────────────

class IDOut(BaseModel):
    id: int = Field(description="ID of the newly created resource")


class UUIDOut(BaseModel):
    uuid: str = Field(description="UUID of the uploaded photo")


class QueuedOut(BaseModel):
    queued: bool = Field(description="True when the background download was scheduled")


class OkOut(BaseModel):
    ok: bool = Field(description="True when the request was carried out")


class LikerOut(BaseModel):
    name: str = Field(description="Display name of the user who liked this memory")
    user_info_id: int = Field(description="Internal user ID")


class LikesOut(BaseModel):
    count: int = Field(description="Total number of likes")
    liked_by_me: bool = Field(description="True if the authenticated user has liked this memory")
    likers: List[LikerOut] = Field(description="Users who liked this memory")


class CommentOut(BaseModel):
    id: int = Field(description="Comment ID")
    user_info_id: int = Field(description="Author's internal user ID")
    commenter_name: str = Field(description="Display name of the commenter")
    text: str = Field(description="Comment body")
    created_at: str = Field(description="ISO-8601 UTC timestamp")
    replies: List["CommentOut"] = Field(default_factory=list, description="Nested replies")


class LockVersionOut(BaseModel):
    lock_version: int = Field(description="The trip's lock_version after this write")


class TranslationOut(BaseModel):
    lang_code: str = Field(description="BCP-47 language code, e.g. 'fr' or 'de'")
    name: Optional[str] = Field(None, description="Translated memory name")
    description: Optional[str] = Field(None, description="Translated memory description")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _owner_id_of(sess, project_id: int) -> int:
    """The trip owner's user id — whose plan the trip's limits come from."""
    project = sess.get(DBProject, project_id)
    return project.user_info_id if project else 0


def encryption_guard_code(key_holder_encrypted: bool, *values: Optional[str]) -> Optional[str]:
    """The 409 code a text write must be refused with, or None (#505, #506).

    *key_holder_encrypted* is the encryption flag of the user whose key the
    text belongs under: the trip owner for memories, the author for journal
    entries. An encrypted key holder only accepts envelopes (plaintext means a
    locked device or an old build); a plaintext one never accepts envelopes
    (nobody else could decrypt them). Empty and None values are exempt.
    """
    for value in values:
        if not value:
            continue
        if key_holder_encrypted and not _is_encrypted_envelope(value):
            return "encryption_locked"
        if not key_holder_encrypted and _is_encrypted_envelope(value):
            return "encryption_not_shared"
    return None


def raise_if_encryption_mismatch(key_holder_encrypted: bool, *values: Optional[str]) -> None:
    """409 ``{"code": ...}`` when ``encryption_guard_code`` refuses *values*."""
    code = encryption_guard_code(key_holder_encrypted, *values)
    if code is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": code})


def _user_encrypted(sess, user_info_id: int) -> bool:
    user = sess.get(UserInfo, user_info_id)
    return bool(user is not None and user.encryption_enabled)


def advance_lock_version(sess, project_id: int, expected: Optional[int]) -> int:
    """Advance the trip's lock_version for a row update and return the new one.

    With *expected* this is the compare-and-swap of decision 13: 409
    ``{"code": "stale_write"}`` when another write landed first (the session
    is rolled back, so the row is unchanged). Without it the version still
    advances, so other devices see the update as a change (issue #173).
    Call it before touching the row: the UPDATE autoflushes pending changes.
    """
    if expected is None:
        bump_lock_version(sess, project_id)
    else:
        try:
            check_and_bump_lock_version(sess, project_id, expected)
        except StaleWriteError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail={"code": "stale_write"}
            ) from None
    sess.flush()
    return sess.exec(
        select(DBProject.lock_version).where(DBProject.id == project_id)
    ).one()


def _owner_dir_id(sess, mem_row: DBMemory) -> str:
    """Canonical photo-dir key for a memory: the project OWNER's user id.

    With travel companions (issue #106) the caller may not be the owner, but
    all editors and viewers must resolve the same directory — keying on the
    caller would scatter one memory's photos across several users' dirs.
    ``sess.get`` hits the identity map, so this is free after
    ``assert_project_access``/``resolve_trip`` already loaded the project.
    """
    return str(sess.get(DBProject, mem_row.project_id).user_info_id)


def _resolve_geo(
    sess, project_id: int, date: str, geo_mode: str
) -> tuple[Optional[float], Optional[float]]:
    """Resolve (lat, lon) from activities on *date* according to *geo_mode*."""
    if geo_mode == "custom":
        return None, None

    items = sess.exec(
        select(DBProjectItem).where(
            DBProjectItem.project_id == project_id,
            DBProjectItem.item_type == "activity",
        )
    ).all()
    if not items:
        return None, None

    from models.project_db import DBActivity
    activity_ids = [i.activity_id for i in items if i.activity_id is not None]
    if not activity_ids:
        return None, None

    act_rows = sess.exec(
        select(DBActivity).where(DBActivity.id.in_(activity_ids))
    ).all()

    def _date_of(row) -> str:
        return (row.start_date_local or "")[:10]

    day_acts = [r for r in act_rows if _date_of(r) == date]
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


def _row_to_memory(row: DBMemory) -> Memory:
    return Memory(
        id=row.id,
        public_id=row.public_id,
        project_id=row.project_id,
        name=row.name,
        date=row.date,
        time=row.time,
        description=row.description,
        # Falsy entries are unfilled placeholders for a from-url download that
        # hasn't landed yet (or never will) — see _write_memory_photo.
        photos=[p for p in json.loads(row.photos_json or "[]") if p],
        geo_mode=row.geo_mode,
        lat=row.lat,
        lon=row.lon,
    )


def _get_owned_memory(sess, memory_id: int, user_info_id: int, min_role: str = "editor") -> DBMemory:
    """Return the DBMemory row, verifying the caller's tier on the parent
    project satisfies *min_role* (default "editor" — most callers mutate;
    read routes pass "viewer")."""
    mem_row = sess.get(DBMemory, memory_id)
    if mem_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory not found")
    assert_project_access(sess, user_info_id, mem_row.project_id, min_role=min_role)
    return mem_row


# ── CRUD ─────────────────────────────────────────────────────────────────────

def _resolve_body_geo(sess, project_id: int, body: "MemoryBody") -> tuple[Optional[float], Optional[float]]:
    """(lat, lon) for a memory body: explicit coords for 'custom', else derived
    from the day's activities — the same resolution the insert path uses."""
    if body.geo_mode == "custom":
        return body.lat, body.lon
    return _resolve_geo(sess, project_id, body.date, body.geo_mode)


def _find_by_step_id(sess, project_id: int, step_id: int) -> Optional[DBMemory]:
    """Existing memory already carrying this Polarsteps step id, if any."""
    return sess.exec(
        select(DBMemory).where(
            DBMemory.project_id == project_id,
            DBMemory.polarsteps_step_id == step_id,
        )
    ).first()


def _find_namedate_match(sess, project_id: int, body: "MemoryBody") -> Optional[DBMemory]:
    """A pre-step-id memory (``polarsteps_step_id`` NULL) whose normalized
    name+date equals this step's — the duplicate the old write path couldn't see.
    Filtered in Python so it shares ``step_key`` normalization with the read path
    (trailing-space / empty-vs-NULL name); per-project memory counts are small."""
    target = step_key(body.name, body.date)
    candidates = sess.exec(
        select(DBMemory).where(
            DBMemory.project_id == project_id,
            DBMemory.polarsteps_step_id.is_(None),
        )
    ).all()
    for row in candidates:
        if step_key(row.name, row.date) == target:
            return row
    return None


def _adopt_and_refresh(sess, user_id: str, mem_row: DBMemory, body: "MemoryBody") -> int:
    """Adopt an existing memory for a Polarsteps re-import: backfill the step id
    and overwrite scalar fields from the step (Polarsteps is source of truth).
    Returns the memory id; never creates a second row or project item.

    Its photos all stay, upgraded and hand-added ones included (F5 of
    docs/plans/IMMICH_ALBUM_UPGRADE_PLAN.md, #33). Each listed photo with no
    hash yet gets the sha256 of its full-size file, so the client's
    re-download of a photo the memory already has is skipped by the hash
    check, and one it lacks is placed. Nothing is cleared, so the epoch stays.

    The files are hashed before the photo lock is taken. The refreshed fields
    and the hashes are written in one compare-and-set transaction; when the
    photo list keeps changing under it, nothing is written and this answers
    409. Nothing inside the lock takes ``photo_lock`` again (it is not
    re-entrant).
    """
    memory_id = mem_row.id
    lat, lon = _resolve_body_geo(sess, mem_row.project_id, body)
    hashes = _hash_unhashed_photos(user_id, mem_row)
    with photo_lock("memory", memory_id):
        mem_row.name = body.name
        mem_row.date = body.date
        mem_row.time = body.time
        mem_row.description = body.description
        mem_row.geo_mode = body.geo_mode
        mem_row.lat = lat
        mem_row.lon = lon
        mem_row.polarsteps_step_id = body.polarsteps_step_id
        try:
            _write_refresh(sess, mem_row, hashes)
        except PhotoWriteConflict:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=PHOTO_CONFLICT_DETAIL)
    return memory_id


class MemoryBody(BaseModel):
    trip_id: str = Field(description="trip_id of the trip the memory belongs to")
    date: str = Field(description="Date of the memory (YYYY-MM-DD)")
    geo_mode: str = Field("start_of_day", description="How to resolve coordinates: 'start_of_day', 'end_of_day', or 'custom'")
    name: Optional[str] = Field(None, description="Optional memory title")
    time: Optional[str] = Field(None, description="Optional time of day (HH:MM)")
    description: Optional[str] = Field(None, description="Free-text notes")
    lat: Optional[Lat] = Field(None, description="Latitude (required when geo_mode='custom')")
    lon: Optional[Lon] = Field(None, description="Longitude (required when geo_mode='custom')")
    insert_after_index: Optional[int] = Field(None, description="Position in the project item list to insert after")
    polarsteps_step_id: Optional[int] = Field(None, description="Polarsteps step ID for deduplication during import")


@router.post("/", status_code=status.HTTP_201_CREATED, response_model=IDOut,
             summary="Create a memory")
def create_memory(
    body: MemoryBody,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Create a new memory in a project and insert it at the requested position."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        project_row = resolve_trip(sess, user_info_id, body.trip_id, min_role="editor")
        project_id = project_row.id
        owner_id = project_row.user_info_id

        if body.polarsteps_step_id is not None:
            # Exact step-id re-import is idempotent: return the existing row
            # untouched so retries never wipe already-uploaded photos.
            by_id = _find_by_step_id(sess, project_id, body.polarsteps_step_id)
            if by_id is not None:
                return {"id": by_id.id}

        # A trip's memories are encrypted under its owner's key (decision 3 of
        # docs/plans/E2EE_REMNANTS_PLAN.md), whoever writes them.
        raise_if_encryption_mismatch(_user_encrypted(sess, owner_id), body.name, body.description)

        if body.polarsteps_step_id is not None:
            # Pre-step-id duplicate (NULL step id, same name+date): adopt it —
            # backfill the step id and refresh from the step — instead of
            # creating a second copy. This is the split-brain fix.
            adopt = _find_namedate_match(sess, project_id, body)
            if adopt is not None:
                return {"id": _adopt_and_refresh(sess, str(owner_id), adopt, body)}

        # An account over its plan adds nothing (#718). Adopting an existing
        # memory, above, adds nothing new, so it is not refused.
        ensure_can_add(sess, owner_id, project_id)
        # Plan limit on trip length (issue #121) — a memory dated outside the
        # trip's current span stretches it.
        ensure_trip_days_quota(sess, project_id, owner_id, body.date)

        lat, lon = _resolve_body_geo(sess, project_id, body)

        mem_row = DBMemory(
            project_id=project_id,
            name=body.name,
            date=body.date,
            time=body.time,
            description=body.description,
            photos_json="[]",
            geo_mode=body.geo_mode,
            lat=lat,
            lon=lon,
            polarsteps_step_id=body.polarsteps_step_id,
        )
        sess.add(mem_row)
        try:
            # This flush is where the partial unique index actually fires the
            # INSERT (needed early to get mem_row.id for the project item
            # below) — not the later sess.commit(). Two concurrent requests
            # for the same Polarsteps step can both pass the _find_by_step_id
            # check above; the loser lands here. Recover the same
            # "already imported" response the check would have given had it
            # run a moment later. Any other integrity error is a real bug and
            # must still surface.
            sess.flush()
        except IntegrityError as exc:
            sess.rollback()
            if body.polarsteps_step_id is None or "polarsteps_step_id" not in str(exc.orig):
                raise
            winner = _find_by_step_id(sess, project_id, body.polarsteps_step_id)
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
            item_type="memory",
            memory_id=mem_row.id,
        )
        sess.add(db_item)
        # Make this insert visible to the optimistic lock, so a structural
        # rewrite loaded before it cannot erase the row (issue #173).
        bump_lock_version(sess, project_id)
        cache_ref = project_cache_ref(sess, project_id)
        sess.commit()
        memory_id = mem_row.id
        bust_project_payloads(cache_ref)

    return {"id": memory_id}


class MemoryUpdateBody(BaseModel):
    date: str = Field(description="Date of the memory (YYYY-MM-DD)")
    geo_mode: str = Field("start_of_day", description="How to resolve coordinates")
    name: Optional[str] = Field(None, description="Optional memory title")
    time: Optional[str] = Field(None, description="Optional time of day (HH:MM)")
    description: Optional[str] = Field(None, description="Free-text notes")
    lat: Optional[Lat] = Field(None, description="Latitude (required when geo_mode='custom')")
    lon: Optional[Lon] = Field(None, description="Longitude (required when geo_mode='custom')")
    lock_version: Optional[int] = Field(
        None, description="The trip's lock_version last seen by the caller. When given, the "
                          "update is refused with 409 stale_write if the trip changed since. "
                          "Omit to update unconditionally.")


@router.put("/{memory_id}", response_model=LockVersionOut, summary="Update a memory")
def update_memory(
    memory_id: int,
    body: MemoryUpdateBody,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Update the metadata of an existing memory. Returns the trip's new lock_version."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id)
        owner_id = _owner_id_of(sess, mem_row.project_id)
        raise_if_encryption_mismatch(_user_encrypted(sess, owner_id), body.name, body.description)
        ensure_trip_days_quota(sess, mem_row.project_id, owner_id, body.date)

        lat, lon = body.lat, body.lon
        if body.geo_mode != "custom":
            lat, lon = _resolve_geo(sess, mem_row.project_id, body.date, body.geo_mode)

        lock_version = advance_lock_version(sess, mem_row.project_id, body.lock_version)
        mem_row.name = body.name
        mem_row.date = body.date
        mem_row.time = body.time
        mem_row.description = body.description
        mem_row.geo_mode = body.geo_mode
        mem_row.lat = lat
        mem_row.lon = lon
        sess.add(mem_row)

        # Once a memory's content becomes ciphertext, any previously-cached
        # translation of the old plaintext is a plaintext-adjacent artifact that
        # would otherwise survive encryption unprotected — purge it (issue #27).
        if _is_encrypted_envelope(body.name) or _is_encrypted_envelope(body.description):
            for row in sess.exec(
                select(DBMemoryTranslation).where(DBMemoryTranslation.memory_id == memory_id)
            ).all():
                sess.delete(row)

        cache_ref = project_cache_ref(sess, mem_row.project_id)
        sess.commit()
        bust_project_payloads(cache_ref)
    return {"lock_version": lock_version}


@router.delete("/{memory_id}", status_code=status.HTTP_204_NO_CONTENT,
               summary="Delete a memory")
def delete_memory(
    memory_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Delete a memory and all its photos from disk."""
    user_info_id = int(current_user["sub"])
    # Under the photo lock from before the list is read until after the
    # commit, so no placement lands in between (it lands before, and goes
    # with the memory, or finds it gone and removes its own files).
    with photo_lock("memory", memory_id), get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id)

        photos: List[str] = json.loads(mem_row.photos_json or "[]")
        owner_dir = _owner_dir_id(sess, mem_row)
        photo_path = photo_folder(_DATA_DIR, owner_dir, "memories", memory_id)
        # Also the photos on disk the list does not name: those of a
        # placement waiting on the lock, written and counted. The rmtree below
        # would take them uncounted, and their own cleanup then finds nothing.
        on_disk = {p.stem.removesuffix("_thumb") for p in photo_path.glob("*.jpg")}
        _delete_photo_files(owner_dir, memory_id, photos + [n for n in on_disk if n not in photos])
        # The memory is gone, so its directory goes whatever is left in it: a
        # share copy a concurrent first serve landed after the unlink above,
        # or the temp file of one (issue #430).
        shutil.rmtree(photo_path, ignore_errors=True)

        item_rows = sess.exec(
            select(DBProjectItem).where(
                DBProjectItem.memory_id == memory_id
            )
        ).all()
        for item_row in item_rows:
            sess.delete(item_row)

        # Make this delete visible to the optimistic lock too: a structural
        # rewrite that loaded before it would otherwise pass the CAS and
        # re-insert the item row from its snapshot, leaving a row pointing at
        # content that no longer exists (issue #173; foreign keys are off).
        bump_lock_version(sess, mem_row.project_id)
        cache_ref = project_cache_ref(sess, mem_row.project_id)
        # Its background fetches' records (#716); a task still running finds
        # its row gone and records nothing. Not before the bump, where the
        # transaction starts writing: no write lock is taken any earlier.
        sess.execute(sa_delete(DBPhotoFetch).where(DBPhotoFetch.memory_id == memory_id))
        sess.delete(mem_row)
        sess.commit()
        bust_project_payloads(cache_ref)


# ── Photos ────────────────────────────────────────────────────────────────────

def _save_photo_files(user_id: str, memory_id: int, uuid_str: str, raw: bytes) -> None:
    # Decode, write and count the photo (src/utils/photo_store.py). Memory
    # photos live under the project OWNER's tree (the caller passes that id),
    # so it is the owner's quota that applies: a companion uploading to a
    # shared trip spends the owner's space. The quota is checked on the bytes
    # stored, a HEIC photo's larger JPEG (U8-R2-1); QuotaExceeded propagates
    # with nothing written.
    folder = photo_folder(_DATA_DIR, user_id, "memories", memory_id)
    try:
        stored = prepare_photo(raw)
        with get_session() as sess:
            ensure_storage_quota(sess, int(user_id), len(stored))
        save_photo_files(user_id, folder, uuid_str, stored)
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


def _delete_photo_files(user_id: str, memory_id: int, photo_uuids: List[str]) -> None:
    """Remove the on-disk full-res + thumbnail files for the given photo UUIDs.

    The share-link copy (issue #430) goes with them, but outside the
    accounting: it was never counted, so subtracting it here would hand the
    owner headroom they do not have. Deleting never creates the directory.
    """
    folder = photo_folder(_DATA_DIR, user_id, "memories", memory_id)
    unlink_and_record(user_id, photo_files(folder, photo_uuids))
    for photo_uuid in photo_uuids:
        full = photo_file(folder, photo_uuid)
        if full is not None:
            remove_share_copy(full)


def _hash_unhashed_photos(user_id: str, mem_row: DBMemory) -> Dict[str, str]:
    """``{uuid: sha256}`` of the full-size file of each photo listed on
    *mem_row* that has no hash yet. A photo whose file is missing is left
    out. Reads files under *user_id*'s tree; takes no lock.
    """
    known = load_state(mem_row.photo_order_json)["hashes"]
    folder = photo_folder(_DATA_DIR, user_id, "memories", mem_row.id)
    hashes: Dict[str, str] = {}
    for photo_uuid in json.loads(mem_row.photos_json or "[]"):
        if not photo_uuid or photo_uuid in known:
            continue
        full = photo_file(folder, photo_uuid)
        if full is None or not full.is_file():
            continue
        try:
            hashes[photo_uuid] = hashlib.sha256(full.read_bytes()).hexdigest()
        except FileNotFoundError:
            # Deleted meanwhile: left unhashed, like a missing file.
            continue
    return hashes


def _write_refresh(sess, mem_row: DBMemory, hashes: Dict[str, str]) -> None:
    """Write the fields the caller changed on *mem_row*, not yet flushed in
    *sess*, and record *hashes* for the listed photos that still have none,
    in one compare-and-set transaction (D13). The photo list, ranks, sources
    and epoch are left as they are. *mem_row* is then expired in *sess*.

    The caller holds ``photo_lock``; this does not take it. Raises
    ``PhotoWriteConflict``, having written nothing, when the list kept
    changing under it.
    """
    changed = {attr.key: attr.value for attr in inspect(mem_row).attrs if attr.history.has_changes()}

    def refresh(photos, state, row):
        for key, value in changed.items():
            setattr(row, key, value)
        # Always a result: the refreshed fields are written with it.
        return photos, fill_hashes(photos, state, hashes)

    written = mutate_photos("memory", mem_row.id, refresh)
    sess.expire(mem_row)
    if written is not None:
        bust_project_payloads(written.cache_ref)


def _write_memory_photo(
    memory_id: int, uuid_str: str, order: Optional[int] = None, epoch: Optional[int] = None,
    *, owner_dir: Optional[str] = None, content_hash: Optional[str] = None,
) -> bool:
    """Place *uuid_str*, whose files are already written under *owner_dir*, in
    a memory's photo list. Returns False when it could not be placed.

    Every caller that wrote files passes *owner_dir*, so a photo that cannot
    be placed takes its files with it; without it there is nothing to clean.

    *order* is the photo's rank (e.g. its index in a Polarsteps step): the
    photo is inserted among the ranked ones by rank, never over another
    photo; with no *order* it is appended (``api/photo_order.py``). The list
    stays dense — no placeholders.

    Guarded by a per-memory lock (issue #237): Polarsteps import fires many
    of these concurrently as background downloads complete. When the memory
    is gone (deleted while the files were written; ids are never reused), or
    *epoch* is given and a re-import has bumped the stored one since the
    download was queued, the photo's files are deleted — and uncounted —
    instead.

    *content_hash* is the sha256 of a downloaded photo's bytes (issue #566),
    recorded with the photo. When a photo in the memory already carries it
    (a concurrent download of the same photo placed first), this one is a
    duplicate and its files are deleted the same way. Manual uploads pass
    none and are never refused.

    The write is a compare-and-set (``api/photo_write.py``). When the list
    keeps changing under it, the files are deleted the same way and
    ``PhotoWriteConflict`` propagates.
    """
    def place_photo(photos, state, row):
        photos = [p for p in photos if p]
        if ((epoch is not None and state["epoch"] != epoch)
                or (content_hash is not None and has_hash(state, photos, content_hash))):
            return None
        return place(photos, state, uuid_str, order, content_hash=content_hash)

    with photo_lock("memory", memory_id):
        try:
            placed = mutate_photos("memory", memory_id, place_photo)
        except PhotoWriteConflict:
            # Refused like any other placement, but the caller says why.
            if owner_dir is not None:
                _delete_photo_files(owner_dir, memory_id, [uuid_str])
            raise
        if placed is None:
            if owner_dir is not None:
                _delete_photo_files(owner_dir, memory_id, [uuid_str])
            return False
        bust_project_payloads(placed.cache_ref)
    return True


def _rerank_memory_photo(memory_id: int, content_hash: str, order: int,
                         epoch: Optional[int] = None) -> bool:
    """Move the memory's photo carrying *content_hash* to rank *order* (a
    Polarsteps re-sync, issue #565). Returns False only when no photo listed
    carries the hash, so the caller places the download as a new photo.

    True otherwise, whether the photo moved, was already in place, or nothing
    was done because the memory is gone or *epoch* is given and differs from
    the stored one (a replace since the download was queued). The photo keeps
    its uuid, files, hash and source.

    Takes ``photo_lock``; the check of the hash inside the compare-and-set is
    the authoritative one. ``PhotoWriteConflict`` propagates.
    """
    found = {"absent": False}

    def move(photos, state, row):
        photos = [p for p in photos if p]
        found["absent"] = False
        if epoch is not None and state["epoch"] != epoch:
            return None
        photo_uuid = uuid_with_hash(state, photos, content_hash)
        if photo_uuid is None:
            found["absent"] = True
            return None
        moved = rerank_in_order(photos, state, photo_uuid, order)
        return None if moved == (photos, state) else moved

    with photo_lock("memory", memory_id):
        written = mutate_photos("memory", memory_id, move)
        if written is not None:
            bust_project_payloads(written.cache_ref)
    return not found["absent"]


def _download_photo_from_url(
    memory_id: int, url: str, user_id: str, project_id: Optional[int] = None,
    order: Optional[int] = None, epoch: Optional[int] = None, rerank: bool = False,
    fetch_id: Optional[int] = None,
) -> None:
    """Fetch *url* and place it in the memory. With *fetch_id*, the
    ``photo_fetch`` row the route wrote is finished on every exit with what
    the download came to (#716, ``photo_fetches.finish``); an exception is a
    failure."""
    outcome = photo_fetches.FAILED
    try:
        outcome = _fetch_and_place_photo(memory_id, url, user_id, project_id, order, epoch, rerank)
    finally:
        if fetch_id is not None:
            photo_fetches.finish(fetch_id, outcome)


def _memory_has_photo(memory_id: int, content_hash: str) -> bool:
    """Whether the memory lists a photo carrying *content_hash*."""
    with get_session() as sess:
        mem_row = sess.get(DBMemory, memory_id)
        return mem_row is not None and has_hash(
            load_state(mem_row.photo_order_json),
            [p for p in json.loads(mem_row.photos_json or "[]") if p], content_hash,
        )


def _fetch_and_place_photo(
    memory_id: int, url: str, user_id: str, project_id: Optional[int],
    order: Optional[int], epoch: Optional[int], rerank: bool,
):
    """The download itself. Returns ``photo_fetches.STORED`` when the memory
    holds the photo afterwards (placed, or already there), the storage
    refusal that kept it out, or ``photo_fetches.FAILED``."""
    try:
        # The client picks this URL: fetch it only from a public address
        # (src/utils/safe_fetch), capped like a direct upload.
        content = fetch_bytes(url, max_bytes=_MAX_PHOTO_FETCH_BYTES, total_timeout=60)
    except Exception:
        _log.exception(
            "Photo download failed for memory: memory_id=%s project_id=%s user_id=%s url=%s",
            memory_id, project_id, user_id, url,
        )
        return photo_fetches.FAILED
    # A memory never stores the same downloaded photo twice (issue #566): a
    # repeated import fetches it, finds its hash and stores nothing. This
    # check, outside the lock, only spares the quota check and the writes;
    # the one at placement is authoritative.
    content_hash = hashlib.sha256(content).hexdigest()
    duplicate = _memory_has_photo(memory_id, content_hash)
    if duplicate and rerank and order is not None:
        # A re-sync (issue #565) puts the photo the memory has at the
        # download's rank instead. Should it be gone by the time the lock is
        # held, the download is placed like any photo the memory lacks.
        try:
            if _rerank_memory_photo(memory_id, content_hash, order, epoch):
                return photo_fetches.STORED
        except PhotoWriteConflict:
            _log.error("Photo re-sync for memory %s not applied: its photo list kept changing", memory_id)
            return photo_fetches.FAILED
    elif duplicate:
        _log.info("Skipped photo download for memory %s: it already has this photo", memory_id)
        return photo_fetches.STORED
    uuid_str = str(uuid_lib.uuid4())
    # Same quota rule as a direct upload, but this runs in a background task —
    # there is no request left to answer 402 on, so it just declines to store.
    # The refusal is returned, and recorded by the caller (#716).
    try:
        _save_photo_files(user_id, memory_id, uuid_str, content)
    except QuotaExceeded as exc:
        _log.info("Skipped photo download for user %s: storage quota reached", user_id)
        return exc
    try:
        placed = _write_memory_photo(memory_id, uuid_str, order, epoch, owner_dir=user_id,
                                     content_hash=content_hash)
    except PhotoWriteConflict:
        _log.error("Photo download for memory %s not placed: its photo list kept changing", memory_id)
        return photo_fetches.FAILED
    # Not placed: the memory is gone, a re-import replaced its photos, or a
    # concurrent download placed the same photo first — only that last one
    # leaves the memory holding it.
    if placed or _memory_has_photo(memory_id, content_hash):
        return photo_fetches.STORED
    return photo_fetches.FAILED


class PhotoFromUrlIn(BaseModel):
    url: str = Field(description="Public URL of the image to download")
    order: Optional[int] = Field(
        None, ge=0, le=9999,
        description="Intended position of this photo within the memory's photo list "
                    "(e.g. its index in a Polarsteps step); preserved even if concurrent "
                    "downloads complete out of order. Omit to append.",
    )
    rerank: bool = Field(
        False,
        description="Polarsteps re-sync: when the memory already has this photo, move it to "
                    "`order` instead of storing nothing. Needs `order`; ignored without it.",
    )


def _upload_owner_dir(memory_id: int, user_info_id: int) -> str:
    """The upload's access and plan checks; the owner whose tree it goes to."""
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id)
        owner_dir = _owner_dir_id(sess, mem_row)
        ensure_can_add(sess, int(owner_dir), mem_row.project_id)
    return owner_dir


@router.post("/{memory_id}/photos", status_code=status.HTTP_201_CREATED,
             response_model=UUIDOut, summary="Upload a photo")
async def upload_photo(
    memory_id: int,
    file: Annotated[UploadFile, File()],
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Upload a JPEG photo; a 400×400 thumbnail is generated automatically."""
    user_info_id = int(current_user["sub"])
    # Every database step of this coroutine goes to the thread pool (#759):
    # on the event loop, one waiting for SQLite's write lock would stall every
    # other request to the API.
    owner_dir = await run_in_threadpool(_upload_owner_dir, memory_id, user_info_id)
    raw = await file.read()
    if len(raw) > _MAX_PHOTO_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Photo exceeds the {_MAX_PHOTO_UPLOAD_BYTES // (1024 * 1024)}MB upload limit",
        )
    # The bytes land in the owner's tree, so it is the owner's quota that
    # applies — a companion uploading to a shared trip spends the owner's
    # space. _save_photo_files checks it on the bytes it will store.
    photo_uuid = str(uuid_lib.uuid4())
    # JPEG decode + LANCZOS thumbnail resize is CPU-bound; run it off the event
    # loop so one upload doesn't stall every other in-flight request (mirrors
    # the read-path thumbnail server's own move to a thread — see the
    # semaphore comment above — but here via FastAPI's thread pool instead of
    # a sync route, since the rest of this handler needs to stay async).
    await run_in_threadpool(_save_photo_files, owner_dir, memory_id, photo_uuid, raw)
    try:
        placed = await run_in_threadpool(
            _write_memory_photo, memory_id, photo_uuid, owner_dir=owner_dir)
    except PhotoWriteConflict:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=PHOTO_CONFLICT_DETAIL)
    if not placed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory not found")
    return {"uuid": photo_uuid}


@router.post("/{memory_id}/photos/from-url", status_code=202,
             response_model=QueuedOut, summary="Queue a photo download from URL")
def queue_photo_from_url(
    memory_id: int,
    body: PhotoFromUrlIn,
    background_tasks: BackgroundTasks,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Enqueue a background download of a photo from a public URL.

    The fetch is recorded in ``photo_fetch`` (#716): ``queued`` until the
    download ends, replacing whatever the URL had for this memory. A plan
    refusal here is recorded as ``left_out`` before the 402 goes out.

    A plain ``def``, so FastAPI runs it in the thread pool (#729): it reads
    and writes the database and awaits nothing. As a coroutine it did that on
    the event loop, and while another writer held SQLite's write lock every
    request to the API waited behind it — an import posts these by the dozen.
    """
    user_info_id = int(current_user["sub"])
    refusal: Optional[QuotaExceeded] = None
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id)
        owner_dir = _owner_dir_id(sess, mem_row)
        project_id = mem_row.project_id
        try:
            ensure_can_add(sess, int(owner_dir), project_id)
        except QuotaExceeded as exc:
            refusal = exc
        else:
            # A re-import that clears the memory before this download lands
            # bumps the epoch, and the download is then dropped (#237).
            epoch = load_state(mem_row.photo_order_json)["epoch"]
    if refusal is not None:
        # Its own committed transaction, after this session is closed, so the
        # 402 undoes nothing.
        try:
            photo_fetches.record(project_id, memory_id, int(owner_dir), body.url,
                                 photo_fetches.LEFT_OUT)
        except Exception:  # noqa: BLE001 — the refusal still goes out
            _log.exception("Photo fetch for memory %s: the refusal could not be recorded",
                           memory_id)
        raise refusal
    fetch_id = photo_fetches.record(project_id, memory_id, int(owner_dir), body.url,
                                    photo_fetches.QUEUED)
    background_tasks.add_task(
        _download_photo_from_url, memory_id, body.url, owner_dir, project_id, body.order, epoch,
        body.rerank, fetch_id,
    )
    return {"queued": True}


class PhotoResyncIn(BaseModel):
    mode: Literal["merge", "replace"] = Field(
        description="`merge`: keep every photo and recognise the ones already there, so the "
                    "downloads that follow (with `rerank`) add the missing ones and reorder the rest. "
                    "`replace`: delete every photo of the memory first (trip owner only).",
    )
    photo_count: Optional[int] = Field(
        None, ge=0,
        description="How many photos the app is about to queue. Required for `replace`, "
                    "ignored for `merge`.",
    )

    @model_validator(mode="after")
    def _replace_needs_a_count(self):
        if self.mode == "replace" and self.photo_count is None:
            raise ValueError("photo_count is required for mode 'replace'")
        return self


@router.post("/{memory_id}/photos/resync", response_model=OkOut,
             summary="Prepare a memory for a Polarsteps photo re-sync")
def resync_photos(
    memory_id: int,
    body: PhotoResyncIn,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Prepare a memory imported from Polarsteps for its step's photos to be
    queued again with ``POST /photos/from-url`` (issue #565).

    ``merge`` (editor): each listed photo with no hash gets the sha256 of its
    file, so the downloads that follow recognise it. Nothing else changes.

    ``replace`` (trip owner): the photo list is emptied, the epoch bumped (so
    downloads still in flight are dropped), and the files of the photos that
    were listed are deleted, with the owner's storage counter following.
    Files the list does not name are left alone: an upload waiting to be
    placed is still placed. Refused, with nothing deleted, when there is no
    photo to download (409) or the owner's storage is full (402).

    409 for a memory with no Polarsteps step id, either mode.
    """
    user_info_id = int(current_user["sub"])
    replace = body.mode == "replace"
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id,
                                    min_role="owner" if replace else "editor")
        if mem_row.polarsteps_step_id is None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail="This memory was not imported from a Polarsteps step.")
        owner_dir = _owner_dir_id(sess, mem_row)
        # Both modes prepare for photos to be added: refused, with nothing
        # hashed or deleted, while the account is over its plan (#718).
        ensure_can_add(sess, int(owner_dir), mem_row.project_id)
        if replace:
            if body.photo_count == 0:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                    detail="This step has no photos to download.")
            # The downloads after the delete would be declined by this same
            # check; refuse before anything is deleted. 402 via QuotaExceeded.
            ensure_storage_quota(sess, int(owner_dir), 1)
        else:
            # Hashed before the lock is taken, as a re-import does.
            hashes = _hash_unhashed_photos(owner_dir, mem_row)

    listed: List[str] = []

    def empty(photos, state, row):
        listed[:] = [p for p in photos if p]
        return [], clear(state)

    def fill(photos, state, row):
        filled = fill_hashes(photos, state, hashes)
        return None if filled == state else (photos, filled)

    with photo_lock("memory", memory_id):
        try:
            written = mutate_photos("memory", memory_id, empty if replace else fill)
        except PhotoWriteConflict:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=PHOTO_CONFLICT_DETAIL)
        if written is not None:
            bust_project_payloads(written.cache_ref)
        if replace:
            if written is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory not found")
            # Only once the list no longer names them, and only those: files
            # the list does not name belong to an upload waiting to be placed.
            _delete_photo_files(owner_dir, memory_id, listed)
    return {"ok": True}


@router.delete("/{memory_id}/photos/{photo_uuid}", status_code=status.HTTP_204_NO_CONTENT,
               summary="Delete a photo")
def delete_photo(
    memory_id: int,
    photo_uuid: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Remove a photo from a memory and delete its files from disk."""
    user_info_id = int(current_user["sub"])

    def drop(photos, state, row):
        if photo_uuid not in photos:
            return None
        return remove_from_order(photos, state, photo_uuid)

    with photo_lock("memory", memory_id):
        with get_session() as sess:
            mem_row = _get_owned_memory(sess, memory_id, user_info_id)
            owner_dir = _owner_dir_id(sess, mem_row)
        try:
            removed = mutate_photos("memory", memory_id, drop)
        except PhotoWriteConflict:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=PHOTO_CONFLICT_DETAIL)
        if removed is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo not found")
        bust_project_payloads(removed.cache_ref)
        # Only once the list no longer names the photo.
        _delete_photo_files(owner_dir, memory_id, [photo_uuid])



def _replace_owner_dir(memory_id: int, old_uuid: str, user_info_id: int) -> str:
    """A replace's access check and the photo it names; the owner's tree."""
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id)
        owner_dir = _owner_dir_id(sess, mem_row)
        photos: List[str] = json.loads(mem_row.photos_json or "[]")
        if old_uuid not in photos:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo not found")
    return owner_dir

@router.put("/{memory_id}/photos/{old_uuid}/replace", status_code=status.HTTP_200_OK,
            response_model=UUIDOut, summary="Replace a photo")
async def replace_photo(
    memory_id: int,
    old_uuid: str,
    file: Annotated[UploadFile, File()],
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Replace a photo's bytes with a higher-quality upload, keeping its position in photos_json."""
    user_info_id = int(current_user["sub"])
    # In the thread pool, as every database step of an upload (#759).
    owner_dir = await run_in_threadpool(_replace_owner_dir, memory_id, old_uuid, user_info_id)

    raw = await file.read()
    if len(raw) > _MAX_PHOTO_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Photo exceeds the {_MAX_PHOTO_UPLOAD_BYTES // (1024 * 1024)}MB upload limit",
        )
    # Storage, hashes, files and the list write: api/photo_replace.py. The
    # decode is CPU-bound, so it runs off the event loop. The quota is the
    # owner's: the bytes land in their tree.
    try:
        new_uuid = await run_in_threadpool(
            replace_photo_bytes, "memory", memory_id, old_uuid, raw, owner_dir=owner_dir)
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


@router.get("/{memory_id}/photos/{photo_uuid}", summary="Serve full-resolution photo")
def serve_photo(
    memory_id: int,
    photo_uuid: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Return the full-resolution JPEG for a memory photo."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id, min_role="viewer")
        owner_dir = _owner_dir_id(sess, mem_row)
        photos: List[str] = json.loads(mem_row.photos_json or "[]")
        if photo_uuid not in photos:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo not found")

    full_path = photo_file(photo_folder(_DATA_DIR, owner_dir, "memories", memory_id), photo_uuid)
    if full_path is None or not full_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    return FileResponse(str(full_path), media_type=photo_media_type(full_path))


def stripped_photo_response(original: Path, headers: Dict[str, str]) -> FileResponse:
    """The stripped copy of *original* as a response; 404 if it cannot be made.

    A photo deleted under a first serve, or a file on disk that is not a
    readable image, is simply not there — never the original in its place
    (issue #430). Shared by the share-link routes and the app's own route.
    """
    try:
        copy = ensure_share_copy(original)
    except (FileNotFoundError, UndecodablePhoto):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    return FileResponse(str(copy), media_type="image/jpeg", headers=headers)


@router.get("/{memory_id}/photos/{photo_uuid}/shareable",
            summary="Serve the metadata-free copy of a photo")
def serve_photo_shareable(
    memory_id: int,
    photo_uuid: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """The copy a share link would get — location and device EXIF removed —
    for the signed-in owner or member (issue #430).

    What the app hands to the OS share sheet leaves the app for good, so it
    is this copy and not the original; fetching it here rather than through
    a share link means sharing a photo never has to create one. Cacheable by
    the caller's own browser only, never by a shared cache.
    """
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id, min_role="viewer")
        owner_dir = _owner_dir_id(sess, mem_row)
        photos: List[str] = json.loads(mem_row.photos_json or "[]")
        if photo_uuid not in photos:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo not found")

    full_path = photo_file(photo_folder(_DATA_DIR, owner_dir, "memories", memory_id), photo_uuid)
    if full_path is None or not full_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    return stripped_photo_response(full_path, {"Cache-Control": "private, max-age=86400"})


@router.get("/{memory_id}/photos/{photo_uuid}/thumb", summary="Serve photo thumbnail")
def serve_photo_thumb(
    memory_id: int,
    photo_uuid: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Return the 400×400 thumbnail JPEG; falls back to full-res if thumb is missing."""
    if not _thumb_semaphore.acquire(blocking=False):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server busy, retry shortly",
        )
    try:
        user_info_id = int(current_user["sub"])
        with get_session() as sess:
            mem_row = _get_owned_memory(sess, memory_id, user_info_id, min_role="viewer")
            owner_dir = _owner_dir_id(sess, mem_row)
            photos: List[str] = json.loads(mem_row.photos_json or "[]")
            if photo_uuid not in photos:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo not found")

        photo_path = photo_folder(_DATA_DIR, owner_dir, "memories", memory_id)
        thumb_path = photo_file(photo_path, photo_uuid, "_thumb")
        if thumb_path is None or not thumb_path.exists():
            full_path = photo_file(photo_path, photo_uuid)
            if full_path is not None and full_path.exists():
                return FileResponse(str(full_path), media_type=photo_media_type(full_path))
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
        return FileResponse(str(thumb_path), media_type="image/jpeg")
    finally:
        _thumb_semaphore.release()


# ── Comments ──────────────────────────────────────────────────────────────────

def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_comment_tree(rows: List[DBMemoryComment]) -> List[Dict]:
    """Convert flat comment rows into a fully recursive tree."""
    by_id: Dict[int, Dict] = {}
    for r in rows:
        by_id[r.id] = {
            "id": r.id,
            "user_info_id": r.user_info_id,
            "commenter_name": r.commenter_name,
            "text": r.text,
            "created_at": r.created_at,
            "replies": [],
        }
    roots: List[Dict] = []
    for r in rows:
        node = by_id[r.id]
        if r.parent_comment_id is not None and r.parent_comment_id in by_id:
            by_id[r.parent_comment_id]["replies"].append(node)
        else:
            roots.append(node)
    return roots


class CommentBody(BaseModel):
    text: str = Field(description="Comment body text")
    parent_comment_id: Optional[int] = Field(None, description="ID of the parent comment for threaded replies")


@router.get("/{memory_id}/comments", response_model=List[CommentOut],
            summary="List comments")
def list_comments(
    memory_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Return all comments on a memory as a recursive tree (replies nested under parents)."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        _get_owned_memory(sess, memory_id, user_info_id, min_role="viewer")
        rows = sess.exec(
            select(DBMemoryComment)
            .where(DBMemoryComment.memory_id == memory_id)
            .order_by(DBMemoryComment.created_at)
        ).all()
        return _build_comment_tree(list(rows))


@router.post("/{memory_id}/comments", status_code=status.HTTP_201_CREATED,
             response_model=IDOut, summary="Add a comment")
def add_comment(
    memory_id: int,
    body: CommentBody,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Add a top-level comment or a threaded reply to an existing comment."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id)
        user_row = sess.get(UserInfo, user_info_id)
        # Snapshot shown to other members: never the address (#507).
        commenter_name = public_name(sess, user_row)

        if body.parent_comment_id is not None:
            parent = sess.get(DBMemoryComment, body.parent_comment_id)
            if parent is None or parent.memory_id != memory_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid parent comment")

        row = DBMemoryComment(
            memory_id=memory_id,
            parent_comment_id=body.parent_comment_id,
            user_info_id=user_info_id,
            commenter_name=commenter_name,
            text=body.text,
            created_at=_utc_now(),
        )
        sess.add(row)
        # The project payload carries each memory's comment_count (issue #178).
        cache_ref = project_cache_ref(sess, mem_row.project_id)
        sess.commit()
        bust_project_payloads(cache_ref)
        return {"id": row.id}


@router.delete("/{memory_id}/comments/{comment_id}", status_code=status.HTTP_204_NO_CONTENT,
               summary="Delete a comment")
def delete_comment(
    memory_id: int,
    comment_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Delete a comment and all its replies. Allowed for the comment author or project owner."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id)
        comment_row = sess.get(DBMemoryComment, comment_id)
        if comment_row is None or comment_row.memory_id != memory_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Comment not found")

        project_row = sess.get(DBProject, mem_row.project_id)
        is_owner = project_row is not None and project_row.user_info_id == user_info_id
        is_author = comment_row.user_info_id == user_info_id
        if not (is_owner or is_author):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

        _delete_comment_subtree(sess, comment_id)
        cache_ref = project_cache_ref(sess, mem_row.project_id)
        sess.commit()
        bust_project_payloads(cache_ref)


def _delete_comment_subtree(sess, comment_id: int) -> None:
    """Delete a comment and all its descendants (BFS)."""
    queue = [comment_id]
    while queue:
        current = queue.pop(0)
        children = sess.exec(
            select(DBMemoryComment).where(DBMemoryComment.parent_comment_id == current)
        ).all()
        for child in children:
            queue.append(child.id)
            sess.delete(child)
        row = sess.get(DBMemoryComment, current)
        if row is not None:
            sess.delete(row)


# ── Likes ─────────────────────────────────────────────────────────────────────

@router.get("/{memory_id}/likes", response_model=LikesOut, summary="Get likes")
def get_likes(
    memory_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Return the like count, whether the caller has liked this memory, and the list of likers."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        _get_owned_memory(sess, memory_id, user_info_id, min_role="viewer")
        like_rows = sess.exec(
            select(DBMemoryLike).where(DBMemoryLike.memory_id == memory_id)
        ).all()
        liked_by_me = any(r.user_info_id == user_info_id for r in like_rows)
        return {
            "count": len(like_rows),
            "liked_by_me": liked_by_me,
            "likers": [{"name": r.liker_name, "user_info_id": r.user_info_id} for r in like_rows],
        }


@router.post("/{memory_id}/like", status_code=status.HTTP_204_NO_CONTENT,
             summary="Like a memory")
def like_memory(
    memory_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Like a memory. Idempotent — calling this twice has no effect."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id)
        existing = sess.exec(
            select(DBMemoryLike).where(
                DBMemoryLike.memory_id == memory_id,
                DBMemoryLike.user_info_id == user_info_id,
            )
        ).first()
        if existing:
            return
        user_row = sess.get(UserInfo, user_info_id)
        # Snapshot shown to other members: never the address (#507).
        liker_name = public_name(sess, user_row)
        sess.add(DBMemoryLike(
            memory_id=memory_id,
            user_info_id=user_info_id,
            liker_name=liker_name,
            created_at=_utc_now(),
        ))
        # The project payload carries each memory's like_count (issue #178).
        cache_ref = project_cache_ref(sess, mem_row.project_id)
        sess.commit()
        bust_project_payloads(cache_ref)


@router.delete("/{memory_id}/like", status_code=status.HTTP_204_NO_CONTENT,
               summary="Unlike a memory")
def unlike_memory(
    memory_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Remove the caller's like from a memory. No-op if not liked."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id)
        existing = sess.exec(
            select(DBMemoryLike).where(
                DBMemoryLike.memory_id == memory_id,
                DBMemoryLike.user_info_id == user_info_id,
            )
        ).first()
        if existing:
            cache_ref = project_cache_ref(sess, mem_row.project_id)
            sess.delete(existing)
            sess.commit()
            bust_project_payloads(cache_ref)


# ── Translations ──────────────────────────────────────────────────────────────

import json as _json


@router.get("/{memory_id}/translations/{lang_code}", response_model=TranslationOut,
            summary="Get memory translation")
async def get_translation(
    memory_id: int,
    lang_code: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Return a translated version of the memory's name and description.

    Translations are generated on first request via Google Translate and cached
    in the database. Subsequent calls for the same memory + language return
    instantly from cache. The language must be enabled in the project's settings.
    """
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        mem_row = _get_owned_memory(sess, memory_id, user_info_id, min_role="viewer")
        if _is_encrypted_envelope(mem_row.name) or _is_encrypted_envelope(mem_row.description):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot translate an encrypted memory",
            )
        project_row = sess.get(DBProject, mem_row.project_id)
        allowed_langs = _json.loads(getattr(project_row, 'languages_json', None) or "[]")
        if lang_code not in allowed_langs:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Language not enabled for this project")

        cached = sess.exec(
            select(DBMemoryTranslation).where(
                DBMemoryTranslation.memory_id == memory_id,
                DBMemoryTranslation.lang_code == lang_code,
            )
        ).first()
        if cached:
            return {"lang_code": lang_code, "name": cached.name, "description": cached.description}

    try:
        translated_name = await translate_text(mem_row.name, lang_code) if mem_row.name else None
        translated_desc = await translate_text(mem_row.description, lang_code) if mem_row.description else None
    except Exception as exc:
        _log.exception(
            "Translation failed for memory %s -> %s", memory_id, lang_code
        )
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Translation service error: {exc}") from exc

    with get_session() as sess:
        row = DBMemoryTranslation(
            memory_id=memory_id,
            lang_code=lang_code,
            name=translated_name,
            description=translated_desc,
            created_at=_utc_now(),
        )
        sess.add(row)
        sess.commit()

    return {"lang_code": lang_code, "name": translated_name, "description": translated_desc}
