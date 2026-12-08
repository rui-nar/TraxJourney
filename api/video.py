"""REST trip-video endpoints (docs/plans/TRIP_VIDEO_PLAN.md, U6).

Routes:
    POST /api/projects/{trip_id}/video/plan            — what a video of this trip would be
    POST /api/projects/{trip_id}/video                 — start a render job
    GET  /api/projects/{trip_id}/video/{job_id}        — poll job status
    GET  /api/projects/{trip_id}/video/{job_id}/download  — the MP4 (range requests)

    POST /api/projects/{trip_id}/video/preview               — start a preview job
    GET  /api/projects/{trip_id}/video/preview/{job_id}      — poll preview status
    GET  /api/projects/{trip_id}/video/preview/{job_id}/bytes   — the animated WebP

    GET  /api/video/{token}                            — poll job status (unauthenticated)
    GET  /api/video/{token}/download                   — the MP4 (unauthenticated)

Shaped like ``api/poster.py`` (job row, token routes, 404 semantics), with
three differences that matter:

* **The API never renders (D7).** No broker, or no worker listening on
  ``video`` ⇒ 503 before anything is written; a failed enqueue fails the job
  and deletes its geometry.
* **The requester pays (D12).** Quota and resolution are always the caller's,
  also on a shared trip; the job, its emails and its
  download belong to the caller.
* **Encrypted trips need consent (D2).** The server can't read an encrypted
  activity, so the client sends its decrypted line in ``decrypted_geometry``
  for this one render — asked for only when a video can be made at all:
  availability and the requester's quota are settled first. That plaintext is checked here, written only to the
  job's ``geometry.json`` after the row commits, and never logged, stored in
  the row or echoed in an error (Convention 2).

Previews (docs/plans/VIDEO_PREVIEW_PLAN.md) are video jobs of ``kind='preview'``,
reached only through the ``/video/preview`` routes: the full-video routes,
the token routes and the monthly quota never see them. They are free, and
limited instead to ``PREVIEWS_PER_HOUR`` per requester (D6, 429 with
``Retry-After``); they run on the ``default`` queue (D5) and have no token
and no email (D7).

Lengths, pacing and selection (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md): every
request is parsed into one ``src.video.options.VideoOptions``, and the API
and the worker both build its timeline with ``timeline_for_options`` (D10),
so the stored length is the one rendered. A selection (``days``) narrows
consent and the stored geometry to the selected days (D9).

Overview framing (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md): with the
``overview`` camera, a selection may be framed on the whole trip
(``overview_framing``) and drawn over the rest of the trip, faded
(``overview_context``). Faded widens consent to the whole trip (D6). The
whole-trip framing of an encrypted trip needs only ``trip_bounds``, the box
of its encrypted activities outside the selection, computed on the client
(D5). Like consent geometry, that box goes only to a job file,
``bounds.json``, and never to the row, a log line or an error (D7).
"""
from __future__ import annotations

import json
import math
import re
import shutil
import time
import uuid
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import AbstractSet, Annotated, Dict, List, Literal, Optional

import polyline as polyline_lib
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, BeforeValidator, Field, Strict
from sqlmodel import select

from api.deps import get_current_user
from api.project_access import resolve_trip
from models.db import get_session
from models.project_db import DBVideoJob
from src.billing.entitlements import (
    brand_mark_removable,
    ensure_video_quota,
    limits_for,
    plan_for,
    plan_state,
    preview_slot_frees_at,
    previews_in_last_hour,
    quotas_enforced,
    videos_this_month,
)
from src.billing.plans import FULL_HD_HEIGHT
from src.billing.subscriptions import lock_account
from src.exceptions.errors import QuotaExceeded
from src.jobs.queue import QUEUE_DEFAULT, QUEUE_VIDEO, enqueue, queue_has_workers
from src.models.project import Project
from src.project.project_repo import ProjectRepo
from src.utils.logging import get_logger
from src.video import paths
from src.video.job_runner import (
    JOB_TIMEOUT_S,
    PREVIEW_JOB_TIMEOUT_S,
    fail_unqueued_video_job,
    run_video_job,
    run_video_preview_job,
)
from src.video.legs import is_encrypted_activity, item_days
from src.video.options import (
    CONTEXTS,
    FRAMINGS,
    DaysOutsideTrip,
    MAX_DAYS,
    MAX_LENGTH_S,
    TripBounds,
    VideoOptions,
    VideoTooLong,
    days_outside_trip,
    real_time_lengths,
    timeline_for_options,
    trip_day_count,
)
from src.video.pacing import group_clips, max_clips
from src.video.timeline import NoDates, NothingToAnimate, Timeline, day_axis

router = APIRouter(prefix="/api/projects", tags=["video"])
video_public_router = APIRouter(prefix="/api/video", tags=["video"])

_log = get_logger(__name__)
_repo = ProjectRepo()

LENGTHS = (10, 30, 60, 90)                  # D11; 10 s: VIDEO_LENGTH_OPTIONS_PLAN D1
HEIGHTS = (720, 1080)                       # D10
WIDTH_FOR_HEIGHT = {720: 1280, 1080: 1920}  # 16:9 (D8)
# docs/plans/MOBILE_VIDEO_FORMAT_PLAN.md D1: the formats this server makes.
FORMATS = ("wide", "mobile")
VideoFormat = Literal["wide", "mobile"]


