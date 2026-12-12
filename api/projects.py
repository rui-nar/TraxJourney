"""REST projects endpoints — list, create, open, update, and delete projects.

Routes:
    GET    /api/projects/                — list saved projects for current user
    POST   /api/projects/                — create new project
    GET    /api/projects/{trip_id}       — get project data (GeoJSON + metadata)
    GET    /api/projects/{trip_id}/meta  — get project metadata (lightweight)
    GET    /api/projects/{trip_id}/elevation  — compact per-activity elevation profiles
    GET    /api/projects/{trip_id}/memory-photos — photo uuids per memory (poll-sized)
    GET    /api/projects/{trip_id}/photo-fetches — background photo fetches running / left out
    GET    /api/projects/{trip_id}/content-days  — day keys holding content for any member
    GET    /api/projects/{trip_id}/stats    — get project statistics
    PUT    /api/projects/{trip_id}       — update project name or dates
    DELETE /api/projects/{trip_id}       — delete a project
    PATCH  /api/projects/{trip_id}/day-meta   — set or delete individual days' metadata
    PUT    /api/projects/{trip_id}/day-meta   — retired, answers 426 (issue #397)
    GET    /api/projects/{trip_id}/sync-meta  — get sync configuration
    PUT    /api/projects/{trip_id}/sync-meta  — update sync configuration
    PUT    /api/projects/{trip_id}/track-style   — update track style
    PUT    /api/projects/{trip_id}/languages  — update translation languages
    GET    /api/projects/{trip_id}/sync/check    — check for new activities to sync

Import/export, activities, item ordering, segments, and sharing endpoints live in
their own sibling modules (api.project_transfer, api.activities, api.project_items,
api.segments, api.project_shares) — see api/project_shared.py for the infra they
all share.
"""
from __future__ import annotations

import json
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Dict, List, Optional

from models.db import get_session
from sqlalchemy import delete as sa_delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field

from api.deps import get_current_user
from api.members import public_name_given_username
from api.geo import (
    bust_project_cache,
    project_cache_generation,
    project_cache_get,
    project_cache_store,
)
from api.photo_locks import photo_lock
from api.project_access import require_role, resolve_trip
from src.project.elevation_codec import build_elevation_payload
from api.project_shared import (
    _refresh_stats_background,
    _repo,
    build_details_payload,
    build_meta_payload,
    details_cache_key,
    gzip_json,
    meta_cache_key,
    queue_share_tiles_refresh,
    queue_stats_refresh,
)
from models.project_db import (
    DBActivity,
    DBEncounter,
    DBJournalEntry,
    DBMemory,
    DBPhotoFetch,
    DBProject,
    DBProjectItem,
    DBProjectMember,
    DBProjectSyncMeta,
)
from models.user import LocalUser, UserInfo, PolarstepsToken, StravaToken
from src.api.polarsteps_client import PolarstepsClient, format_step
from src.billing.entitlements import ensure_project_quota, ensure_trip_days_quota
from src.billing.usage import _inside_user_dir, unlink_and_record
from src.models.activity import parse_activities_or_log
from src.models.project import (
    DEFAULT_SLEEPING_GROUPS,
    DayMeta,
    Project,
    day_counters_from_json,
    tag_options_with_untagged,
)
from src.project.project_io import ProjectIO
from src.project.traxj_schema import day_meta_fault
from src.project.repo_core import (
    StaleWriteError,
    _parse_day_meta_json,
    bump_lock_version,
    check_and_bump_lock_version,
)
from src.project.repo_retry import DEFAULT_ATTEMPTS, _backoff
from src.project.repo_transfer import _is_name_clash
from src.project.project_repo import _compute_stats
from src.utils import photo_fetches
from src.utils.logging import get_logger
from src.utils.photo_paths import photo_files, photo_folder

router = APIRouter(prefix="/api/projects", tags=["projects"])

_log = get_logger(__name__)


def _name_taken(name: str) -> HTTPException:
    """409 for a trip name the owner already has.

    One response whether the pre-check saw the other trip or the unique index
    on (owner, name) caught it after a concurrent request took the name
    (issue #467): the client cannot tell the two apart, and need not.
    """
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"Project '{name}' already exists",
    )


def _gzip_response(gz_bytes: bytes, cache_status: str) -> Response:
    """Serve pre-gzipped JSON bytes straight from the payload cache."""
    return Response(
        content=gz_bytes,
        media_type="application/json",
        headers={"Content-Encoding": "gzip", "X-Cache": cache_status},
    )


# ── Response schemas ──────────────────────────────────────────────────────────

class ProjectCreatedOut(BaseModel):
    trip_id: str = Field(description="The trip's permanent id")
    name: str = Field(description="Final project name (may differ if trimmed)")
    filename: str = Field(description="Backing filename for legacy file-based access")

class ProjectUpdatedOut(BaseModel):
    trip_id: str = Field(description="The trip's permanent id (a rename keeps it)")
    name: str = Field(description="Project name after update (reflects any rename)")
    trip_start: Optional[str] = Field(None, description="Trip start date (YYYY-MM-DD) or null")

