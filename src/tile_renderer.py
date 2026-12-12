"""Raster-tile generation for project tracks.

Tiles are rendered with Pillow and cached to disk keyed by share_token and the
trip's generation stamp: `data/tiles/{token}/{generation}/{z}/{x}/{y}.png`.

The stamp is read by the caller before it loads the trip (this module does not
import from api/), so a tile or a feature list is only ever used for the trip
state it was built from (#735).

Lifecycle
---------
* get_or_build_features(token, generation, build) keeps one feature list per
  token, under the stamp it was built for. Another stamp rebuilds it; one build
  runs at a time per token and stamp, concurrent callers wait for it. A fresh
  build schedules a background pre-render of every tile at zoom
  0–_PRERENDER_MAX_ZOOM that intersects a track segment.

* Creating a token's folder for a generation removes its other generation
  folders, so a tile drawn from older routes is never served for the current
  trip.

* refresh_tile_cache(token, generation, build) builds and pre-renders off the
  caller's thread, replacing any queued (not running) job of the token.

* invalidate_tile_cache(token) is a plain clear with no re-render (used when
  a share token is revoked). empty_tile_cache() empties the whole cache at
  API start.

* Write, then check. The writers take an optional ``alive(token)`` from the
  caller, a fresh database read. After they store features, write a tile, or
  finish a zoom level of a pre-render, they ask it; a link that no longer
  resolves has everything removed again, as invalidate_tile_cache does, and
  the writer stops. Deleting a trip or an account, or revoking a link, clears
  the cache after its commit; with the check after the write, one of the two
  always runs last, in whatever process the writer runs (#735, I1-2).
"""
from __future__ import annotations

import concurrent.futures
import io
import itertools
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import mercantile
from PIL import Image, ImageDraw

from src.utils.logging import get_logger

_log = get_logger(__name__)

TILE_SIZE = 512
_CACHE_ROOT = Path(__file__).parent.parent / "data" / "tiles"

# Pre-render tiles up to this zoom on first access / after edits.
# Only tiles that intersect track segments are rendered (not the full bbox).
_PRERENDER_MAX_ZOOM = 14

_TRACK_RGBA = (0, 0, 0, 200)   # black
_SEG_RGBA   = (136, 136, 136, 200)  # gray   — matches client 0xFF888888
_LINE_WIDTH = 6

# ── In-memory feature cache ───────────────────────────────────────────────────
# token → (generation, features). Guarded by _feature_cache_lock, as are the
# two dicts below.
_feature_cache: Dict[str, Tuple[str, List[Dict[str, Any]]]] = {}
_feature_cache_lock = threading.Lock()
# (token, generation) → the build in flight; callers arriving meanwhile wait on it.
_builds: Dict[Tuple[str, str], concurrent.futures.Future] = {}
# token → ticket of the build started last. Only that build stores its result:
# an older one finishing late, or one overtaken by a revoke, is dropped.
_build_ticket: Dict[str, int] = {}
_tickets = itertools.count(1)

# ── Background pre-render pool + pending-job tracker ─────────────────────────
_prerender_pool = concurrent.futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="tile-prerender"
)
# token → the most recently submitted Future; used to cancel queued (not yet
# running) jobs when the project is edited again before rendering completes.
_pending_futures: Dict[str, concurrent.futures.Future] = {}
_pending_lock = threading.Lock()

# Per-token lock serialising the destructive rmtree against the bulk pre-render
# writer for the SAME token. Without it, refreshing a project's tiles
# (shutil.rmtree) raced a still-running pre-render writing tiles into the same
# dir → "OSError: Directory not empty" (ENOTEMPTY) as rmtree's walk hit files
# that appeared mid-delete.
_token_locks: Dict[str, threading.Lock] = {}
_token_locks_guard = threading.Lock()


# The caller's "is this share token still a live link?", a fresh database
# read. None: no check (callers that are not a share link's).
LinkCheck = Optional[Callable[[str], bool]]