def frame_size(height: int, format: str) -> tuple[int, int]:
    """(width, height) in pixels of a *format* video at the tier *height*,
    the frame's short side: 16:9 wide, 9:16 mobile (MOBILE_VIDEO_FORMAT_PLAN D1)."""
    long_side = WIDTH_FOR_HEIGHT[height]
    return (long_side, height) if format == "wide" else (height, long_side)


def _size_fields(height: int, format: str) -> dict:
    """The stored request's size keys. ``format`` only for a mobile video,
    so a wide one stores what it stored before formats existed (D1, D2)."""
    width, frame_height = frame_size(height, format)
    return {"height": frame_height, "width": width,
            **({"format": format} if format != "wide" else {})}


def _brand_mark_fields(sess, requester: int, brand_mark: bool) -> dict:
    """The stored request's ``brand_mark`` key (#713): ``False`` only when
    *requester* asked for it and may remove the mark, nothing otherwise, so
    a video with the mark stores what it stored before. An opt-out the
    requester may not make is overridden, not refused (Decision 5)."""
    if brand_mark or not brand_mark_removable(sess, requester):
        return {}
    return {"brand_mark": False}

#: Previews one requester may start in a rolling hour (VIDEO_PREVIEW_PLAN D6).
PREVIEWS_PER_HOUR = 10

VideoLength = Literal[10, 30, 60, 90]
# docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md D3: src.video.options.PACINGS.
Pacing = Literal["fit", "per_day"]
# Strict: a JSON number, never a string or a boolean. The value must also be
# one of src.video.options.REAL_TIME_STEPS, which VideoOptions checks.
SecondsPerDay = Annotated[float, Strict()]
_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _iso_day(value: object) -> date:
    """An ISO ``YYYY-MM-DD`` string only: never a timestamp, a datetime or
    another of the forms ``date.fromisoformat`` accepts."""
    if not isinstance(value, str) or not _ISO_DAY.fullmatch(value):
        raise ValueError("a day is an ISO date, YYYY-MM-DD")
    return date.fromisoformat(value)


Day = Annotated[date, BeforeValidator(_iso_day)]
VideoHeight = Literal[720, 1080]
# docs/plans/VIDEO_CAMERA_QUALITY_PLAN.md D1: src.video.camera.CAMERA_MODES.
CameraMode = Literal["variable", "overview", "fixed", "fixed_strict"]
# docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md D1: src.video.options.FRAMINGS, CONTEXTS.
OverviewFraming = Literal["selection", "trip"]
OverviewContext = Literal["none", "faded"]
# A JSON number, never a string or a boolean; TripBounds.parse checks the rest.
Degrees = Annotated[float, Strict()]

# Bounds on decrypted_geometry, checked before a line is decoded: the JSON
# cap alone (50 MB) lets one request hold enough polyline to stall the API
# thread for most of a minute, on /video/plan without spending any quota.
# Sized from api/json_guard.py: the largest real activity is a 48-hour
# recording at 1 Hz, 170,000 points.
#: Points in one line: that activity with 50% headroom.
MAX_LINE_POINTS = 250_000
#: Characters in one line, before decoding. A 1 Hz line takes 2 characters
#: a point measured for a bike, 3.4 for a car and at most 4 for an airliner;
#: 6 a point for MAX_LINE_POINTS points leaves room for GPS jitter.
MAX_LINE_CHARS = 6 * MAX_LINE_POINTS
#: Characters in all lines of one request. Assumes a long encrypted trip is
#: at most 60 days of 7 hours a day recorded at 1 Hz (1.5 million points) at
#: 4 characters a point. Checking and drawing that costs about 5 s of CPU,
#: against some 40 s for a 50 MB body.
MAX_TOTAL_CHARS = 6_000_000


# ── Request/response schemas ──────────────────────────────────────────────────

class TripBoundsBody(BaseModel):
    """The box of a trip's encrypted activities outside the selection, in
    degrees, longitudes unwrapped (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md
    D5). Range and order are checked by :func:`_trip_bounds`, whose errors
    never carry a value."""
    west: Degrees
    south: Degrees
    east: Degrees
    north: Degrees


class _OptionsBody(BaseModel):
    """The pacing and scope of a video (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md
    D3, D7) and a selection's overview framing (VIDEO_OVERVIEW_FRAMING_PLAN
    D1). Checked together by :func:`_options` in the handler, not by a
    model validator: a model-level error echoes the whole body in the 422,
    consent geometry included."""
    # "per_day" is real-time: every day gets seconds_per_day, and the length
    # is computed from the days (D3, D6).
    pacing: Pacing = "fit"
    seconds_per_day: Optional[SecondsPerDay] = None
    # The selected days (D7); absent = the full trip. Duplicates collapse.
    days: Optional[List[Day]] = Field(None, min_length=1, max_length=MAX_DAYS)
    camera: CameraMode = "variable"
    # height stays the tier, the frame's short side; mobile is portrait
    # (MOBILE_VIDEO_FORMAT_PLAN D1).
    format: VideoFormat = "wide"
    # Only with the overview camera and days: another camera, or no days,
    # with a non-default value is a 422 (D1).
    overview_framing: OverviewFraming = "selection"
    overview_context: OverviewContext = "none"
    # Sent after a 409 listing bounds_required, and used only while one of
    # them has no geometry (D5).
    trip_bounds: Optional[TripBoundsBody] = None