class SyncMetaOut(BaseModel):
    auto_sync_enabled: bool = Field(description="Whether auto-sync is active for this project")
    linked_ps_trip_id: Optional[int] = Field(None, description="Linked Polarsteps trip ID, or null")
    last_strava_sync_at: Optional[float] = Field(None, description="Unix timestamp of last Strava sync")
    last_ps_sync_at: Optional[float] = Field(None, description="Unix timestamp of last Polarsteps sync")


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/", summary="List projects")
def list_projects(current_user: Annotated[dict, Depends(get_current_user)]):
    """Return the current user's own projects plus those shared with them.

    Each entry carries ``owner_id``/``owner_name``/``role`` ("owner" |
    "editor") and the ``trip_id`` that addresses it on the project routes,
    own or shared alike (issues #106, #681).
    """
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        own = _repo.list_projects(sess, user_info_id)
        for entry in own:
            entry.update(owner_id=user_info_id, owner_name="", role="owner")

        shared = []
        memberships = sess.exec(
            select(DBProjectMember).where(DBProjectMember.user_info_id == user_info_id)
        ).all()

        # Batch-load the member projects and their owners in two queries total
        # instead of two per membership (was an N+1).
        project_ids = [m.project_id for m in memberships]
        projects_by_id: Dict[int, DBProject] = {}
        owners_by_id: Dict[int, UserInfo] = {}
        usernames_by_local_id: Dict[int, str] = {}
        if project_ids:
            projects_by_id = {
                p.id: p for p in sess.exec(
                    select(DBProject).where(DBProject.id.in_(project_ids))
                ).all()
            }
            owner_ids = {p.user_info_id for p in projects_by_id.values()}
            if owner_ids:
                owners_by_id = {
                    u.id: u for u in sess.exec(
                        select(UserInfo).where(UserInfo.id.in_(owner_ids))
                    ).all()
                }
            # Sign-in names, so an owner whose display name is their address
            # is not shown by it (#507) — batched like the owners above.
            local_ids = {u.local_auth_id for u in owners_by_id.values()
                         if u.local_auth_id is not None}
            if local_ids:
                usernames_by_local_id = {
                    lu.id: lu.username for lu in sess.exec(
                        select(LocalUser).where(LocalUser.id.in_(local_ids))
                    ).all()
                }

        for m in memberships:
            proj = projects_by_id.get(m.project_id)
            if proj is None:
                continue
            owner_user = owners_by_id.get(proj.user_info_id)
            shared.append({
                "trip_id": proj.public_id,
                "name": proj.name,
                "filename": proj.name + ProjectIO.EXTENSION,
                "owner_id": proj.user_info_id,
                "owner_name": public_name_given_username(
                    owner_user,
                    usernames_by_local_id.get(owner_user.local_auth_id)
                    if owner_user else None),
                "role": m.role,
            })
        shared.sort(key=lambda e: e["name"])
        return own + shared


class CreateProjectRequest(BaseModel):
    name: str


@router.post("/", status_code=status.HTTP_201_CREATED, response_model=ProjectCreatedOut,
             summary="Create a project")