def _token_lock(token: str) -> threading.Lock:
    with _token_locks_guard:
        return _token_locks.setdefault(token, threading.Lock())


def _safe_rmtree(d: Path) -> None:
    """Remove a tile dir, tolerating a concurrent writer recreating entries.

    Even with per-token locking, an on-demand single-tile write can briefly race
    a clear; retry a few times, then fall back to ignore_errors so a stray file
    can never crash a background refresh.
    """
    for _ in range(3):
        if not d.exists():
            return
        try:
            shutil.rmtree(d)
            return
        except OSError:
            time.sleep(0.05)
    shutil.rmtree(d, ignore_errors=True)


def _link_gone(token: str, alive: LinkCheck) -> bool:
    """Whether *alive* says the link no longer resolves. A check that fails
    counts as gone: what it guards is a cache, rebuilt on demand."""
    if alive is None:
        return False
    try:
        return not alive(token)
    except Exception as exc:  # noqa: BLE001 — dropping a cache is always safe
        # The type only: the text may carry the token.
        _log.warning("share link check failed (%s); its tiles are dropped",
                     type(exc).__name__)
        return True


# ── Rendering helpers ─────────────────────────────────────────────────────────

def _to_pixel(lon: float, lat: float, bounds: mercantile.Bounds) -> Tuple[float, float]:
    west, south, east, north = bounds.west, bounds.south, bounds.east, bounds.north
    x = (lon - west) / (east - west) * TILE_SIZE
    y = (north - lat) / (north - south) * TILE_SIZE
    return x, y


def _annotate_bboxes(features: List[Dict[str, Any]]) -> None:
    """Add a cached _bbox=(min_lon, min_lat, max_lon, max_lat) to each feature in-place.

    Called once per build so render_tile can skip features that can't intersect a
    given tile with a 4-comparison check instead of iterating all coordinates.
    """
    for feat in features:
        if "_bbox" in feat:
            continue
        coords = (feat.get("geometry") or {}).get("coordinates") or []
        if len(coords) >= 2:
            lons = [float(c[0]) for c in coords]
            lats = [float(c[1]) for c in coords]
            feat["_bbox"] = (min(lons), min(lats), max(lons), max(lats))