class VideoPlanRequest(_OptionsBody):
    length_s: VideoLength = 60
    height: Optional[VideoHeight] = None
    # Activity id → Google-encoded polyline, decrypted on the client, for
    # encrypted activities only (D2). A trackless one sends its 2-point line.
    decrypted_geometry: Optional[Dict[int, str]] = None
    # The days the trip view had selected, planned in `selection` beside the
    # full trip (docs/plans/VIDEO_PLAN_ONCE_PLAN.md D1). Sent instead of
    # days, never with it: a 422 checked in the handler, as _options explains.
    selection_days: Optional[List[Day]] = Field(None, min_length=1, max_length=MAX_DAYS)


class VideoRequest(_OptionsBody):
    # Required with fit pacing. With per_day the length is computed, and a
    # length_s sent anyway is ignored.
    length_s: Optional[VideoLength] = None
    height: VideoHeight = 720
    decrypted_geometry: Optional[Dict[int, str]] = None
    # The end card's "Made with" line (#713). False is honoured only for an
    # account that may remove it, and overridden otherwise (Decision 5).
    brand_mark: bool = True


class ClipOut(BaseModel):
    index: int
    mode: str
    start_s: float
    duration_s: float
    legs: int
    date: Optional[str]


class SkippedOut(BaseModel):
    kind: str
    ref: str
    reason: str


class QuotaOut(BaseModel):
    limit: Optional[int] = Field(None, description="Videos per UTC month; null = unlimited")
    used: int
    remaining: Optional[int] = Field(None, description="null = unlimited")


class ScopeFiguresOut(BaseModel):
    """What a video of one scope would be: the full trip (or an older
    client's ``days``) at the top level of the plan, the selection in its
    ``selection`` (docs/plans/VIDEO_PLAN_ONCE_PLAN.md D1). A scope whose
    encrypted activities don't all have decrypted_geometry is *pending*
    (D4): ``legs`` 0, no clip, nothing skipped, and ``days`` counted from
    plaintext dates alone."""
    legs: int
    clip_counts: Dict[str, int] = Field(
        description="Clip count per offered length, in this scope; all 0 while pending")
    days: int = Field(
        description="Days a real-time video of this scope gives screen time to: "
                    "the selected days, or every day from the first dated leg to the last "
                    "(while pending, the last dated leg or encrypted activity); "
                    "0 when nothing is dated")
    real_time_lengths: Dict[str, Optional[float]] = Field(
        description="Length in seconds of the real-time video per allowed seconds_per_day "
                    "(\"0.5\" … \"10.0\"); null over the maximum, and every one null "
                    "when `days` is 0")
    skipped: List[SkippedOut]


class ScopeErrorOut(BaseModel):
    code: str = Field(description="'days_outside_trip' | 'nothing_to_animate'")
    message: str
    days: Optional[List[str]] = Field(
        None, description="The selected days outside the trip, with days_outside_trip")


class SelectionFiguresOut(ScopeFiguresOut):
    error: Optional[ScopeErrorOut] = Field(
        None, description="Why no video of the selection can be made; the figures are "
                          "then a pending scope's with `days` 0 (D5)")


class VideoPlanOut(ScopeFiguresOut):
    available: bool = Field(
        description="A broker, a worker listening on `video` and ffmpeg are there to render it")
    length_s: int = Field(description="The fit length `clips` are planned for")
    clips: List[ClipOut] = Field(
        description="The clips of a fit video at `length_s`, in the top-level scope")
    consent_required: List[int] = Field(
        description="Always empty: the plan never asks for consent, a scope still "
                    "without decrypted_geometry is pending instead "
                    "(docs/plans/VIDEO_PLAN_ONCE_PLAN.md D3, D4); POST /video and "
                    "POST /video/preview ask, with a 409")
    quota: QuotaOut
    resolutions: List[int] = Field(description="Heights the requester's plan allows")
    overview_options: bool = Field(
        True, description="overview_framing, overview_context and trip_bounds are "
                          "understood (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md D8)")
    formats: List[str] = Field(
        list(FORMATS), description="Values of `format` this server makes "
                                   "(docs/plans/MOBILE_VIDEO_FORMAT_PLAN.md D1)")
    both_scopes: bool = Field(
        True, description="selection_days is understood and answered in `selection` "
                          "(docs/plans/VIDEO_PLAN_ONCE_PLAN.md D8)")
    brand_mark_removable: bool = Field(
        description="The requester may send `brand_mark: false` to leave the end card's "
                    "TraxJourney mark out (#713); otherwise it is drawn whatever is sent")
    selection: Optional[SelectionFiguresOut] = Field(
        None, description="The figures of selection_days; null without it")


class JobIdOut(BaseModel):
    job_id: int = Field(description="ID of the created video job")


class JobStatusOut(BaseModel):
    status: str = Field(description="'pending' | 'running' | 'done' | 'failed' | 'expired'")
    stage: Optional[str] = Field(None, description="Human-readable progress label")
    progress: float = Field(0.0, description="0.0 – 1.0")
    error_message: Optional[str] = Field(None, description="Set when status='failed'")
    expires_at: Optional[float] = Field(None, description="When a done video is deleted")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _now() -> float:
    """The clock the preview rate limit reads. Tests replace it."""
    return time.time()


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def video_available() -> bool:
    """A broker, at least one worker listening on ``video``, and ffmpeg.
    Without a worker a queued job would sit pending until the sweep fails it."""
    return queue_has_workers(QUEUE_VIDEO) and ffmpeg_available()


