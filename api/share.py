"""Public share endpoints — no authentication required.

Routes:
    GET /api/share/{token}                                     — project details for a shared link
    GET /api/share/{token}/meta                                — lightweight details (no elevation/polylines)
    GET /api/share/{token}/geo                                 — GeoJSON for a shared project
    GET /api/share/{token}/geo/simplified                      — GeoJSON simplified to a zoom (and bbox)
    GET /api/share/{token}/stats                               — project statistics (no auth required)
    GET /api/share/{token}/preview.png                         — link preview image (no visit)
    GET /api/share/{token}/tiles/{z}/{x}/{y}.png               — raster track tile (cached)
    GET /api/share/{token}/photos/{memory_id}/{uuid}/thumb     — memory photo thumbnail (no auth)
    GET /api/share/{token}/photos/{memory_id}/{uuid}           — memory photo full-res (no auth)

Both the full-project token and the no-memories token are accepted by every
endpoint.  Visit events are recorded in DBShareVisit for the project owner.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import threading
from pathlib import Path
from typing import Annotated, Any, Dict, List, Optional


class _TTLCache:
    """Minimal thread-safe in-process TTL cache — no external dependencies."""

    def __init__(self, ttl: float = 60.0) -> None:
        self._ttl = ttl
        self._data: dict = {}
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            entry = self._data.get(key)
        if entry is None:
            return None
        value, exp = entry
        if time.monotonic() > exp:
            with self._lock:
                self._data.pop(key, None)
            return None
        return value

    def set(self, key, value) -> None:
        with self._lock:
            self._data[key] = (value, time.monotonic() + self._ttl)

    def delete(self, key) -> None:
        with self._lock:
            self._data.pop(key, None)


# Keyed by share token.  TTL is intentionally short so edits propagate quickly.
_project_cache: _TTLCache = _TTLCache(ttl=60.0)       # full project object
_project_meta_cache: _TTLCache = _TTLCache(ttl=60.0)  # lightweight project object (no polyline/elevation)
_details_cache: _TTLCache = _TTLCache(ttl=60.0)        # serialised full-details dict
_meta_cache: _TTLCache = _TTLCache(ttl=60.0)           # serialised stripped-details dict


# Token -> monotonic time of its last invalidation, kept as long as a cache
# entry lives. A request that loaded the trip before the invalidation must not
# store it after (#681, U3R2-2): a deleted trip's link would answer for up to
# 60 s. One lock covers recording and the guarded set, so either the set comes
# first (and the invalidation evicts it) or it sees the record.
_INVALIDATED_FOR = 60.0
_invalidated: Dict[str, float] = {}
_invalidated_lock = threading.Lock()


def invalidate_share_cache(token: str) -> None:
    """Evict all cached entries for *token*. Call after any project mutation."""
    with _invalidated_lock:
        now = time.monotonic()
        for old in [t for t, at in _invalidated.items() if now - at > _INVALIDATED_FOR]:
            del _invalidated[old]
        _invalidated[token] = now
        _project_cache.delete(token)
        _project_meta_cache.delete(token)
        _details_cache.delete(token)
        _meta_cache.delete(token)


def _set_unless_invalidated(cache: "_TTLCache", token: str, result, started: float) -> None:
    """Cache *result* under *token* unless the token was invalidated after
    *started*, the time its load began: the loaded trip may be stale or gone."""
    with _invalidated_lock:
        at = _invalidated.get(token)
        if at is None or at < started:
            cache.set(token, result)
            return
    _log.warning("share cache filled after invalidation: token %s... project_id %s, not cached",
                 token[:6], result[2])

from models.db import get_session
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from sqlmodel import select

from api.deps import get_optional_current_user
from api.members import public_name
from api.geo import _build_full_geo_features, project_cache_stamp, serve_simplified_geo
from models.project_db import (
    DBMemory, DBMemoryComment, DBMemoryLike, DBProject, DBShareMemoryContent, DBShareVisit,
)
from models.user import UserInfo
from src.project.repo_core import _compute_low_res_geo, _parse_day_meta_json
from src.utils.encryption_check import is_encrypted_envelope

_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
from src.models.project import tag_options_with_untagged
from src.project.project_repo import ProjectRepo, _compute_stats
from src import share_preview
from src.tile_renderer import get_cached_tile, get_or_build_features, get_or_create_tile
from src.utils.encryption_check import is_encrypted_envelope
from src.utils.photo_privacy import strip_jpeg_metadata_segments

from src.utils.photo_paths import photo_file, photo_folder
from src.utils.logging import get_logger

_log = get_logger(__name__)

router = APIRouter(prefix="/api/share", tags=["share"])

_repo = ProjectRepo()


def _get_project_and_type(token: str):
    """Look up a project by either share token.

    Returns (project, token_type, project_id, owner_user_info_id).
    token_type is "full" or "no_memories".  Raises 404 if neither matches.
    Result is cached for 60 s to avoid repeated DB + repo work on the same token.
    """
    cached = _project_cache.get(token)
    if cached is not None:
        return cached

    started = time.monotonic()
    with get_session() as sess:
        row = sess.exec(
            select(DBProject).where(DBProject.share_token == token)
        ).first()
        if row is not None:
            token_type = "full"
        else:
            row = sess.exec(
                select(DBProject).where(
                    DBProject.share_token_no_memories == token
                )
            ).first()
            if row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Shared project not found",
                )
            token_type = "no_memories"
        project = _repo.get_project_by_id(sess, row.id)
        project_id = row.id
        owner_user_info_id = row.user_info_id
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Shared project not found",
        )
    result = (project, token_type, project_id, owner_user_info_id)
    _set_unless_invalidated(_project_cache, token, result, started)
    return result


def _get_meta_project_and_type(token: str):
    """Lightweight variant of _get_project_and_type for the /meta endpoint.

    Uses get_project_by_id_meta() which defers summary_polyline and
    elevation_profile_json from the SQL SELECT.  On spinning-disk NAS storage
    this avoids hundreds of SQLite overflow-page reads, dropping cold meta load
    from ~19 s to under 1 s.

    Falls back to the full _project_cache if already warm so we never load the
    project twice when the full endpoint was called first.
    """
    # If the full project is already cached, it has everything meta needs too.
    full = _project_cache.get(token)
    if full is not None:
        return full

    # Check the lightweight meta-project cache.
    cached = _project_meta_cache.get(token)
    if cached is not None:
        return cached

    started = time.monotonic()
    with get_session() as sess:
        row = sess.exec(
            select(DBProject).where(DBProject.share_token == token)
        ).first()
        if row is not None:
            token_type = "full"
        else:
            row = sess.exec(
                select(DBProject).where(
                    DBProject.share_token_no_memories == token
                )
            ).first()
            if row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Shared project not found",
                )
            token_type = "no_memories"
        project = _repo.get_project_by_id_meta(sess, row.id)
        project_id = row.id
        owner_user_info_id = row.user_info_id

    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Shared project not found",
        )
    result = (project, token_type, project_id, owner_user_info_id)
    _set_unless_invalidated(_project_meta_cache, token, result, started)
    return result


def _record_visit(
    project_id: int,
    token_type: str,
    aid: Optional[str],
    current_user: Optional[dict],
) -> None:
    """Upsert a visit record.  Errors are swallowed so they never affect the response."""
    try:
        now = time.time()
        with get_session() as sess:
            if current_user is not None:
                user_info_id = int(current_user["sub"])
                existing = sess.exec(
                    select(DBShareVisit).where(
                        DBShareVisit.project_id == project_id,
                        DBShareVisit.token_type == token_type,
                        DBShareVisit.user_info_id == user_info_id,
                    )
                ).first()
                if existing:
                    existing.last_seen_at = now
                    sess.add(existing)
                else:
                    sess.add(DBShareVisit(
                        project_id=project_id,
                        token_type=token_type,
                        visitor_type="registered",
                        user_info_id=user_info_id,
                        first_seen_at=now,
                        last_seen_at=now,
                    ))
            elif aid:
                existing = sess.exec(
                    select(DBShareVisit).where(
                        DBShareVisit.project_id == project_id,
                        DBShareVisit.token_type == token_type,
                        DBShareVisit.anonymous_id == aid,
                    )
                ).first()
                if existing:
                    existing.last_seen_at = now
                    sess.add(existing)
                else:
                    sess.add(DBShareVisit(
                        project_id=project_id,
                        token_type=token_type,
                        visitor_type="anonymous",
                        anonymous_id=aid,
                        first_seen_at=now,
                        last_seen_at=now,
                    ))
            sess.commit()
    except Exception:
        pass


def _strip_encrypted_memory_fields(
    items: List[Dict[str, Any]],
    share_content: Optional[Dict[int, DBShareMemoryContent]] = None,
) -> None:
    """Never leak raw E2EE ciphertext to an anonymous share viewer.

    Memory items whose `name`/`description` are client-side ciphertext
    envelopes (issue #26) have those fields replaced with None in place —
    otherwise the raw `v1.<b64>.<b64>` envelope would be rendered as if it
    were the actual title/notes (issue #28 Part A).

    `share_content` (issue #28 Part B) maps memory_id -> DBShareMemoryContent
    row. When a stripped field has a matching row, its `share_name_ciphertext`/
    `share_description_ciphertext` is populated alongside the None so a viewer
    holding the share-link's URL-fragment key can still decrypt it — these are
    new keys, distinct from `name`/`description`, so the client can tell
    "share-encrypted, decrypt with the fragment key" apart from anything else.

    Also sets `name_encrypted`/`description_encrypted` booleans whenever a
    field is stripped (regardless of whether share content exists for it) —
    a client-side `null` alone is ambiguous between "genuinely empty" and
    "encrypted", and the anonymous viewer UI needs to tell those apart to
    show an explicit "unavailable" state instead of a blank title/notes.
    """
    share_content = share_content or {}
    for item in items:
        if item.get("item_type") != "memory":
            continue
        mem = item.get("memory")
        if not mem:
            continue
        name_enc = is_encrypted_envelope(mem.get("name"))
        desc_enc = is_encrypted_envelope(mem.get("description"))
        if not (name_enc or desc_enc):
            continue
        content_row = share_content.get(mem.get("id"))
        if name_enc:
            mem["name"] = None
            mem["name_encrypted"] = True
            if content_row is not None and content_row.name_ciphertext:
                mem["share_name_ciphertext"] = content_row.name_ciphertext
        if desc_enc:
            mem["description"] = None
            mem["description_encrypted"] = True
            if content_row is not None and content_row.description_ciphertext:
                mem["share_description_ciphertext"] = content_row.description_ciphertext


def _fetch_share_content(memory_ids: List[int]) -> Dict[int, DBShareMemoryContent]:
    """Load DBShareMemoryContent rows (token_type="full") for these memory ids."""
    if not memory_ids:
        return {}
    with get_session() as sess:
        rows = sess.exec(
            select(DBShareMemoryContent).where(
                DBShareMemoryContent.memory_id.in_(memory_ids),
                DBShareMemoryContent.token_type == "full",
            )
        ).all()
    return {row.memory_id: row for row in rows}


@router.get("/{token}", summary="Get shared project details")
def shared_project(
    token: str,
    aid: Optional[str] = Query(default=None),
    current_user: Annotated[Optional[dict], Depends(get_optional_current_user)] = None,
):
    """Return project details (same shape as GET /api/projects/{name}).

    Memory items are stripped from the response when the no-memories token is used.
    """
    project, token_type, project_id, owner_uid = _get_project_and_type(token)
    _record_visit(project_id, token_type, aid, current_user)
    cached_result = _details_cache.get(token)
    if cached_result is None:
        result = _repo.to_dict(project)
        # Journal entries, encounters and people are always private (third-party
        # PII) — strip from all shared views.
        result.pop("people", None)
        result.pop("groups", None)
        result["items"] = [
            item for item in (result.get("items") or [])
            if item.get("item_type") not in ("journal", "encounter")
        ]
        if token_type == "no_memories":
            result["items"] = [
                item for item in result["items"]
                if item.get("item_type") != "memory"
            ]
        mem_ids = [
            item["memory"]["id"] for item in result["items"]
            if item.get("item_type") == "memory" and item.get("memory")
        ]
        _strip_encrypted_memory_fields(result["items"], _fetch_share_content(mem_ids))
        with get_session() as sess:
            owner = sess.exec(
                select(UserInfo).where(UserInfo.id == owner_uid)
            ).first()
            # Never the owner's address (#507).
            result["owner_name"] = public_name(sess, owner)
        _details_cache.set(token, result)
        cached_result = result
    return cached_result


@router.get("/{token}/meta", summary="Get shared project metadata (lightweight)")
def shared_project_meta(
    token: str,
    aid: Optional[str] = Query(default=None),
    current_user: Annotated[Optional[dict], Depends(get_optional_current_user)] = None,
):
    """Same shape as GET /{token} but with elevation_profile and map.summary_polyline
    absent from each activity.  Uses a lightweight project load that defers those
    two heavy TEXT columns from SQLite, keeping cold-cache response time under 1 s.
    """
    project, token_type, project_id, owner_uid = _get_meta_project_and_type(token)
    _record_visit(project_id, token_type, aid, current_user)

    cached = _meta_cache.get(token)
    if cached is not None:
        return cached

    # Build the response dict.  The lightweight project already has
    # elevation_profile=None and summary_polyline=None on all activities,
    # so to_dict() produces the stripped payload without extra work.
    result = _repo.to_dict(project)
    # Journal entries, encounters and people are always private (third-party PII)
    # — strip from all shared views.
    result.pop("people", None)
    result.pop("groups", None)
    result["items"] = [
        item for item in (result.get("items") or [])
        if item.get("item_type") not in ("journal", "encounter")
    ]
    if token_type == "no_memories":
        result["items"] = [
            item for item in result["items"]
            if item.get("item_type") != "memory"
        ]
    mem_ids = [
        item["memory"]["id"] for item in result["items"]
        if item.get("item_type") == "memory" and item.get("memory")
    ]
    _strip_encrypted_memory_fields(result["items"], _fetch_share_content(mem_ids))
    with get_session() as sess:
        owner = sess.exec(
            select(UserInfo).where(UserInfo.id == owner_uid)
        ).first()
        # Never the owner's address (#507).
        result["owner_name"] = public_name(sess, owner)
    _meta_cache.set(token, result)
    return result


def _build_features(project) -> List[Dict[str, Any]]:
    """Build GeoJSON-style feature dicts for all activities and segments.

    The owner-side builder, unchanged — the two had drifted apart (issue #321).
    This one used a segment's stored ``route_polyline`` for ``rail`` only, so a
    ferry or bus segment whose route had been resolved was drawn along that
    route for the owner and as a straight great-circle arc for anyone holding a
    share link, in the payload *and* in the pre-rendered raster tiles. A share
    link is a view of the same trip, so it has to be built by the same code —
    and now that both go through the zoom-simplified path, they also share the
    prepared-track cache, which one builder per key could not survive.
    """
    return _build_full_geo_features(project, encoded=False)


@router.get("/{token}/geo/low-res", summary="Low-res GeoJSON for shared project")
def shared_project_geo_low_res(token: str):
    """Return low-res GeoJSON for fast initial map render.

    The owner's low-res builder, for the same reason ``_build_features`` is the
    owner's full-res one: this endpoint kept its own rail-only copy of the
    segment rule, so a shared trip's ferry and bus legs flashed as straight
    lines until the full geometry arrived (#380).
    """
    project, _token_type, _project_id, _owner_uid = _get_project_and_type(token)
    return Response(content=_compute_low_res_geo(project),
                    media_type="application/json")


@router.get("/{token}/geo", summary="Full GeoJSON for shared project")
def shared_project_geo(
    token: str,
    aid: Optional[str] = Query(default=None),
    current_user: Annotated[Optional[dict], Depends(get_optional_current_user)] = None,
):
    """Return GeoJSON FeatureCollection for a shared project."""
    project_id, token_type, stamp = _resolve_link(token)
    _record_visit(project_id, token_type, aid, current_user)
    features = _link_features(token, project_id, stamp)
    return {"type": "FeatureCollection", "features": features}


def _resolve_link(token: str):
    """``(project_id, token_type, stamp)`` for a live link; 404 otherwise.

    The token first, through the 60 s cached lookup (the light one: only the
    row id is wanted), then the trip's generation stamp — read before the trip
    is loaded, so a bust that lands during the load wins (#735).
    """
    _project, token_type, project_id, _owner_uid = _get_meta_project_and_type(token)
    return project_id, token_type, project_cache_stamp(project_id)


def _link_alive(token: str) -> bool:
    """Whether *token* is still a live share link, read fresh from the DB.

    Not the 60 s lookups: the tile cache asks this after it has written, so a
    trip or an account deleted, or a link revoked, while it was writing has
    the write removed again — from any process (#735, I1-2). One lookup on
    the two indexed token columns.
    """
    with get_session() as sess:
        return sess.exec(
            select(DBProject.id).where(
                (DBProject.share_token == token)
                | (DBProject.share_token_no_memories == token)
            )
        ).first() is not None


def _link_features(token: str, project_id: int, stamp: str) -> List[Dict[str, Any]]:
    """The link's full-resolution features for *stamp*, built at most once.

    From a fresh read by row id, with the tracks and without the elevation
    profiles — the load of the owner's full-resolution geo route. Not the 60 s
    cached trip object: a build from it would be stamped with the new
    generation and kept (#735, Decision 2).
    """
    def build() -> List[Dict[str, Any]]:
        with get_session() as sess:
            project = _repo.get_project(sess, project_id, include_elevation=False)
        if project is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                                detail="Shared project not found")
        return _build_features(project)

    return get_or_build_features(token, stamp, build, alive=_link_alive)


def _load_shared_project(project_id: int):
    """The shared project's geometry, read fresh from the DB.

    Deliberately not the project :func:`_get_project_and_type` hands back: that
    one is cached for 60 s per token and invalidated from a worker process, so
    in this one it just ages out. What this returns is prepared into a track
    held for 15 minutes — seeding that from a 60-second-stale copy would
    stretch a one-minute staleness window into a quarter-hour one (issue #321).

    Light — the geometry comes from ``activity_geo_prepared`` (issue #369).
    """
    with get_session() as sess:
        return _repo.get_project(sess, project_id, include_heavy=False)


@router.get("/{token}/geo/simplified",
            summary="Zoom-appropriate GeoJSON for a shared project (gzip)")
def shared_project_geo_simplified(
    token: str,
    zoom: float,
    bbox: Optional[str] = Query(default=None),
):
    """The share-link counterpart of ``GET /api/geo/project/simplified``.

    Same answer, same two caches, same keys — the trip's row id — so a
    public viewer and the owner share every entry and one mutation busts
    both. See :func:`api.geo.serve_simplified_geo` for what those layers are.

    Everyone opening a public link used to get the full-resolution geometry:
    1,465,345 coordinates and a 4.5 MB payload on the trip this was measured
    against, about 180 MB of client heap, on the device least likely to have
    room for it. The zoom level of detail (issue #295) had landed for the owner
    path only (issue #321).

    Three things it deliberately does *not* do:

    - it takes no ``aid``. That is the anonymous visitor id, not a filter;
      keying a cache on it would mint an entry per visitor, which is the very
      failure this endpoint exists to avoid;
    - it does not record a visit. ``/{token}/meta`` already does that on every
      shared load, and this route is called again on every zoom-bucket change
      and every pan — a DB write on each would be pure cost;
    - it resolves the token before reading any cache, so a revoked link stops
      working immediately rather than for as long as some level stays warm.
    """
    started = time.perf_counter()
    # First, and before any cache is consulted: no token, no answer.
    # The lightweight variant is enough — only the trip's id is wanted here,
    # and it reuses the full cache when that is already warm.
    _project, _token_type, project_id, _owner_uid = _get_meta_project_and_type(token)
    return serve_simplified_geo(
        project_id, zoom, bbox, lambda: _load_shared_project(project_id),
        started=started)


@router.get("/{token}/stats", summary="Get shared project statistics")
def shared_project_stats(
    token: str,
    tags: Optional[List[str]] = Query(default=None),
) -> dict:
    """Return project statistics for a shared link (no auth required)."""
    project, _token_type, project_id, _owner_uid = _get_project_and_type(token)

    if tags:
        return _compute_stats(project, tag_filter=tags)

    with get_session() as sess:
        row = sess.exec(select(DBProject).where(DBProject.id == project_id)).first()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        if row.stats_json is None:
            _repo.compute_and_cache_stats(sess, project_id)
            row = sess.exec(select(DBProject).where(DBProject.id == project_id)).first()
        stats = json.loads(row.stats_json or "{}")
        stats["tag_options"] = tag_options_with_untagged(
            dm.get("tags") for dm in _parse_day_meta_json(row.day_meta_json)[0].values()
        )
    return stats


@router.get("/{token}/preview.png", summary="Link preview image (PNG)")
# HEAD for robots that probe before fetching; kept out of the schema, where a
# second operation of the same function would duplicate its operation id.
@router.head("/{token}/preview.png", include_in_schema=False)
def shared_project_preview(token: str, v: Optional[str] = Query(default=None)):
    """The 1200×630 card a chat app shows when the link is pasted (#712).

    Drawn by the server without a basemap or any external request, from one
    result of :func:`_get_project_and_type` — name, dates, ``lock_version``
    and geometry all from the same cached trip, so the card is never older
    than the ``v`` it answers. Long caching only under the address that
    describes it: ``v`` equal to :func:`src.share_preview.preview_version`.

    Never a memory (Decision 6), never a visit (Decision 8), never the tiles'
    lock or pre-render, nothing written to disk. A drawing failure is a 404.
    """
    project, _token_type, _project_id, _owner_uid = _get_project_and_type(token)
    name = project.name
    line = share_preview.date_line(project.trip_start, project.trip_end)
    version = share_preview.preview_version(name, line, project.lock_version)
    try:
        png = share_preview.card_for(
            token, project, lambda: _build_features(project),
            share_preview.drawable_name(name), line)
    except Exception:
        _log.warning("share preview: drawing the card failed", exc_info=True)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    cache = "public, max-age=3600" if v == version else "no-cache"
    return Response(png, media_type="image/png", headers={"Cache-Control": cache})


@router.get("/{token}/tiles/{z}/{x}/{y}.png", summary="Raster track tile (PNG)")
async def shared_project_tile(request: Request, token: str, z: int, x: int, y: int):
    """Return a raster tile PNG for the shared project's track layer.

    The token is resolved before the disk is read, so a revoked link, a
    deleted trip or a deleted account is a 404 whatever is on disk. Tiles live
    under the trip's generation stamp (#735), and zoom 0–14 are pre-rendered
    in the background on first access. A tile not on disk is rendered on
    demand, unless the client has already gone (stale requests from a previous
    zoom level are discarded). The lookup, the stamp read, the disk and the
    render all run in the thread pool, never on the event loop.

    ``no-cache`` with an ETag that is a digest of the bytes sent: a cache may
    keep a tile but asks first, and a 304 confirms only these very bytes.
    """
    if not (0 <= z <= 15):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Zoom level must be between 0 and 15",
        )
    if_none_match = request.headers.get("if-none-match")

    def _lookup():
        project_id, _token_type, stamp = _resolve_link(token)
        png = get_cached_tile(token, stamp, z, x, y)
        return project_id, stamp, png, (_tile_etag(png) if png is not None else None)

    project_id, stamp, png, etag = await run_in_threadpool(_lookup)
    if png is None:
        # If the client already zoomed away, skip the expensive work entirely.
        if await request.is_disconnected():
            return Response(b"", status_code=204)

        def _compute():
            features = _link_features(token, project_id, stamp)
            data = get_or_create_tile(token, stamp, features, z, x, y, alive=_link_alive)
            return data, _tile_etag(data)

        png, etag = await run_in_threadpool(_compute)

    headers = {"Cache-Control": "no-cache", "ETag": etag}
    if _etag_matches(if_none_match, etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(png, media_type="image/png", headers=headers)


def _tile_etag(png: bytes) -> str:
    """A strong ETag made of the tile's bytes only (#735, Decision 8)."""
    return f'"{hashlib.blake2b(png, digest_size=16).hexdigest()}"'


def _etag_matches(if_none_match: Optional[str], etag: str) -> bool:
    if not if_none_match:
        return False
    for candidate in if_none_match.split(","):
        candidate = candidate.strip()
        if candidate == "*" or candidate.removeprefix("W/") == etag:
            return True
    return False


def _shared_photo_path(token: str, memory_id: int, photo_uuid: str, thumb: bool):
    """Resolve and validate a photo path via share token. Returns (Path, owner_uid) or raises."""
    project, token_type, project_id, owner_uid = _get_project_and_type(token)
    if token_type == "no_memories":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    with get_session() as sess:
        mem_row = sess.get(DBMemory, memory_id)
        # A link shares one trip: a memory of the owner's other trips is not
        # its to serve.
        if mem_row is None or mem_row.project_id != project_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        photos = json.loads(mem_row.photos_json or "[]")
        if photo_uuid not in photos:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    base = photo_folder(_DATA_DIR, owner_uid, "memories", memory_id)
    path = photo_file(base, photo_uuid, "_thumb" if thumb else "")
    if path is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return path


_PHOTO_CACHE_HEADERS = {"Cache-Control": "public, max-age=86400"}


def _share_copy_response(original: Path) -> FileResponse:
    """The stripped copy of *original*, publicly cacheable; 404 if it cannot
    be made (see :func:`api.memories.stripped_photo_response`)."""
    return _stripped_photo_response(original, _PHOTO_CACHE_HEADERS)


@router.get("/{token}/photos/{memory_id}/{photo_uuid}/thumb", summary="Serve memory photo thumbnail")
def shared_photo_thumb(token: str, memory_id: int, photo_uuid: str):
    """Serve a memory photo thumbnail without requiring user authentication.

    A thumbnail is re-encoded at upload, so it never had EXIF, but a JPEG
    comment does survive that re-encode and thumbnails written before #430
    may carry one: its metadata segments are dropped losslessly on the way
    out. The full-res fallback is the original, which keeps everything, so
    it goes through the same stripped copy as :func:`shared_photo_full`.
    """
    path = _shared_photo_path(token, memory_id, photo_uuid, thumb=True)
    if not path.exists():
        # Fall back to full-res
        full = photo_file(path.parent, photo_uuid)
        if full is not None and full.exists():
            return _share_copy_response(full)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    return Response(strip_jpeg_metadata_segments(path.read_bytes()),
                    media_type="image/jpeg", headers=_PHOTO_CACHE_HEADERS)


@router.get("/{token}/photos/{memory_id}/{photo_uuid}", summary="Serve full-resolution memory photo")
def shared_photo_full(token: str, memory_id: int, photo_uuid: str):
    """Serve a full-resolution memory photo without requiring user authentication.

    Never the owner's file: that keeps its GPS position, capture time and
    camera serials, and a share link is public. What goes out is the
    metadata-free copy, derived on first serve (issue #430).
    """
    path = _shared_photo_path(token, memory_id, photo_uuid, thumb=False)
    if not path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    return _share_copy_response(path)


# ── Share: comments & likes ───────────────────────────────────────────────────

from pydantic import BaseModel as _BaseModel, Field as _Field
from api.memories import (
    _build_comment_tree, _delete_comment_subtree, _utc_now,
    stripped_photo_response as _stripped_photo_response,
    IDOut as _IDOut, CommentOut as _CommentOut,
    LikesOut as _LikesOut, TranslationOut as _TranslationOut,
)
from api.translations import translate_text
from models.project_db import DBMemoryTranslation


def _resolve_shared_memory(token: str, memory_id: int):
    """Validate share token and confirm memory belongs to the shared project.

    Returns (project_id, owner_user_info_id).  Raises 404 on any mismatch.
    """
    _project, token_type, project_id, owner_uid = _get_project_and_type(token)
    if token_type == "no_memories":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    with get_session() as sess:
        mem_row = sess.get(DBMemory, memory_id)
        if mem_row is None or mem_row.project_id != project_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory not found")
    return project_id, owner_uid


@router.get("/{token}/memories/{memory_id}/comments", response_model=list[_CommentOut],
            summary="List comments on a shared memory")
def shared_list_comments(token: str, memory_id: int):
    """Return all comments as a recursive tree. No authentication required."""
    _resolve_shared_memory(token, memory_id)
    with get_session() as sess:
        rows = sess.exec(
            select(DBMemoryComment)
            .where(DBMemoryComment.memory_id == memory_id)
            .order_by(DBMemoryComment.created_at)
        ).all()
        return _build_comment_tree(list(rows))


class _SharedCommentBody(_BaseModel):
    text: str
    parent_comment_id: Optional[int] = None


@router.post("/{token}/memories/{memory_id}/comments", status_code=201,
             response_model=_IDOut, summary="Add a comment to a shared memory")
def shared_add_comment(
    token: str,
    memory_id: int,
    body: _SharedCommentBody,
    current_user: Annotated[Optional[dict], Depends(get_optional_current_user)] = None,
):
    if current_user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    _resolve_shared_memory(token, memory_id)
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        user_row = sess.get(UserInfo, user_info_id)
        # Snapshot shown to everyone on the share page: never the address (#507).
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
        sess.commit()
        return {"id": row.id}


@router.delete("/{token}/memories/{memory_id}/comments/{comment_id}", status_code=204,
               summary="Delete a comment on a shared memory")
def shared_delete_comment(
    token: str,
    memory_id: int,
    comment_id: int,
    current_user: Annotated[Optional[dict], Depends(get_optional_current_user)] = None,
):
    if current_user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    _project_id, owner_uid = _resolve_shared_memory(token, memory_id)
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        comment_row = sess.get(DBMemoryComment, comment_id)
        if comment_row is None or comment_row.memory_id != memory_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Comment not found")
        is_owner = user_info_id == owner_uid
        is_author = comment_row.user_info_id == user_info_id
        if not (is_owner or is_author):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
        _delete_comment_subtree(sess, comment_id)
        sess.commit()


@router.get("/{token}/memories/{memory_id}/likes", response_model=_LikesOut,
            summary="Get likes for a shared memory")
def shared_get_likes(
    token: str,
    memory_id: int,
    current_user: Annotated[Optional[dict], Depends(get_optional_current_user)] = None,
):
    _resolve_shared_memory(token, memory_id)
    user_info_id = int(current_user["sub"]) if current_user else None
    with get_session() as sess:
        like_rows = sess.exec(
            select(DBMemoryLike).where(DBMemoryLike.memory_id == memory_id)
        ).all()
        liked_by_me = any(r.user_info_id == user_info_id for r in like_rows) if user_info_id else False
        return {
            "count": len(like_rows),
            "liked_by_me": liked_by_me,
            "likers": [{"name": r.liker_name, "user_info_id": r.user_info_id} for r in like_rows],
        }


@router.post("/{token}/memories/{memory_id}/like", status_code=204,
             summary="Like a shared memory")
def shared_like_memory(
    token: str,
    memory_id: int,
    current_user: Annotated[Optional[dict], Depends(get_optional_current_user)] = None,
):
    if current_user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    _resolve_shared_memory(token, memory_id)
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        existing = sess.exec(
            select(DBMemoryLike).where(
                DBMemoryLike.memory_id == memory_id,
                DBMemoryLike.user_info_id == user_info_id,
            )
        ).first()
        if existing:
            return
        user_row = sess.get(UserInfo, user_info_id)
        # Snapshot shown to everyone on the share page: never the address (#507).
        liker_name = public_name(sess, user_row)
        sess.add(DBMemoryLike(
            memory_id=memory_id,
            user_info_id=user_info_id,
            liker_name=liker_name,
            created_at=_utc_now(),
        ))
        sess.commit()


@router.delete("/{token}/memories/{memory_id}/like", status_code=204,
               summary="Unlike a shared memory")
def shared_unlike_memory(
    token: str,
    memory_id: int,
    current_user: Annotated[Optional[dict], Depends(get_optional_current_user)] = None,
):
    if current_user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    _resolve_shared_memory(token, memory_id)
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        existing = sess.exec(
            select(DBMemoryLike).where(
                DBMemoryLike.memory_id == memory_id,
                DBMemoryLike.user_info_id == user_info_id,
            )
        ).first()
        if existing:
            sess.delete(existing)
            sess.commit()


# ── Share: translations ───────────────────────────────────────────────────────

@router.get("/{token}/memories/{memory_id}/translations/{lang_code}",
            response_model=_TranslationOut, summary="Get translation for a shared memory")
async def shared_get_translation(token: str, memory_id: int, lang_code: str):
    """Return a cached or freshly generated translation for a shared memory.

    No authentication required — any share-token holder can fetch translations.
    The lang_code must be in the project's configured languages list.
    """
    _project_id, owner_uid = _resolve_shared_memory(token, memory_id)

    with get_session() as sess:
        proj_row = sess.exec(
            select(DBProject).where(DBProject.id == _project_id)
        ).first()
        allowed_langs = json.loads(getattr(proj_row, 'languages_json', None) or "[]")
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

        mem_row = sess.get(DBMemory, memory_id)
        if is_encrypted_envelope(mem_row.name) or is_encrypted_envelope(mem_row.description):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot translate an encrypted memory",
            )

    try:
        translated_name = await translate_text(mem_row.name, lang_code) if mem_row.name else None
        translated_desc = await translate_text(mem_row.description, lang_code) if mem_row.description else None
    except Exception as exc:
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