def render_tile(features: List[Dict[str, Any]], z: int, x: int, y: int) -> bytes:
    """Render GeoJSON features onto a transparent TILE_SIZE×TILE_SIZE PNG and return bytes."""
    bounds = mercantile.bounds(x, y, z)
    img = Image.new("RGBA", (TILE_SIZE, TILE_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    tb_w, tb_s, tb_e, tb_n = bounds.west, bounds.south, bounds.east, bounds.north
    # Clip window: ±2 tile-widths so line segments entering/leaving the tile are included.
    tw, th = tb_e - tb_w, tb_n - tb_s
    cl_w, cl_e = tb_w - 2 * tw, tb_e + 2 * tw
    cl_s, cl_n = tb_s - 2 * th, tb_n + 2 * th
    # Decimation threshold: skip coords that move less than one pixel on this tile.
    px_lon = tw / TILE_SIZE
    px_lat = th / TILE_SIZE

    for feat in features:
        # Fast feature-level reject: entire feature bbox outside tile.
        bbox = feat.get("_bbox")
        if bbox and (bbox[2] < tb_w or bbox[0] > tb_e or bbox[3] < tb_s or bbox[1] > tb_n):
            continue
        coords: list = (feat.get("geometry") or {}).get("coordinates") or []
        if len(coords) < 2:
            continue
        ftype = (feat.get("properties") or {}).get("type", "activity")
        color = _SEG_RGBA if ftype == "segment" else _TRACK_RGBA

        # Two-pass optimisation:
        #  1. Clip: only process consecutive runs of coordinates within ±2 tile-widths
        #     (critical at high zoom where most coords of a long trip are far outside).
        #  2. Decimate: within each run skip coords that move less than one pixel
        #     (critical at low zoom where GPS points are denser than one pixel each).
        run: list = []
        last_lon = last_lat = None
        prev_near = False
        for i, c in enumerate(coords):
            lon, lat = float(c[0]), float(c[1])
            is_near = cl_w <= lon <= cl_e and cl_s <= lat <= cl_n
            if is_near:
                if not prev_near and i > 0:          # entry context (never decimated)
                    p = coords[i - 1]
                    run.append(p)
                    last_lon, last_lat = float(p[0]), float(p[1])
                if (last_lon is None                  # first point in run
                        or abs(lon - last_lon) >= px_lon
                        or abs(lat - last_lat) >= px_lat):
                    run.append(c)
                    last_lon, last_lat = lon, lat
            elif prev_near:                           # exit context (never decimated)
                run.append(c)
                if len(run) >= 2:
                    draw.line(
                        [_to_pixel(float(p[0]), float(p[1]), bounds) for p in run],
                        fill=color, width=_LINE_WIDTH,
                    )
                run = []
                last_lon = last_lat = None
            prev_near = is_near

        if len(run) >= 2:
            draw.line(
                [_to_pixel(float(p[0]), float(p[1]), bounds) for p in run],
                fill=color, width=_LINE_WIDTH,
            )

    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=1)
    return buf.getvalue()


def _bbox_from_features(
    features: List[Dict[str, Any]],
) -> Optional[Tuple[float, float, float, float]]:
    lons: List[float] = []
    lats: List[float] = []
    for feat in features:
        for c in (feat.get("geometry") or {}).get("coordinates") or []:
            if len(c) >= 2:
                lons.append(float(c[0]))
                lats.append(float(c[1]))
    if not lons:
        return None
    pad = 0.05
    return min(lons) - pad, min(lats) - pad, max(lons) + pad, max(lats) + pad


# ── Pre-render task ───────────────────────────────────────────────────────────

def _tiles_for_features(features: List[Dict[str, Any]], z: int) -> set:
    """Return the set of tiles at zoom z that any feature segment passes through.

    Samples each consecutive coordinate pair at sub-tile density so no
    intersecting tile is missed without inflating counts via a bbox expansion.
    """
    tile_deg = 360.0 / (1 << z)
    tiles: set = set()
    for feat in features:
        coords = (feat.get("geometry") or {}).get("coordinates") or []
        for i in range(len(coords) - 1):
            lon1, lat1 = float(coords[i][0]),     float(coords[i][1])
            lon2, lat2 = float(coords[i + 1][0]), float(coords[i + 1][1])
            span = max(abs(lon2 - lon1), abs(lat2 - lat1))
            n = max(2, int(span / tile_deg * 2) + 2)
            for j in range(n):
                t = j / (n - 1)
                lon = max(-180.0, min(180.0, lon1 + t * (lon2 - lon1)))
                lat = max(-85.051129, min(85.051129, lat1 + t * (lat2 - lat1)))
                tiles.add(mercantile.tile(lon, lat, z))
    return tiles


def _enter_generation(token: str, generation: str) -> Path:
    """The token's folder for *generation*, created after its other generation
    folders (and any file of the old `{token}/{z}/...` layout) are removed.

    Call under the token lock.
    """
    token_dir = _CACHE_ROOT / token
    if token_dir.is_dir():
        for child in token_dir.iterdir():
            if child.name == generation:
                continue
            if child.is_dir():
                _safe_rmtree(child)
            else:
                child.unlink(missing_ok=True)
    gen_dir = token_dir / generation
    gen_dir.mkdir(parents=True, exist_ok=True)
    return gen_dir


def _do_prerender(
    token: str,
    generation: str,
    features: List[Dict[str, Any]],
    alive: LinkCheck = None,
) -> None:
    """Render and cache only tiles that intersect track segments, zoom 0–max.

    With *alive*, the link is checked before the first tile and after each
    zoom level: once it is gone, what was written is removed and the render
    stops.
    """
    if not _bbox_from_features(features):
        return
    if _link_gone(token, alive):
        invalidate_tile_cache(token)
        return
    gone = False
    # Hold the token lock for the whole write loop so a concurrent clear's
    # rmtree can't delete the dir out from under us mid-render (and vice versa).
    with _token_lock(token):
        gen_dir = _enter_generation(token, generation)
        for z in range(_PRERENDER_MAX_ZOOM + 1):
            for tile in _tiles_for_features(features, z):
                path = gen_dir / str(tile.z) / str(tile.x) / f"{tile.y}.png"
                if path.exists():
                    continue
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(render_tile(features, tile.z, tile.x, tile.y))
                except Exception:
                    # best-effort; never crash the background thread. Never the
                    # token in a log line: it is the link itself.
                    _log.warning(
                        "Pre-render failed for generation=%s tile=%s/%s/%s",
                        generation, tile.z, tile.x, tile.y, exc_info=True,
                    )
            if _link_gone(token, alive):
                gone = True
                break
    if gone:
        # Outside the token lock, which the removal takes.
        invalidate_tile_cache(token)


def _submit(token: str, work: Callable[[], None]) -> None:
    """Run *work* in the pre-render pool, replacing the token's queued (not
    running) job."""
    def _job() -> None:
        try:
            work()
        finally:
            # Only our own entry: a newer job of the token may have replaced it.
            # The submitter holds _pending_lock until `fut` is bound.
            with _pending_lock:
                if _pending_futures.get(token) is fut:
                    del _pending_futures[token]

    with _pending_lock:
        old = _pending_futures.pop(token, None)
        if old is not None:
            old.cancel()
        fut = _prerender_pool.submit(_job)
        _pending_futures[token] = fut


def _submit_prerender(
    token: str,
    generation: str,
    features: List[Dict[str, Any]],
    alive: LinkCheck = None,
) -> None:
    """Submit a pre-render job, replacing any previously queued (not running) job."""
    _submit(token, lambda: _do_prerender(token, generation, features, alive))


def _features_for(
    token: str,
    generation: str,
    build: Callable[[], List[Dict[str, Any]]],
    alive: LinkCheck = None,
) -> Tuple[List[Dict[str, Any]], bool]:
    """The token's features for *generation*, and whether this call built and
    stored them.

    One build per token and generation: callers arriving while it runs wait
    for it and share its result (or its exception). A build that was stored
    for a link *alive* finds gone is removed again and counts as not stored.
    """
    key = (token, generation)
    with _feature_cache_lock:
        entry = _feature_cache.get(token)
        if entry is not None and entry[0] == generation:
            return entry[1], False
        pending = _builds.get(key)
        if pending is None:
            pending = concurrent.futures.Future()
            _builds[key] = pending
            ticket = next(_tickets)
            _build_ticket[token] = ticket
            owner = True
        else:
            owner = False
    if not owner:
        return pending.result(), False

    try:
        features = build()
        _annotate_bboxes(features)
    except BaseException as exc:
        with _feature_cache_lock:
            _builds.pop(key, None)
        pending.set_exception(exc)
        raise
    with _feature_cache_lock:
        _builds.pop(key, None)
        stored = _build_ticket.get(token) == ticket
        if stored:
            _feature_cache[token] = (generation, features)
    pending.set_result(features)
    if stored and _link_gone(token, alive):
        invalidate_tile_cache(token)
        stored = False
    return features, stored


# ── Public API ────────────────────────────────────────────────────────────────

def get_or_build_features(
    token: str,
    generation: str,
    build: Callable[[], List[Dict[str, Any]]],
    alive: LinkCheck = None,
) -> List[Dict[str, Any]]:
    """Return the token's features for *generation*, building them via build().

    Cached features are returned only when they carry the same stamp; any
    other stamp rebuilds. build() runs at most once per token and generation
    at a time: concurrent callers wait for it and share its result. A build
    that is stored schedules a background pre-render for its generation.
    With *alive*, a build stored for a link that is gone by then is removed
    again and nothing is pre-rendered; the caller still gets the features.
    """
    features, stored = _features_for(token, generation, build, alive)
    if stored:
        _submit_prerender(token, generation, features, alive)
    return features


# Share tokens are UUIDs and generation stamps are `r<n>` or `l<hex>-<n>`.
# Both become directory names, so each must be one plain directory name.
_TOKEN = re.compile(r"[A-Za-z0-9_-]+")


def _tile_path(token: str, generation: str, z: int, x: int, y: int) -> Optional[Path]:
    if not (_TOKEN.fullmatch(token) and _TOKEN.fullmatch(generation)):
        return None
    return _CACHE_ROOT / token / generation / str(z) / str(x) / f"{y}.png"


def get_cached_tile(token: str, generation: str, z: int, x: int, y: int) -> Optional[bytes]:
    """Return cached PNG bytes if the tile exists on disk, otherwise None."""
    path = _tile_path(token, generation, z, x, y)
    if path is None:
        return None
    return path.read_bytes() if path.exists() else None


def get_or_create_tile(
    token: str,
    generation: str,
    features: List[Dict[str, Any]],
    z: int,
    x: int,
    y: int,
    alive: LinkCheck = None,
) -> bytes:
    """Return cached PNG bytes, generating and saving to disk on cache miss.

    With *alive*, a tile written for a link that is gone by then is removed
    again with the rest of the token's cache; the bytes are still returned. A
    tile read from disk costs no check.
    """
    path = _tile_path(token, generation, z, x, y)
    if path is None:
        return render_tile(features, z, x, y)
    if path.exists():
        return path.read_bytes()
    gen_dir = _CACHE_ROOT / token / generation
    if not gen_dir.is_dir():
        # First tile of this generation: the older ones go, under the lock.
        with _token_lock(token):
            _enter_generation(token, generation)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = render_tile(features, z, x, y)
    path.write_bytes(data)
    if _link_gone(token, alive):
        invalidate_tile_cache(token)
    return data


def refresh_tile_cache(
    token: str,
    generation: str,
    build: Callable[[], List[Dict[str, Any]]],
    alive: LinkCheck = None,
) -> None:
    """Build the features for *generation* and pre-render its tiles.

    Call this after any project mutation, with the stamp read before the trip
    was loaded. If a render is already queued it is cancelled so only the
    latest edit's state is ever rendered. build() is called inside the
    background thread, so the caller returns immediately. With *alive*, a
    link gone meanwhile keeps nothing of it (see the module docstring).
    """
    def _work() -> None:
        features, _stored = _features_for(token, generation, build, alive)
        with _feature_cache_lock:
            entry = _feature_cache.get(token)
            current = entry is not None and entry[0] == generation
        if current:
            _do_prerender(token, generation, features, alive)

    _submit(token, _work)


def invalidate_tile_cache(token: str) -> None:
    """Clear disk cache, feature cache, and cancel any pending render (no re-render).

    Use this when a share token is revoked rather than when a project is edited.
    A build still in flight for the token is not stored when it ends.
    """
    d = _CACHE_ROOT / token
    with _token_lock(token):
        _safe_rmtree(d)
    with _feature_cache_lock:
        _feature_cache.pop(token, None)
        _build_ticket.pop(token, None)
    with _pending_lock:
        old = _pending_futures.pop(token, None)
        if old is not None:
            old.cancel()


def empty_tile_cache() -> None:
    """Remove everything under the cache root. Called once at API start.

    Without Redis the generation counter restarts with the process, so tiles
    from before cannot be trusted by their folder name (#735, Decision 5).
    Best-effort: a failure is logged, by type only, and does not stop the start.
    """
    try:
        if not _CACHE_ROOT.is_dir():
            return
        for child in _CACHE_ROOT.iterdir():
            if child.is_dir():
                _safe_rmtree(child)
            else:
                child.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001 — a cache; tiles render on demand
        _log.warning("could not empty the tile cache: %s", type(exc).__name__)