def _max_height(sess, requester: int) -> int:
    """Tallest video *requester* may render. Plan limits apply only while
    quotas are enforced, like every other limit."""
    if not quotas_enforced():
        return FULL_HD_HEIGHT
    return limits_for(plan_for(sess, requester)).max_video_height or FULL_HD_HEIGHT


def _ensure_height(sess, requester: int, height: Optional[int]) -> None:
    """402 when *height* is above the requester's plan (D10)."""
    allowed = _max_height(sess, requester)
    if height is not None and height > allowed:
        state = plan_state(sess, requester)
        raise QuotaExceeded(
            f"Your plan makes videos up to {allowed}p. Upgrade for {height}p.",
            plan=state.plan, limit=allowed, used=allowed,
            needed=height, resource="video_height",
            subscribed=state.subscribed, account_id=requester)


def _quota(sess, requester: int) -> QuotaOut:
    used = videos_this_month(sess, requester)
    limit = (limits_for(plan_for(sess, requester)).max_videos_per_month
             if quotas_enforced() else None)
    return QuotaOut(limit=limit, used=used,
                    remaining=None if limit is None else max(0, limit - used))


def _load(sess, requester: int, trip_id: str):
    """(project row, domain project) for the requester, 404 as the poster's."""
    row = resolve_trip(sess, requester, trip_id)
    project = _repo.get_project(sess, row.id, include_elevation=False,
                                journal_user_id=requester)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return row, project


def _decoded(encoded: str):
    """The points of *encoded*, or None when it doesn't decode."""
    try:
        return polyline_lib.decode(encoded)
    except Exception:  # noqa: BLE001 — any undecodable string is just invalid
        return None


def _valid_line(points) -> bool:
    """At least two real coordinates."""
    return points is not None and len(points) >= 2 and all(
        math.isfinite(lat) and math.isfinite(lon)
        and -90 <= lat <= 90 and -180 <= lon <= 180
        for lat, lon in points)


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)


def _options(body: _OptionsBody, length_s: Optional[int]) -> VideoOptions:
    """The :class:`VideoOptions` of *body* (D10), or 422: no *length_s*
    with fit pacing, ``seconds_per_day`` missing with ``per_day``, sent with
    fit, or not one of the steps; ``overview_framing`` or
    ``overview_context`` not the default with another camera than
    ``overview``, or without days (VIDEO_OVERVIEW_FRAMING_PLAN D1). Details
    never carry the body."""
    if body.pacing == "fit" and length_s is None:
        raise _unprocessable("length_s is required with fit pacing")
    if body.camera != "overview" and (body.overview_framing != "selection"
                                      or body.overview_context != "none"):
        raise _unprocessable("overview_framing and overview_context need the overview camera")
    try:
        return VideoOptions(length_s=length_s, pacing=body.pacing,
                            seconds_per_day=body.seconds_per_day,
                            days=None if body.days is None else tuple(body.days),
                            framing=body.overview_framing, context=body.overview_context)
    except ValueError as e:
        raise _unprocessable(str(e))


def _trip_bounds(body: _OptionsBody) -> Optional[TripBounds]:
    """*body*'s ``trip_bounds``, checked whenever sent (D5), or 422 naming
    the field only: the box is derived from encrypted data, so no value is
    ever echoed or logged (Convention 2)."""
    if body.trip_bounds is None:
        return None
    try:
        return TripBounds.parse(body.trip_bounds.model_dump())
    except ValueError as e:
        raise _unprocessable(str(e))


def _encrypted_activities(project: Project,
                          days: Optional[AbstractSet[date]] = None) -> List[int]:
    """The encrypted activities of *project*, in item order; with *days*,
    only those whose :func:`item_days` day is one of them — the activities
    ``build_legs(days=…)`` keeps, so the ones the video can draw (D9)."""
    on_day = None if days is None else item_days(project)
    out = []
    for item in project.items:
        if item.item_type != "activity" or item.activity_id is None:
            continue
        if on_day is not None and on_day.get(("activity", item.activity_id)) not in days:
            continue
        activity = project.activity_by_id(item.activity_id)
        if activity is not None and is_encrypted_activity(activity):
            out.append(activity.id)
    return out