def create_project(
    body: CreateProjectRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    user_info_id = int(current_user["sub"])
    name = body.name.strip() or "My Trip"
    with get_session() as sess:
        if _repo.name_taken(sess, user_info_id, name):
            raise _name_taken(name)
        # Plan limit (issue #121) — raises QuotaExceeded → 402. No-op unless the
        # deployment sells plans *and* has quota enforcement switched on.
        ensure_project_quota(sess, user_info_id)
        try:
            # The id of the row written, not a lookup by name after the
            # commit, which a rename in between would defeat (U1R1-1).
            trip_id = _repo.create_project(sess, user_info_id, name)
        except IntegrityError as exc:
            # A concurrent request took the name after the check above
            # (issue #467); the unique index refused this insert.
            sess.rollback()
            if not _is_name_clash(exc):
                raise
            raise _name_taken(name) from None
    return {"trip_id": trip_id, "name": name, "filename": name + ProjectIO.EXTENSION}


@router.get("/{trip_id}", summary="Get full project data")
def get_project(
    trip_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Full project data — the same shape as ``/meta`` but with elevation_profile
    and map.summary_polyline present on each activity.

    Served from the per-project payload cache when warm (issue #178 follow-up):
    this endpoint had the identical cold-load cost as ``/meta`` — 12-13 s on a
    real 219-activity project, with zero improvement on repeat calls since it
    had no cache at all. Rides the same cache infra as ``/meta`` (see
    api.project_shared), keyed per caller for the same reason: journal entries
    are filtered per-author and ``caller_role`` is baked into the body.
    """
    user_info_id = int(current_user["sub"])
    t0 = time.time()
    with get_session() as sess:
        row = resolve_trip(sess, user_info_id, trip_id)
        project_id = row.id
        cache_key = details_cache_key(project_id, user_info_id)
        cached = project_cache_get(cache_key)
        if cached is not None:
            return _gzip_response(cached, "HIT")

        gen = project_cache_generation(project_id)  # before the read, so a bust wins
        data = build_details_payload(sess, row, user_info_id)
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    t1 = time.time()

    gz_bytes = gzip_json(data)
    project_cache_store(cache_key, gz_bytes, gen)
    _log.info("project_details trip_id=%s load=%.3fs gzip=%.3fs cache=MISS",
              trip_id, t1 - t0, time.time() - t1)
    return _gzip_response(gz_bytes, "MISS")


@router.get("/{trip_id}/elevation", summary="Elevation profiles (compact)")
def get_project_elevation(
    trip_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Per-activity elevation profiles, delta+varint encoded (issue #295).

    An *additional* endpoint, not a change to ``GET /{trip_id}``: Android and iOS
    builds in the wild expect elevation_profile to arrive inside the full
    details payload, and they keep being served it.

    That payload measures 33 MB on a 180-day trip — ~9 s to fetch and ~5 s to
    decode on a real device — and elevation_profile is nearly all of it, as
    JSON text spending ~20 bytes per [distance, elevation] pair. The encoding
    here is lossless at the precision the data actually has (1 m distance,
    0.1 m elevation; see src/project/elevation_codec.py) and typically 5-10x
    smaller. Track geometry is untouched by any of this — it lives in
    /api/geo/project and stays full resolution.

    Rides the same payload cache and generation counter as every other
    per-project response, so one bust per mutation still covers it.
    """
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, user_info_id, trip_id)
        project_id = row.id

        cache_key = (project_id, "elevation")
        cached = project_cache_get(cache_key)
        if cached is not None:
            return _gzip_response(cached, "HIT")

        gen = project_cache_generation(project_id)
        # journal_user_id scopes journal items to the caller, as every other
        # read-only serialising path does. Without it this materialises every
        # member's journal to serialise elevation — needless work on an
        # endpoint whose whole purpose is spending less memory (#209, #276).
        project = _repo.get_project(
            sess, project_id,
            journal_user_id=user_info_id,
        )
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    gz_bytes = gzip_json(build_elevation_payload(project.activities))
    project_cache_store(cache_key, gz_bytes, gen)
    return _gzip_response(gz_bytes, "MISS")


@router.get("/{trip_id}/meta", summary="Get project metadata (lightweight)")
def get_project_meta(
    trip_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Same shape as GET /{trip_id} but with elevation_profile and map.summary_polyline
    absent from each activity.  Uses lightweight loading (deferred heavy columns).

    Served from the per-project payload cache when warm (issue #178): the client
    blocks its whole activity panel on this call and polls it every few seconds
    during a re-fetch or route resolve, while a cold load on a large project ran
    to 11-13 s. Cached bytes are pre-gzipped, so this returns a Response rather
    than a dict — same shape as the geo endpoints, and GZipMiddleware leaves an
    already-encoded body alone.
    """
    user_info_id = int(current_user["sub"])
    t0 = time.time()
    with get_session() as sess:
        row = resolve_trip(sess, user_info_id, trip_id)
        project_id = row.id
        cache_key = meta_cache_key(project_id, user_info_id)
        cached = project_cache_get(cache_key)
        if cached is not None:
            return _gzip_response(cached, "HIT")

        gen = project_cache_generation(project_id)  # before the read, so a bust wins
        data = build_meta_payload(sess, row, user_info_id)
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    t1 = time.time()

    gz_bytes = gzip_json(data)
    project_cache_store(cache_key, gz_bytes, gen)
    _log.info("project_meta trip_id=%s load=%.3fs gzip=%.3fs cache=MISS",
              trip_id, t1 - t0, time.time() - t1)
    return _gzip_response(gz_bytes, "MISS")


@router.get("/{trip_id}/memory-photos", summary="Photo uuids per memory (poll-sized)")
def get_project_memory_photos(
    trip_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """``{"photos": {memory_id: [uuid, ...]}}`` and nothing else (issue #308).

    The client polls this every few seconds for three minutes after a
    Polarsteps import, waiting for background photo downloads to land. It used
    to poll ``GET /{trip_id}`` with the cache bypassed: 36 MB on a 180-day trip,
    up to 60 times, while the server was busy fetching those very photos.

    ``/meta`` also carries these uuids — memory photos are hydrated whatever
    ``include_heavy`` says — and it is 73x smaller than the details payload, so
    polling it was the obvious alternative. Measured on the 219-activity /
    600-memory shape it is still the wrong instrument: ``/meta`` is 492 KB
    (76 KB gzipped) and 92 ms to rebuild against 75 KB (42 KB gzipped) and 7 ms
    here. And that cost is paid on *every* tick rather than absorbed by the
    payload cache, because ``_write_memory_photo`` busts the project's cached
    payloads as each photo lands: during the polling window a ``/meta`` poll is
    a MISS almost every time.

    Uncached for the same reason — an entry stored here would be invalidated
    before the next tick read it, so it could only ever cost a gzip and a
    store. And unkeyed by caller, unlike ``/meta``: ``photos_json`` holds no
    per-author content and is never encrypted (a memory's E2EE marker covers
    its name and description), so every member gets the same body.
    """
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, user_info_id, trip_id)
        rows = sess.exec(
            select(DBMemory.id, DBMemory.photos_json)
            .where(DBMemory.project_id == row.id)
        ).all()
    # Falsy entries are unfilled placeholders for a download that hasn't landed
    # yet — filtered out exactly as _row_to_memory does (see api/photo_locks.py).
    return {
        "photos": {
            str(mem_id): [p for p in json.loads(photos_json or "[]") if p]
            for mem_id, photos_json in rows
        }
    }


@router.get("/{trip_id}/photo-fetches", summary="Background photo fetches: running and left out")
def get_project_photo_fetches(
    trip_id: str,
    response: Response,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Where the trip's background photo fetches stand (#716, Decision 4).

    ``{"pending": n, "left_out": n, "memories": {memory_id: {"pending": n,
    "left_out": n}}}``, and with ``left_out`` > 0 a ``quota`` object shaped
    like a 402 body, absent once the owner's account has room for what was
    left out (``src/utils/photo_fetches.summary``). Any member may read it.
    Not cached: it is polled while the fetches run.
    """
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, user_info_id, trip_id)
        body = photo_fetches.summary(sess, row.id)
    response.headers["Cache-Control"] = "no-store"
    return body


def _day_key(raw: Optional[str]) -> str:
    """The "YYYY-MM-DD" part of a date or datetime string; "" when absent."""
    return (raw or "").split("T")[0]


def _content_day_keys(sess, project, visible_to: int | None = None) -> set[str]:
    """Day keys this project holds content on: activities, memories, journal
    entries, encounters and dated segments.

    ``visible_to`` None counts *every* member's content. An id counts only what
    that user can actually see, which differs for journals alone — they are
    per-user (issue #106), and a NULL author is a legacy row belonging to the
    project owner. The difference between the two answers is exactly the set of
    days a caller cannot account for, which is what #372 turns on.
    """
    days: set[str] = set()
    for model in (DBMemory, DBEncounter):
        days.update(
            _day_key(d) for d in sess.exec(
                select(model.date).where(model.project_id == project.id)
            ).all()
        )
    if visible_to is not None:
        # Only this user's own journals, plus legacy NULL-author rows when they
        # are the project owner.
        authors = (DBJournalEntry.user_info_id == visible_to) | (
            (DBJournalEntry.user_info_id.is_(None))
            & (project.user_info_id == visible_to)
        )
    else:
        # Every journal that somebody can still *see*. A member who leaves
        # keeps their rows (remove_member drops only the membership), and an
        # orphan like that is visible to nobody: counting it would pin its day
        # for everyone, forever, with no one able to clear it (issue #387
        # review). Legacy NULL authors belong to the owner.
        member_ids = select(DBProjectMember.user_info_id).where(
            DBProjectMember.project_id == project.id
        )
        authors = (
            DBJournalEntry.user_info_id.is_(None)
            | (DBJournalEntry.user_info_id == project.user_info_id)
            | DBJournalEntry.user_info_id.in_(member_ids)
        )
    days.update(
        _day_key(d) for d in sess.exec(
            select(DBJournalEntry.date).where(
                DBJournalEntry.project_id == project.id, authors
            )
        ).all()
    )
    days.update(
        _day_key(d) for d in sess.exec(
            select(DBActivity.start_date_local)
            .join(DBProjectItem, DBProjectItem.activity_id == DBActivity.id)
            .where(DBProjectItem.project_id == project.id)
        ).all()
    )
    # Segments carry their date inside the serialised ConnectingSegment, and an
    # undated one is placed by its neighbours rather than by a day of its own —
    # _day_key drops those to "".
    for segment_json in sess.exec(
        select(DBProjectItem.segment_json).where(
            DBProjectItem.project_id == project.id,
            DBProjectItem.item_type == "segment",
        )
    ).all():
        if not segment_json:
            continue
        try:
            days.add(_day_key((json.loads(segment_json) or {}).get("date")))
        except (ValueError, TypeError, AttributeError):
            # A blob that isn't a JSON object can't name a day. Skipping it
            # pins nothing extra and keeps one malformed row from 500-ing the
            # check, which the client reads as "can't prune at all".
            # Mirrors src/billing/trip_days.py:project_day_bounds.
            continue
    days.discard("")
    return days


@router.get("/{trip_id}/content-days", summary="Days holding content for any member")
def get_project_content_days(
    trip_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """``{"days": ["YYYY-MM-DD", ...]}`` — every day this trip holds content on
    for *any* member: activities, memories, journal entries, encounters and
    dated segments (issue #372).

    A client cannot answer this for itself. Journal entries are per-user, so
    every item list the API serves hides other members' ones (see
    ``journal_visible_positions``); a day whose only content is another
    member's journal therefore looks empty to the caller. The settings screen
    needs the unfiltered answer before it prunes the days past a new trip end
    date, or it deletes the *shared* day-meta of a day that still renders for
    the member who owns that journal.

    Deliberately not filtered by caller — that is the whole point — and it
    leaks nothing beyond the dates themselves: no journal text, no author, not
    even a count.

    Editor tier, not viewer: a journal-only day is precisely the day a member
    does *not* see in their own trip view, so answering for every member does
    disclose that *somebody* wrote something that day. Only the day-meta prune
    consumes this, and that write is editor-gated already, so nothing is lost
    by matching it.
    """
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, user_info_id, trip_id, min_role="editor")
        return {"days": sorted(_content_day_keys(sess, row))}


@router.get("/{trip_id}/stats", summary="Get project statistics")
def get_project_stats(
    trip_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
    tags: Optional[List[str]] = Query(default=None),
):
    """Return project statistics, optionally filtered to days with matching tags."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, user_info_id, trip_id)
        project_id = row.id

        if tags:
            # Tag-filtered request: compute on-demand (bypass cache)
            project = _repo.get_project(sess, project_id)
            if project is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
            return _compute_stats(project, tag_filter=tags)

        # Unfiltered: use cached stats
        if row.stats_json is None:
            _repo.compute_and_cache_stats(sess, project_id)
            row = resolve_trip(sess, user_info_id, trip_id)
        stats = json.loads(row.stats_json or "{}")

        # Always derive tag_options live from day_meta_json so they are never
        # stale (cached stats pre-date the tag-save fix and stored [] here).
        stats["tag_options"] = tag_options_with_untagged(
            dm.get("tags") for dm in _parse_day_meta_json(row.day_meta_json)[0].values()
        )
    return stats


class ProjectUpdateRequest(BaseModel):
    new_name: Optional[str] = None
    trip_start: Optional[str] = None  # "YYYY-MM-DD" or None to clear
    trip_end: Optional[str] = None    # "YYYY-MM-DD" or None to clear


@router.put("/{trip_id}", response_model=ProjectUpdatedOut, summary="Update project name or dates")
def update_project(
    trip_id: str,
    body: ProjectUpdateRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, user_info_id, trip_id, min_role="editor")
        owner_id = row.user_info_id
        name = row.name

        # Rename if requested — co-owner+; editors may still update trip dates
        if body.new_name is not None:
            require_role(sess, row, user_info_id, "co-owner")
            new_name = body.new_name.strip()
            if not new_name:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Name cannot be empty")
            if new_name != name and _repo.name_taken(sess, owner_id, new_name):
                raise _name_taken(new_name)
            row.name = new_name
            try:
                # Flushed here, not at the commit below, so that a name taken
                # by a concurrent request after the check above (issue #467)
                # fails on this statement alone, before anything else is
                # written.
                sess.flush()
            except IntegrityError as exc:
                sess.rollback()
                if not _is_name_clash(exc):
                    raise
                raise _name_taken(new_name) from None

        # Plan limit on trip length (issue #121). Checked before the dates are
        # applied: declaring a range wider than the plan allows is refused, and
        # clearing a date can only ever shrink the span, so it is always fine.
        widening = [
            body.trip_start if 'trip_start' in body.model_fields_set else None,
            body.trip_end if 'trip_end' in body.model_fields_set else None,
        ]
        ensure_trip_days_quota(sess, row.id, owner_id, *widening)

        # Update trip_start if key is present in body (None = clear)
        if 'trip_start' in body.model_fields_set:
            row.trip_start = body.trip_start or None

        # Update trip_end if key is present in body (None = clear)
        if 'trip_end' in body.model_fields_set:
            row.trip_end = body.trip_end or None

        project_id = row.id
        bump_lock_version(sess, project_id)
        sess.add(row)
        sess.commit()
        result_trip_id = row.public_id
        result_name = row.name
        result_trip_start = row.trip_start
        # Read inside the session, used after it: the share module caches the
        # project object per token, and that copy carries the old name.
        share_tokens = [t for t in (row.share_token, row.share_token_no_memories) if t]
    # Cache entries are keyed by the trip's row id (#681, D7), which a rename
    # keeps: one bust covers the payloads that carry the name.
    bust_project_cache(project_id)
    # Every committed change, not only a rename: the share module's per-token
    # caches hold the old name, dates and lock_version for up to 60 s, and the
    # link's preview (#712) is drawn and versioned from them.
    from api.share import invalidate_share_cache
    for token in share_tokens:
        invalidate_share_cache(token)
    return {"trip_id": result_trip_id, "name": result_name, "trip_start": result_trip_start}


class DayMetaPatchRequest(BaseModel):
    # The days to set, each replacing that day's stored entry whole. Keys are
    # not validated: the whole-map PUT never validated them either.
    days: Dict[str, Dict[str, Any]] = {}
    # The days to remove. Removing a day that is not stored is a no-op.
    delete: List[str] = []
    sleeping_options: Optional[List[str]] = None
    sleeping_option_groups: Optional[Dict[str, str]] = None  # name → "Outdoors"|"Indoors"|"Other"
    counters: Optional[List[Dict[str, Any]]] = None  # [{name, start}]


def _stored_day_meta(existing_json: str | None) -> dict:
    """The stored day-meta map, or ``{}`` for anything that is not one.

    ``day_meta_json`` is expected to hold a JSON object, but a hand-edited row,
    a bad migration or an older bug can leave ``"null"``, a list, or a broken
    blob there. Reading it with a bare ``json.loads(...).items()`` turns that
    into a 500 on every settings save for that trip, which the client reads as
    "cannot save at all" — and, since #387, also as "cannot prune days". An
    unreadable map means nothing to preserve and nothing to protect, so the
    write proceeds on the caller's data rather than failing outright.
    """
    if not existing_json:
        return {}
    try:
        parsed = json.loads(existing_json)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _day_meta_has_content(meta) -> bool:
    """True when a day-meta entry holds anything a user would miss.

    Not just ``bool(meta)``: ``_fill_day_gaps`` (src/project/repo_core.py)
    writes ``{"difficulty": None, "sleeping": None, ..., "counters": []}`` for
    every gap day, which is a truthy dict carrying nothing at all. Treating
    those as "something to lose" would pin empty days in place (issue #387
    review).
    """
    if not isinstance(meta, dict):
        # A corrupt entry is not something a user would miss, and protecting it
        # would pin an unreadable day in place permanently.
        return False
    return any(value not in (None, "", [], {}) for value in meta.values())


def _keep_days_the_caller_cannot_see(
    sess, project, incoming: dict, existing_json: str | None, caller_id: int
) -> dict:
    """Put back any non-empty day-meta entry the caller dropped for a day whose
    content they cannot see (issue #387).

    *incoming* is the whole map after the write, so "the user cleared this
    day's notes" and "the trip-end prune dropped a day it should not have"
    arrive as the same thing: a key that is simply absent (a day in
    ``PATCH /day-meta``'s ``delete``). Client-side, #372 settled
    which days may go — but only a current client asks. A stale build, another
    client, or a future bug computing the pruned map wrongly would still wipe
    the *shared* notes of a day that only another member's journal keeps on
    screen, and the owner of that journal would watch a day's notes vanish.

    The narrow rule that separates the two cases without blocking real edits:
    refuse the drop only when the caller demonstrably could not have known what
    they were dropping — the day has content, none of it visible to them, and
    there was something to lose. Clearing a day you can see still works, an
    empty entry still goes, and a day with no content at all still prunes.
    """
    dropped = {
        key: meta for key, meta in _stored_day_meta(existing_json).items()
        if key not in incoming and _day_meta_has_content(meta)
    }
    if not dropped:
        return incoming
    # Only pay for the scan when something non-empty is actually being removed.
    invisible = (
        _content_day_keys(sess, project)
        - _content_day_keys(sess, project, visible_to=caller_id)
    )
    protected = invisible.intersection(dropped)
    if not protected:
        return incoming
    return {**incoming, **{key: dropped[key] for key in protected}}


def _merge_day_meta_preserve_counters(incoming: dict, existing_json: str | None) -> dict:
    """Return incoming day_meta with existing per-day counter values preserved.

    If a day in the stored row has counters but the incoming dict for that day
    omits the "counters" key entirely, the stored counters are copied across.
    Sending "counters": {} explicitly clears them (caller's intent wins).

    This protects against a Flutter app saving settings from a session that
    started before an enrichment script added counter values.
    """
    merged = dict(incoming)
    for date_key, existing_day in _stored_day_meta(existing_json).items():
        if not isinstance(existing_day, dict):
            continue
        existing_counters = existing_day.get("counters")
        if existing_counters:
            incoming_day = merged.get(date_key)
            if incoming_day is not None and "counters" not in incoming_day:
                incoming_day["counters"] = existing_counters
    return merged


def _same(a, b) -> bool:
    """Equal as JSON: in Python 1 == True == 1.0, and each is a different
    value to store."""
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _check_written_day_notes(incoming: dict, existing_json: str | None) -> None:
    """Refuse a day note of a type the trip-file import does not read, or the
    trip could not be exported and imported back (issue #462).

    Only what this save writes is judged: the client sends every day back on
    each save, and a field it leaves as stored (a day saved before notes were
    typed may hold anything) must not make every save of the trip a 422.
    """
    stored = _stored_day_meta(existing_json)
    written = {}
    for day, fields in incoming.items():
        before = stored.get(day)
        before = before if isinstance(before, dict) else {}
        written[day] = {k: v for k, v in fields.items()
                        if not (k in before and _same(before[k], v))}
    fault = day_meta_fault(written)
    if fault is not None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                            detail=f"These day notes cannot be stored: {fault}.")


def _served_day_meta(day_meta: dict) -> dict:
    """*day_meta* as ``/meta`` serves it: the same fields, the same nulls
    dropped, counters in their list form.

    Built through the loader's ``DayMeta`` reading (``_row_to_project``) and
    ``ProjectIO.to_dict``, so a client adopting the PATCH response holds exactly
    what its next ``/meta`` would give it.
    """
    project = Project(name="", day_meta={
        dk: DayMeta(
            difficulty=v.get("difficulty"),
            sleeping=v.get("sleeping"),
            weather=v.get("weather"),
            journal=v.get("journal"),
            tags=v.get("tags"),
            counters=day_counters_from_json(v.get("counters")),
        )
        for dk, v in day_meta.items()
    })
    return ProjectIO.to_dict(project)["day_meta"]


@router.patch("/{trip_id}/day-meta", summary="Set or delete individual days' metadata")
def patch_day_meta(
    trip_id: str,
    body: DayMetaPatchRequest,
    background_tasks: BackgroundTasks,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Merge day metadata per day (issue #397) and return the merged map.

    Each day in ``days`` replaces that day, keeping its stored counters when
    the entry omits ``counters``. Each day in ``delete`` is removed, unless
    #387's guard keeps it. Every other day is left as stored, so two devices
    editing different days both land; the same day edited twice is
    last-writer-wins.

    The read-merge-write runs under the ``lock_version`` compare-and-set and
    is retried on a fresh read when another writer committed in between, as
    ``save_project_with_retry`` does for structural saves. A merge on a stale
    read would otherwise write that writer's days back to what they were.
    """
    overlap = set(body.days).intersection(body.delete)
    if overlap:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"A day cannot be both set and deleted: {', '.join(sorted(overlap))}.",
        )
    user_info_id = int(current_user["sub"])
    delete = set(body.delete)
    for attempt in range(DEFAULT_ATTEMPTS):
        with get_session() as sess:
            row = resolve_trip(sess, user_info_id, trip_id, min_role="editor")
            project_id = row.id
            expected = row.lock_version
            stored_json = row.day_meta_json
            # A fresh copy per attempt: the counter merge writes the stored
            # counters into the day dicts, and a retry must judge the request
            # as sent, not as a lost attempt left it.
            days = {day: dict(fields) for day, fields in body.days.items()}
            _check_written_day_notes(days, stored_json)
            # The readable days only, as /meta and save_project read them: an
            # unreadable entry goes on the first write, as it did with the PUT.
            whole = {
                day: fields
                for day, fields in _parse_day_meta_json(stored_json)[0].items()
                if day not in delete
            }
            whole.update(days)
            # The guard sees exactly the deleted days as dropped.
            merged = _merge_day_meta_preserve_counters(
                _keep_days_the_caller_cannot_see(
                    sess, row, whole, stored_json, user_info_id
                ),
                stored_json,
            )
            # No query from here to the compare-and-set: one would autoflush
            # this write ahead of it, holding the write lock for longer.
            row.day_meta_json = json.dumps(merged)
            if body.sleeping_options:  # ignore empty list — never wipe sleeping options
                groups = body.sleeping_option_groups or {}
                row.sleeping_options_json = json.dumps([
                    {"name": n, "group": groups.get(n, DEFAULT_SLEEPING_GROUPS.get(n, 'Other'))}
                    for n in body.sleeping_options
                ])
            if body.counters is not None:
                row.counters_json = json.dumps([
                    {"name": c["name"], "start": float(c.get("start", 0))}
                    for c in body.counters
                ])
            row.updated_at = time.time()
            try:
                # Same transaction as the column writes: a lost compare-and-set
                # rolls them back with it.
                check_and_bump_lock_version(sess, row.id, expected)
            except StaleWriteError:
                if attempt == DEFAULT_ATTEMPTS - 1:
                    _log.warning("patch_day_meta gave up on trip_id=%r after %d attempts",
                                 trip_id, DEFAULT_ATTEMPTS)
                    raise
            else:
                sess.add(row)
                sess.commit()
                break
        time.sleep(_backoff(attempt))
    bust_project_cache(project_id)
    queue_stats_refresh(background_tasks, project_id)
    return {"day_meta": _served_day_meta(merged)}


@router.put("/{trip_id}/day-meta", summary="Retired: answers 426 Upgrade Required")
def update_day_meta(
    trip_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """The whole-map write, retired for ``PATCH /day-meta`` (issue #397).

    A build that still sends this holds a map that may be stale, and no check
    here can tell a stale day from an intended edit, so honouring it could
    revert a day another device changed. It writes nothing.
    """
    raise HTTPException(
        status_code=status.HTTP_426_UPGRADE_REQUIRED,
        detail="This version of the app can no longer save day notes. Please update the app.",
    )


# ── Sync-meta (auto-sync config per project) ─────────────────────────────────

def _get_sync_meta(sess, project_id: int) -> DBProjectSyncMeta:
    """Return the sync-meta row for a project, creating a default if absent."""
    row = sess.get(DBProjectSyncMeta, project_id)
    if row is None:
        row = DBProjectSyncMeta(project_id=project_id)
    return row


@router.get("/{trip_id}/sync-meta", response_model=SyncMetaOut, summary="Get sync configuration")
def get_sync_meta(
    trip_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> dict:
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        proj = resolve_trip(sess, user_info_id, trip_id)
        meta = _get_sync_meta(sess, proj.id)
    return {
        "auto_sync_enabled": meta.auto_sync_enabled,
        "linked_ps_trip_id": meta.linked_ps_trip_id,
        "last_strava_sync_at": meta.last_strava_sync_at,
        "last_ps_sync_at": meta.last_ps_sync_at,
    }


class TrackStyleUpdateRequest(BaseModel):
    track_color: Optional[str] = None           # "#RRGGBB" hex
    track_secondary_color: Optional[str] = None  # "#RRGGBB" hex; null = auto-derive
    track_width: Optional[float] = None
    alternating_track_colors: Optional[bool] = None
    elevation_chart_color: Optional[str] = None  # "#RRGGBB" hex; null = use default
    elevation_chart_show_line: Optional[bool] = None
    color_by_type: Optional[bool] = None
    # Keyed by activity bucket ("ride"/"run"/"hike"/"other") or segment type
    # ("flight"/"train"/"bus"/"boat"); each value e.g. {"color": "#RRGGBB",
    # "style": "solid"|"dashed"|"dotted"}.
    type_styles: Optional[Dict[str, Dict[str, Any]]] = None


@router.put("/{trip_id}/track-style", status_code=status.HTTP_204_NO_CONTENT,
            summary="Update track style")
def update_track_style(
    trip_id: str,
    body: TrackStyleUpdateRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> None:
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, user_info_id, trip_id, min_role="editor")
        if body.track_color is not None:
            row.track_color = body.track_color
        if 'track_secondary_color' in body.model_fields_set:
            row.track_secondary_color = body.track_secondary_color
        if body.track_width is not None:
            row.track_width = body.track_width
        if body.alternating_track_colors is not None:
            row.alternating_track_colors = body.alternating_track_colors
        if 'elevation_chart_color' in body.model_fields_set:
            row.elevation_chart_color = body.elevation_chart_color
        if body.elevation_chart_show_line is not None:
            row.elevation_chart_show_line = body.elevation_chart_show_line
        if body.color_by_type is not None:
            row.color_by_type = body.color_by_type
        if body.type_styles is not None:
            row.type_styles_json = json.dumps(body.type_styles)
        row.updated_at = time.time()
        project_id = row.id
        bump_lock_version(sess, project_id)
        sess.add(row)
        sess.commit()
    bust_project_cache(project_id)


class LanguagesUpdateRequest(BaseModel):
    languages: List[str]  # ISO 639-1 codes, e.g. ["fr", "de"]


@router.put("/{trip_id}/languages", status_code=status.HTTP_204_NO_CONTENT,
            summary="Update translation languages")
def update_languages(
    trip_id: str,
    body: LanguagesUpdateRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> None:
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, user_info_id, trip_id, min_role="editor")
        row.languages_json = json.dumps(body.languages)
        row.updated_at = time.time()
        project_id = row.id
        bump_lock_version(sess, project_id)
        sess.add(row)
        sess.commit()
    bust_project_cache(project_id)


class SyncMetaUpdateRequest(BaseModel):
    auto_sync_enabled: Optional[bool] = None
    linked_ps_trip_id: Optional[int] = None
    last_strava_sync_at: Optional[float] = None
    last_ps_sync_at: Optional[float] = None


@router.put("/{trip_id}/sync-meta", response_model=SyncMetaOut, summary="Update sync configuration")
def update_sync_meta(
    trip_id: str,
    body: SyncMetaUpdateRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> dict:
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        proj = resolve_trip(sess, user_info_id, trip_id, min_role="editor")
        meta = _get_sync_meta(sess, proj.id)
        if meta.project_id != proj.id:
            meta.project_id = proj.id
        if body.auto_sync_enabled is not None:
            meta.auto_sync_enabled = body.auto_sync_enabled
        if 'linked_ps_trip_id' in body.model_fields_set:
            meta.linked_ps_trip_id = body.linked_ps_trip_id
        if body.last_strava_sync_at is not None:
            meta.last_strava_sync_at = body.last_strava_sync_at
        if body.last_ps_sync_at is not None:
            meta.last_ps_sync_at = body.last_ps_sync_at
        sess.add(meta)
        sess.commit()
        # Read attributes BEFORE the session closes. After commit the instance is
        # expired (expire_on_commit=True), so touching meta.* outside the `with`
        # block raises DetachedInstanceError.
        result = {
            "auto_sync_enabled": meta.auto_sync_enabled,
            "linked_ps_trip_id": meta.linked_ps_trip_id,
            "last_strava_sync_at": meta.last_strava_sync_at,
            "last_ps_sync_at": meta.last_ps_sync_at,
        }
    return result


@router.get("/{trip_id}/sync/check", summary="Check for new activities to sync")
def sync_check(
    trip_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> dict:
    """Return new Strava activities and Polarsteps steps not yet in this project."""
    user_info_id = int(current_user["sub"])

    with get_session() as sess:
        proj = resolve_trip(sess, user_info_id, trip_id)
        meta = _get_sync_meta(sess, proj.id)

        if not meta.auto_sync_enabled:
            return {"strava": [], "polarsteps": []}

        # ── Strava ────────────────────────────────────────────────────────────
        strava_results: List[Dict[str, Any]] = []
        strava_token = sess.exec(
            select(StravaToken).where(StravaToken.user_info_id == user_info_id)
        ).first()

        if strava_token and strava_token.access_token:
            from api.strava import _load_cache, _strava_client_for_token, _fetch_all_strava, _save_cache

            raw_list: Optional[List[Dict[str, Any]]] = None
            cache_data = _load_cache(user_info_id)
            if cache_data is not None:
                raw_list = cache_data["activities"]
            else:
                try:
                    client = _strava_client_for_token(strava_token)
                    raw_list = _fetch_all_strava(client)
                    _save_cache(user_info_id, raw_list)
                except Exception:
                    raw_list = []

            if raw_list:
                # Parse + filter by last_strava_sync_at and trip date range
                cutoff = meta.last_strava_sync_at or 0.0
                trip_start_date = (
                    datetime.strptime(proj.trip_start, "%Y-%m-%d").date()
                    if proj.trip_start else None
                )
                trip_end_date = (
                    datetime.strptime(proj.trip_end, "%Y-%m-%d").date()
                    if proj.trip_end else None
                )
                # Strava ids the trip already holds a row for: a row id is
                # not a Strava id (#592, plan Decision 2).
                in_project_strava_ids = set(
                    _repo.trip_activity_ids_by_strava_id(sess, proj.id))

                for act in parse_activities_or_log(raw_list, "projects_unimported"):
                    if act.strava_id in in_project_strava_ids:
                        continue
                    act_ts = act.start_date.timestamp() if act.start_date else 0.0
                    if act_ts <= cutoff:
                        continue
                    act_date = act.start_date.date() if act.start_date else None
                    if act_date is None:
                        continue
                    if trip_start_date and act_date < trip_start_date:
                        continue
                    if trip_end_date and act_date > trip_end_date:
                        continue
                    d = act.to_strava_dict()
                    d["in_project"] = False
                    strava_results.append(d)

        # ── Polarsteps ────────────────────────────────────────────────────────
        ps_results: List[Dict[str, Any]] = []
        ps_token = sess.exec(
            select(PolarstepsToken).where(PolarstepsToken.user_info_id == user_info_id)
        ).first()

        if ps_token and meta.linked_ps_trip_id:
            try:
                from datetime import datetime as _dt
                ps_client = PolarstepsClient(ps_token.remember_token)
                raw_steps = ps_client.get_trip_steps(meta.linked_ps_trip_id)
                cutoff = meta.last_ps_sync_at or 0.0
                for raw_step in raw_steps:
                    ct = raw_step.get("creation_time")
                    try:
                        step_ts = _dt.fromisoformat(ct).timestamp() if isinstance(ct, str) else float(ct or 0)
                    except (ValueError, TypeError):
                        step_ts = 0.0
                    if step_ts <= cutoff:
                        continue
                    ps_results.append(format_step(raw_step))
            except Exception:
                pass  # PS errors are non-fatal

    return {"strava": strava_results, "polarsteps": ps_results}


def _remove_photo_folder(data_dir: str, owner_id: int, folder_name: str, content_id: Any) -> None:
    """Remove ``users/<owner_id>/<folder_name>/<content_id>/`` and uncount its
    photos, for a memory or journal entry whose row is already deleted.

    Every photo on disk there goes, not a list read earlier: a placement that
    lost the race has written and counted its files. Anything else in the
    folder (a share copy, a temp file) goes uncounted, as when one memory is
    deleted. Only a folder that is exactly that path on disk is touched: an id
    that is not a positive integer, or a folder that is a link or resolves
    anywhere else, is refused.
    """
    if isinstance(content_id, bool) or not isinstance(content_id, int) or content_id <= 0:
        _log.warning("refused to remove %s folder %r of user %s", folder_name, content_id, owner_id)
        return
    folder = photo_folder(data_dir, owner_id, folder_name, content_id)
    if not folder.exists() and not folder.is_symlink():
        return
    expected = photo_folder(Path(data_dir).resolve(), owner_id, folder_name, content_id)
    if (folder.is_symlink() or not folder.is_dir() or folder.resolve() != expected
            or not _inside_user_dir(owner_id, [folder])):
        _log.warning("refused to remove %s: not user %s's own %s folder",
                     folder, owner_id, folder_name)
        return
    names = {p.stem.removesuffix("_thumb") for p in folder.glob("*.jpg")}
    unlink_and_record(owner_id, photo_files(folder, names))
    shutil.rmtree(folder)


def _remove_trip_photo_files(project_id: int, owner_id: int,
                             memory_ids: List[int], journal_ids: List[int]) -> None:
    """After a trip's deletion is committed: remove its memory and journal
    photo folders from the owner's tree, where every one of them is stored
    (#726), and give the bytes back to the owner.

    Each folder under its entry's photo lock, so a photo writer that holds it
    finishes first (and finds its row gone) and its files are never counted
    back twice. The lock is taken only here, never while a database write is
    open: every photo writer takes the lock first and the database second.
    A failure is logged and leaves the trip deleted; the nightly reconcile
    settles the counter.
    """
    import api.journal as journal_module
    import api.memories as memories_module

    for kind, folder_name, data_dir, ids in (
        ("memory", "memories", memories_module._DATA_DIR, memory_ids),
        ("journal", "journal", journal_module._DATA_DIR, journal_ids),
    ):
        for content_id in ids:
            try:
                with photo_lock(kind, content_id):
                    _remove_photo_folder(data_dir, owner_id, folder_name, content_id)
            except Exception as exc:
                _log.warning("deleted trip %s: removing the photos of %s %s failed (%s)",
                             project_id, kind, content_id, type(exc).__name__)


@router.delete("/{trip_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a project")
def delete_project(
    trip_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, user_info_id, trip_id, min_role="owner")
        project_id = row.id
        owner_id = row.user_info_id
        # Take the database's write lock before reading which memories and
        # journal entries go: one created after this read would otherwise go
        # with the trip and leave its folder behind.
        bump_lock_version(sess, project_id)
        memory_ids = list(sess.exec(
            select(DBMemory.id).where(DBMemory.project_id == project_id)).all())
        journal_ids = list(sess.exec(
            select(DBJournalEntry.id).where(DBJournalEntry.project_id == project_id)).all())
        # Read before the row goes: the share module caches the trip per token
        # for up to 60s, and those entries are dropped after the commit.
        share_tokens = [t for t in (row.share_token, row.share_token_no_memories) if t]
        # The trip's activity rows go with it, whatever they came from and
        # whoever added them: a row belongs to the one trip holding it (#592,
        # plan Decision 9). With them, their prepared geometry and any split
        # ancestor only they still name.
        held = sess.exec(select(DBProjectItem.activity_id).where(
            DBProjectItem.project_id == project_id,
            DBProjectItem.activity_id.is_not(None),
        )).all()
        found = _repo.delete_project(sess, project_id)
        renamed_ids = []
        if found:
            renamed_ids = _repo.delete_unreferenced_activities(sess, held)
            # Its background photo fetches' records (#716).
            sess.execute(sa_delete(DBPhotoFetch).where(DBPhotoFetch.project_id == project_id))
            sess.commit()
    bust_project_cache(project_id)
    if found:
        # A deleted trip's share link answers 404 at once, not after the
        # share cache expires. Mirrors the rename path above.
        from api.share import invalidate_share_cache
        from src.tile_renderer import invalidate_tile_cache
        for token in share_tokens:
            invalidate_share_cache(token)
        # Then its tiles (#735), as a revoke does (_evict_revoked): a failure
        # is logged and the deletion stands.
        for token in share_tokens:
            try:
                invalidate_tile_cache(token)
            except Exception as exc:
                # The type only: an OSError's text carries the tile path, token and all.
                _log.warning("delete trip: clearing a share link's tiles failed (%s)",
                             type(exc).__name__)
        # Its photos, now that no row names them.
        _remove_trip_photo_files(project_id, owner_id, memory_ids, journal_ids)
    # Another trip holding the surviving pieces shows them renumbered.
    for other_id in renamed_ids:
        bust_project_cache(other_id)
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