def _consent(project: Project, geometry: Optional[Dict[int, str]], options: VideoOptions, *,
             quota: QuotaOut, available: bool, require: bool = True,
             trip_bounds: Optional[TripBounds] = None, extra: Optional[dict] = None
             ) -> tuple[Dict[int, str], List[int], Optional[TripBounds]]:
    """The consent geometry to render with, checked before any timeline, the
    encrypted activities still without one, and the *trip_bounds* to frame
    with (None when not needed).

    Refused (422) past the size bounds before any line is decoded; accepted
    only for activities that are in this trip *and* encrypted (422
    otherwise); with *require*, 409 ``consent_required`` while any encrypted
    activity in scope has none, or ``trip_bounds`` is needed and absent —
    its body lists both (``consent_required``, ``bounds_required``) and
    carries *quota* and *available* so the client can tell before asking,
    plus any *extra* fields. Error details name activity ids only, never the
    geometry or the box. ``POST /video`` and ``POST /video/preview``
    require; the plan never does, and reads the returned missing ids to
    answer a pending scope instead (docs/plans/VIDEO_PLAN_ONCE_PLAN.md D3,
    D4). The geometry is checked in full either way.

    The scope is the whole trip, or with a selection (``options.days``, D7)
    only the encrypted activities on those days: a line sent for any other
    activity of the trip is checked as above, then dropped from what this
    returns, so it is neither drawn nor written to the job's
    ``geometry.json`` (D9, review R1-1). A faded rest of the trip widens the
    scope back to the whole trip (VIDEO_OVERVIEW_FRAMING_PLAN D6). The
    whole-trip framing of a selection, not faded, instead needs
    ``trip_bounds`` for the encrypted activities outside the selection
    (``bounds_required``, D5): their lines are out of scope, so none of
    them ever has geometry here.
    """
    geometry = geometry or {}
    too_long = sorted(k for k, v in geometry.items() if len(v) > MAX_LINE_CHARS)
    if too_long:
        raise _unprocessable(f"decrypted_geometry is longer than {MAX_LINE_CHARS} "
                             f"characters for activities: {too_long}")
    if sum(len(v) for v in geometry.values()) > MAX_TOTAL_CHARS:
        raise _unprocessable(f"decrypted_geometry is longer than {MAX_TOTAL_CHARS} "
                             f"characters in total")

    encrypted = _encrypted_activities(project)
    refused = sorted(set(geometry) - set(encrypted))
    if refused:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"decrypted_geometry given for activities that are not encrypted "
                   f"activities of this trip: {refused}")
    invalid, too_many = [], []
    for k in sorted(geometry):
        points = _decoded(geometry[k])
        if not _valid_line(points):
            invalid.append(k)
        elif len(points) > MAX_LINE_POINTS:
            too_many.append(k)
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"decrypted_geometry is not a valid line for activities: {invalid}")
    if too_many:
        raise _unprocessable(f"decrypted_geometry has more than {MAX_LINE_POINTS} "
                             f"points for activities: {too_many}")

    in_scope = encrypted
    bounds_required: List[int] = []
    if options.days is not None and options.context != "faded":
        in_scope = _encrypted_activities(project, set(options.days))
        geometry = {k: v for k, v in geometry.items() if k in set(in_scope)}
        if options.framing == "trip":
            bounds_required = [i for i in encrypted if i not in set(in_scope)]
    missing = [i for i in in_scope if i not in geometry]
    bounds_missing = bounds_required if trip_bounds is None else []
    if (missing or bounds_missing) and require:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
            "code": "consent_required",
            "message": "This trip is encrypted. Its tracks can be drawn only if "
                       "you send them decrypted for this one video." if missing else
                       "This trip is encrypted. Framing the whole trip needs the "
                       "extent of its other activities, sent for this one video.",
            "consent_required": missing,
            "bounds_required": bounds_missing,
            "quota": quota.model_dump(),
            "available": available,
            **(extra or {}),
        })
    return geometry, missing, trip_bounds if bounds_required else None


def _timeline(project: Project, options: VideoOptions, geometry: Dict[int, str],
              trip_bounds: Optional[TripBounds] = None) -> Timeline:
    """The timeline the worker will render (D10), or 422: ``days_outside_trip``
    when a selected day is outside the trip (listed in ``days``); nothing in
    the scope to animate; in real-time, ``no_dates`` without a dated leg and
    ``video_too_long`` over :data:`MAX_LENGTH_S` (D3, D6)."""
    try:
        return timeline_for_options(project, options, geometry, trip_bounds=trip_bounds)
    except (DaysOutsideTrip, NothingToAnimate) as e:
        raise _scope_refused(e, options)
    except NoDates:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail={
            "code": "no_dates",
            "message": "A real-time video needs dates, and nothing in this trip is dated."})
    except VideoTooLong:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail={
            "code": "video_too_long",
            "message": f"A real-time video can last at most {MAX_LENGTH_S:g} s. "
                       f"Choose fewer seconds per day or fewer days.",
            "max_length_s": MAX_LENGTH_S})


def _day_count(timeline: Timeline, days: Optional[AbstractSet[date]]) -> int:
    """How many days a real-time video of *timeline*'s legs gives screen
    time to — the day axis ``timeline_for_options`` builds — or 0 with none
    (D3; review R1-6)."""
    try:
        return len(day_axis(timeline.legs, days))
    except NoDates:
        return 0


def _scope_error(e: ValueError, options: VideoOptions) -> dict:
    """The ``{code, message, days?}`` of a scope that can't be made: the
    422 detail of :func:`_timeline`, and a selection's ``error`` in the plan
    (docs/plans/VIDEO_PLAN_ONCE_PLAN.md D5)."""
    if isinstance(e, DaysOutsideTrip):
        return {"code": "days_outside_trip",
                "message": "Some selected days are not in this trip.",
                "days": [d.isoformat() for d in e.days]}
    where = "this trip" if options.days is None else "the selected days"
    return {"code": "nothing_to_animate", "message": f"Nothing in {where} can be animated"}


def _scope_refused(e: ValueError, options: VideoOptions) -> HTTPException:
    """The 422 of :func:`_scope_error`: its whole body for days outside the
    trip, its message alone for nothing to animate, as these always were."""
    error = _scope_error(e, options)
    if isinstance(e, DaysOutsideTrip):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=error)
    return _unprocessable(error["message"])


def _pending_figures(day_count: int) -> dict:
    """A pending scope's figures (D4): nothing drawn yet, *day_count* days."""
    return {"legs": 0, "clip_counts": {str(n): 0 for n in LENGTHS}, "days": day_count,
            "real_time_lengths": real_time_lengths(day_count), "skipped": []}


def _scope_figures(project: Project, options: VideoOptions, geometry: Dict[int, str],
                   missing: List[int]) -> tuple[dict, Optional[Timeline]]:
    """The :class:`ScopeFiguresOut` fields of one plan scope and its fit
    timeline, from :func:`_consent`'s *geometry* and *missing* for that
    scope. With *missing*, the scope is pending (VIDEO_PLAN_ONCE_PLAN D4)
    and there is no timeline: its days are the selected ones, or
    :func:`trip_day_count` for the full trip. Raises
    :class:`DaysOutsideTrip` (also while pending: it needs dates only) and
    :class:`NothingToAnimate`."""
    days = None if options.days is None else set(options.days)
    if missing:
        if days is None:
            return _pending_figures(trip_day_count(project, geometry, missing)), None
        outside = days_outside_trip(project, days)
        if outside:
            raise DaysOutsideTrip(outside)
        return _pending_figures(len(days)), None
    timeline = timeline_for_options(project, options, geometry)
    day_count = _day_count(timeline, days)
    return {
        "legs": len(timeline.legs),
        "clip_counts": {str(n): len(group_clips(timeline.legs, max_clips(float(n))))
                        for n in LENGTHS},
        "days": day_count,
        "real_time_lengths": real_time_lengths(day_count),
        "skipped": [SkippedOut(kind=s.kind, ref=str(s.ref), reason=s.reason)
                    for s in timeline.skipped],
    }, timeline


def _get_owned_job(sess, job_id: int, requester: int, project_id: int,
                   kind: str = "video") -> DBVideoJob:
    """The requester's job of *kind* under this trip; 404 for anything else,
    so a preview id is unknown to the video routes and the other way round."""
    job = sess.get(DBVideoJob, job_id)
    if (job is None or job.user_info_id != requester or job.project_id != project_id
            or job.kind != kind):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video job not found")
    return job


def _get_job_by_token(sess, token: str) -> DBVideoJob:
    """Same 404 as an unknown job id, whether the token is wrong or missing.
    Full videos only: a preview has no token, and never matches one."""
    job = sess.exec(select(DBVideoJob).where(DBVideoJob.download_token == token,
                                             DBVideoJob.kind == "video")).first()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video job not found")
    return job


def _status(job: DBVideoJob) -> dict:
    return {"status": job.status, "stage": job.stage, "progress": job.progress,
            "error_message": job.error_message, "expires_at": job.expires_at}


def _file_response(job: DBVideoJob) -> FileResponse:
    """The MP4 of a done job; Starlette's FileResponse answers Range requests,
    so a player can seek and a download can resume."""
    return FileResponse(_ready_file(job), media_type="video/mp4",
                        filename=f"traxjourney-video-{job.id}.mp4")


def _ready_file(job: DBVideoJob) -> str:
    """The result file of a done job; 404 when not done (or expired) or gone."""
    if job.status != "done":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not ready")
    if not job.result_path or not Path(job.result_path).exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    return job.result_path


def _ensure_preview_slot(sess, requester: int) -> None:
    """429 while the requester has ``PREVIEWS_PER_HOUR`` counting previews
    (D6). ``Retry-After`` is when the first slot frees, from the one counting
    rule in ``src.billing.entitlements`` read at a single instant; it is also
    in the body, since a browser app on another origin can't read the header.
    """
    now = _now()
    frees_at = preview_slot_frees_at(sess, requester, now, limit=PREVIEWS_PER_HOUR)
    if frees_at is None:
        return
    retry_after = max(1, math.ceil(frees_at - now))
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={"code": "preview_rate_limited",
                "message": f"You can make {PREVIEWS_PER_HOUR} previews an hour. "
                           f"Please try again later.",
                "limit": PREVIEWS_PER_HOUR,
                "retry_after_s": retry_after},
        headers={"Retry-After": str(retry_after)})


def _previews_left(sess, requester: int) -> int:
    return max(0, PREVIEWS_PER_HOUR - previews_in_last_hour(sess, requester, _now()))


# ── Routes ────────────────────────────────────────────────────────────────────

@router.post("/{trip_id}/video/plan", response_model=VideoPlanOut,
             summary="Plan a trip video: clips, quota, resolutions")
def plan_video(
    trip_id: str,
    body: VideoPlanRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """What a video of this trip would be, for the dialog. Writes nothing.

    The plan never asks for consent and never answers 409
    (docs/plans/VIDEO_PLAN_ONCE_PLAN.md D3): ``POST /video`` and
    ``POST /video/preview`` do, for what they will draw. Consent geometry
    sent here is checked in full (the 422s of :func:`_consent`), and each
    scope uses only the lines in its own scope. A scope whose encrypted
    activities don't all have a line is pending (D4): no leg or clip, and a
    day count from plaintext dates alone, so real-time lengths are known
    before any consent.

    The top level is the full trip, or ``days`` for an older client. With
    ``selection_days`` (never with ``days``, 422), ``selection`` holds the
    same figures for those days, so the dialog switches scope without asking
    again (D1). A selection that can't be made is reported in its ``error``
    (``days_outside_trip`` or ``nothing_to_animate``, D5); the top level's
    are a 422, as before.

    One answer serves both pacings, so the dialog can switch without asking
    again: ``clips`` and ``clip_counts`` are fit pacing's, and ``days`` with
    ``real_time_lengths`` give every real-time length. ``pacing`` and
    ``seconds_per_day`` are checked as for ``POST /video`` but change
    nothing here, and a real-time video over the maximum or without dates
    is a 200 with ``null`` lengths, never a 422 (reviews R1-5, R1-6). The
    overview options and ``trip_bounds`` are checked as for ``POST /video``
    and change nothing here either: each scope is planned framed on its own
    legs (VIDEO_PLAN_ONCE_PLAN D2).
    """
    requester = int(current_user["sub"])
    if body.selection_days is not None and body.days is not None:
        raise _unprocessable("selection_days is sent instead of days, never with it")
    options = _options(body, body.length_s)
    _trip_bounds(body)      # checked, then unused: see the docstring's last sentence
    fit = replace(options, pacing="fit", seconds_per_day=None,
                  framing=FRAMINGS[0], context=CONTEXTS[0])
    available = video_available()
    with get_session() as sess:
        _row, project = _load(sess, requester, trip_id)
        _ensure_height(sess, requester, body.height)
        quota = _quota(sess, requester)
        allowed = _max_height(sess, requester)
        removable = brand_mark_removable(sess, requester)

        def scope(scope_options: VideoOptions) -> tuple[dict, Optional[Timeline]]:
            geometry, missing, _ = _consent(project, body.decrypted_geometry, scope_options,
                                            quota=quota, available=available, require=False)
            return _scope_figures(project, scope_options, geometry, missing)

        try:
            figures, timeline = scope(fit)
        except (DaysOutsideTrip, NothingToAnimate) as e:
            raise _scope_refused(e, fit)
        selection = None
        if body.selection_days is not None:
            chosen = replace(fit, days=tuple(body.selection_days))
            try:
                selection = SelectionFiguresOut(**scope(chosen)[0])
            except (DaysOutsideTrip, NothingToAnimate) as e:
                selection = SelectionFiguresOut(**_pending_figures(0),
                                                error=_scope_error(e, chosen))

    return VideoPlanOut(
        **figures,
        available=available,
        length_s=body.length_s,
        clips=[] if timeline is None else [
            ClipOut(index=c.index, mode=c.clip.mode, start_s=c.start_s,
                    duration_s=c.duration_s, legs=len(c.clip.legs),
                    date=c.subs[0].leg.date.isoformat() if c.subs[0].leg.date else None)
            for c in timeline.clips],
        consent_required=[],
        quota=quota,
        resolutions=[h for h in HEIGHTS if h <= allowed],
        brand_mark_removable=removable,
        selection=selection,
    )


@router.post("/{trip_id}/video", status_code=status.HTTP_201_CREATED,
             response_model=JobIdOut, summary="Start a trip video render")
def create_video_job(
    trip_id: str,
    body: VideoRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Create a video job and queue it on the ``video`` worker.

    In this order, so nothing is written unless the job can run:
    broker and a ``video`` worker (503) → resolution (402) → monthly quota
    (402, before any consent geometry is looked at) → consent (409) →
    timeline (422, also ``no_dates`` and ``video_too_long`` in real-time)
    → one transaction whose first write locks the requester's account,
    then the authoritative quota check (402) and the row → consent geometry
    file → enqueue (a failure fails the row, deletes the geometry, 503).

    The row's ``request_json`` is :meth:`VideoOptions.to_request` with the
    timeline's own length — a real-time one is computed (D10) — plus the
    size, the camera and, when the requester may turn it off and did,
    ``"brand_mark": false`` (#713). With ``days``, only the selected days' encrypted
    activities need consent, and only their lines are written (D9); with
    the faded rest of the trip, the whole trip's. A ``trip_bounds`` the
    framing needs is written to the job's ``bounds.json`` beside the
    geometry, never to the row (VIDEO_OVERVIEW_FRAMING_PLAN D7).
    """
    requester = int(current_user["sub"])
    options = _options(body, body.length_s)
    trip_bounds = _trip_bounds(body)
    if not video_available():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Video rendering is not available right now")

    with get_session() as sess:
        row, project = _load(sess, requester, trip_id)
        project_id = row.id
        _ensure_height(sess, requester, body.height)
        ensure_video_quota(sess, requester)
        geometry, _, bounds = _consent(project, body.decrypted_geometry, options,
                                       quota=_quota(sess, requester), available=True,
                                       trip_bounds=trip_bounds)
        timeline = _timeline(project, options, geometry, bounds)
        mark = _brand_mark_fields(sess, requester, body.brand_mark)

    request = {**replace(options, length_s=timeline.total_s).to_request(),
               **_size_fields(body.height, body.format), "camera": body.camera, **mark}
    with get_session() as sess:
        # The lock serialises this requester's concurrent POSTs: the quota
        # count below sees every job a racing request committed.
        lock_account(sess, requester)
        ensure_video_quota(sess, requester)
        job = DBVideoJob(project_id=project_id, user_info_id=requester, status="pending",
                         request_json=json.dumps(request),
                         download_token=str(uuid.uuid4()))
        sess.add(job)
        sess.commit()
        job_id = job.id

    try:
        if geometry:
            paths.write_job_geometry(requester, job_id, geometry)
        if bounds is not None:
            paths.write_job_bounds(requester, job_id, bounds)
        queued = enqueue(QUEUE_VIDEO, run_video_job, job_id, max_retries=0,
                         allow_inline=False, job_timeout=JOB_TIMEOUT_S)
    except BaseException:
        fail_unqueued_video_job(job_id)
        raise
    if not queued:
        fail_unqueued_video_job(job_id)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Video rendering is not available right now")
    return {"job_id": job_id}


@router.get("/{trip_id}/video/{job_id}", response_model=JobStatusOut,
            summary="Get video job status")
def get_video_job_status(
    trip_id: str,
    job_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    requester = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, requester, trip_id)
        return _status(_get_owned_job(sess, job_id, requester, row.id))


@router.get("/{trip_id}/video/{job_id}/download", summary="Download the trip video")
def download_video(
    trip_id: str,
    job_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """The MP4 once done. 404 when the job is unknown, someone else's, not
    done (or expired), or its file is gone."""
    requester = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, requester, trip_id)
        job = _get_owned_job(sess, job_id, requester, row.id)
    return _file_response(job)


# ── Previews (docs/plans/VIDEO_PREVIEW_PLAN.md) ────────────────────────────────────

@router.post("/{trip_id}/video/preview", status_code=status.HTTP_201_CREATED,
             response_model=JobIdOut, summary="Start a low-resolution trip video preview")
def create_video_preview_job(
    trip_id: str,
    body: VideoRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Create a preview job and queue it on the ``default`` worker (D5).

    The body is ``POST /video``'s; ``height`` is the resolution of the video
    the preview frames like, not checked against the plan, and no quota is
    spent (D3). In this order, so nothing is written unless the job can run
    and an over-limit request costs no consent or timeline work:
    broker and a ``default`` worker (503) → the hourly rate limit (429) →
    consent (409, carrying ``previews_left``) → timeline (422) → one
    transaction whose first write locks the requester's account, then the
    authoritative rate limit (429) and the row → consent geometry file →
    enqueue (a failure fails the row, deletes the geometry, 503).

    The options, the stored request and the consent scope are
    ``POST /video``'s; the worker renders at most the video's first 90 s
    (VIDEO_LENGTH_OPTIONS_PLAN D11).
    """
    requester = int(current_user["sub"])
    options = _options(body, body.length_s)
    trip_bounds = _trip_bounds(body)
    if not queue_has_workers(QUEUE_DEFAULT):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Previews are not available right now")

    with get_session() as sess:
        row, project = _load(sess, requester, trip_id)
        project_id = row.id
        _ensure_preview_slot(sess, requester)
        geometry, _, bounds = _consent(project, body.decrypted_geometry, options,
                                       quota=_quota(sess, requester), available=True,
                                       trip_bounds=trip_bounds,
                                       extra={"previews_left": _previews_left(sess, requester)})
        timeline = _timeline(project, options, geometry, bounds)
        mark = _brand_mark_fields(sess, requester, body.brand_mark)

    request = {**replace(options, length_s=timeline.total_s).to_request(),
               "camera": body.camera, **_size_fields(body.height, body.format), **mark}
    with get_session() as sess:
        # As for a video: the lock serialises this requester's concurrent
        # POSTs, so the count below sees every preview a racing one committed.
        lock_account(sess, requester)
        _ensure_preview_slot(sess, requester)
        job = DBVideoJob(project_id=project_id, user_info_id=requester, kind="preview",
                         status="pending", request_json=json.dumps(request))
        sess.add(job)
        sess.commit()
        job_id = job.id

    try:
        if geometry:
            paths.write_job_geometry(requester, job_id, geometry)
        if bounds is not None:
            paths.write_job_bounds(requester, job_id, bounds)
        queued = enqueue(QUEUE_DEFAULT, run_video_preview_job, job_id, max_retries=0,
                         allow_inline=False, job_timeout=PREVIEW_JOB_TIMEOUT_S)
    except BaseException:
        fail_unqueued_video_job(job_id)
        raise
    if not queued:
        fail_unqueued_video_job(job_id)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Previews are not available right now")
    return {"job_id": job_id}


@router.get("/{trip_id}/video/preview/{job_id}", response_model=JobStatusOut,
            summary="Get video preview job status")
def get_video_preview_status(
    trip_id: str,
    job_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    requester = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, requester, trip_id)
        return _status(_get_owned_job(sess, job_id, requester, row.id, kind="preview"))


@router.get("/{trip_id}/video/preview/{job_id}/bytes", summary="The video preview (animated WebP)")
def get_video_preview_bytes(
    trip_id: str,
    job_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """The WebP once done. 404 when the preview is unknown, someone else's,
    not done (or expired), or its file is gone."""
    requester = int(current_user["sub"])
    with get_session() as sess:
        row = resolve_trip(sess, requester, trip_id)
        job = _get_owned_job(sess, job_id, requester, row.id, kind="preview")
    return FileResponse(_ready_file(job), media_type="image/webp")


# ── Public (token-based) routes ──────────────────────────────────────────────
# Reached from the ready email, possibly with no session: the job's
# download_token is the only credential, as for the poster.

@video_public_router.get("/{token}", response_model=JobStatusOut,
                         summary="Get video job status (unauthenticated, by download token)")
def get_video_job_status_by_token(token: str):
    with get_session() as sess:
        return _status(_get_job_by_token(sess, token))


@video_public_router.get("/{token}/download",
                         summary="Download the trip video (unauthenticated, by download token)")
def download_video_by_token(token: str):
    with get_session() as sess:
        job = _get_job_by_token(sess, token)
    return _file_response(job)
