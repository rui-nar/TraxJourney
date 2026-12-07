"""What a trip video is asked to be, and the one timeline builder for it
(docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md, D3, D6, D7, D10).

:class:`VideoOptions` is the length, the pacing (``"fit"``: the clips share a
chosen length; ``"per_day"``: real-time, every day *s* seconds) and the
selected days. The API parses a request into it, stores
:meth:`VideoOptions.to_request` in ``videojob.request_json``, and the worker
reads that back with :meth:`VideoOptions.from_request`; both then build the
timeline with :func:`timeline_for_options`, so the length the API computed
is the one the worker renders.

A selection in the overview camera may also be framed on the whole trip and
drawn over the rest of the trip, faded (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md,
D1-D3, D5): :func:`timeline_for_options` puts the box to fit and the legs to
fade on the timeline (``Timeline.frame_box``, ``Timeline.context``).

Like the rest of the video core, this module imports no framework.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date
from typing import AbstractSet, Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from src.models.project import Project
from src.utils.trip_span import trip_day_one, trip_span
from src.video.camera import Box, _bbox, _world_points, lonlat_to_world
from src.video.legs import Leg, LegSet, build_legs, item_days
from src.video.pacing import budget_for_length, length_for_budget
from src.video.timeline import (
    DEFAULT_FPS,
    MIN_LENGTH_S,
    NothingToAnimate,
    Timeline,
    build_per_day_timeline,
    build_timeline,
    day_axis,
)

PACINGS = ("fit", "per_day")

# A selection's overview framing and what is drawn of the rest of the trip
# (VIDEO_OVERVIEW_FRAMING_PLAN D1); the first of each is the default.
FRAMINGS = ("selection", "trip")
CONTEXTS = ("none", "faded")

# Seconds per day of a real-time video: 0.5 to 10 in steps of 0.5 (D3).
REAL_TIME_STEPS: Tuple[float, ...] = tuple(k / 2 for k in range(1, 21))

# The longest real-time video (D6).
MAX_LENGTH_S = 180.0

# The most days a selection may name (review envelope, E2).
MAX_DAYS = 1000


class VideoTooLong(ValueError):
    """A real-time video would be over :data:`MAX_LENGTH_S` (D6)."""


class DaysOutsideTrip(ValueError):
    """A selection names days outside the trip's span (:func:`trip_span`).
    Refused, not dropped: a day before day one would get screen time and a
    negative day number, and silently dropping it would render a shorter
    video than was asked for. :attr:`days` are the offending days, sorted."""

    def __init__(self, days: Tuple[date, ...]):
        self.days = days
        super().__init__("not in the trip: " + ", ".join(d.isoformat() for d in days))


def days_outside_trip(project: Project, days: Iterable[date]) -> Tuple[date, ...]:
    """The *days* outside *project*'s span, sorted: all of them when the
    trip has no date at all. The span is :func:`trip_span`'s, widened to
    every day an item is on (:func:`item_days`), so a day the map can
    highlight is never refused even past an explicit ``trip_end``."""
    start, end = trip_span(project)
    known = [date.fromisoformat(d) for d in (start, end) if d]
    known.extend(item_days(project).values())
    lo = min(known) if known else None
    hi = max(known) if known else None
    return tuple(sorted(d for d in set(days)
                        if lo is None or hi is None or not lo <= d <= hi))


def trip_day_count(project: Project, geometry: Optional[Mapping[int, str]],
                   waiting: Iterable[int]) -> int:
    """The days a real-time video of the whole trip gives screen time to
    while the encrypted activities *waiting* have no consent geometry yet
    (docs/plans/VIDEO_PLAN_ONCE_PLAN.md D4): every calendar day from the
    first to the last date among the legs *geometry* lets
    :func:`build_legs` draw and the :func:`item_days` days of *waiting*;
    0 with no date. Reads plaintext dates only.

    Once every one of *waiting* has a line, it is a leg dated by
    :func:`item_days`, so this equals the day axis of the full trip's
    legs; it differs only when one of them never gets a line."""
    on_day = item_days(project)
    dated = [leg.date for leg in build_legs(project, geometry).legs if leg.date is not None]
    dated.extend(on_day[key] for key in (("activity", i) for i in waiting) if key in on_day)
    if not dated:
        return 0
    return max(dated).toordinal() - min(dated).toordinal() + 1


def real_time_length(day_count: int, seconds_per_day: float) -> float:
    """The total length of a real-time video of *day_count* days at
    *seconds_per_day* (D3): the days' budget plus its cards, the budget at
    least the 10 s video's (D6), rounded to the millisecond. Not capped: a
    caller compares it with :data:`MAX_LENGTH_S`."""
    if day_count < 1:
        raise ValueError("a real-time video needs at least one day")
    budget = max(day_count * seconds_per_day, budget_for_length(MIN_LENGTH_S))
    return round(length_for_budget(budget), 3)


def real_time_lengths(day_count: int) -> Dict[str, Optional[float]]:
    """:func:`real_time_length` for every step, keyed ``"0.5"`` … ``"10.0"``;
    None over :data:`MAX_LENGTH_S`, and for every step with no day."""
    out: Dict[str, Optional[float]] = {}
    for s in REAL_TIME_STEPS:
        total = real_time_length(day_count, s) if day_count > 0 else None
        out[f"{s:.1f}"] = total if total is not None and total <= MAX_LENGTH_S else None
    return out


def _as_date(value: Any) -> date:
    if type(value) is date:
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise ValueError(f"not a day: {value!r}")


@dataclass(frozen=True)
class TripBounds:
    """The box of a trip's encrypted activities outside the selection, in
    degrees, computed by the client (VIDEO_OVERVIEW_FRAMING_PLAN D5).
    Longitudes are unwrapped, so ``west <= east`` and either may lie past
    ±180; the box is at most one world wide."""
    west: float
    south: float
    east: float
    north: float

    @classmethod
    def parse(cls, value: Any) -> "TripBounds":
        """*value*'s four numbers, validated. A ValueError names the field,
        never a value: the box is derived from encrypted data (E6)."""
        if not isinstance(value, Mapping):
            raise ValueError("trip_bounds must be an object")
        nums: Dict[str, float] = {}
        for key in ("west", "south", "east", "north"):
            v = value.get(key)
            if isinstance(v, bool) or not isinstance(v, (int, float)) \
                    or not math.isfinite(float(v)):
                raise ValueError(f"trip_bounds.{key} must be a finite number")
            nums[key] = float(v)
        for key in ("south", "north"):
            if abs(nums[key]) > 90.0:
                raise ValueError(f"trip_bounds.{key} must be within ±90")
        for key in ("west", "east"):
            if abs(nums[key]) > 540.0:
                raise ValueError(f"trip_bounds.{key} must be within ±540")
        if nums["south"] > nums["north"]:
            raise ValueError("trip_bounds.south must not be above trip_bounds.north")
        if nums["west"] > nums["east"]:
            raise ValueError("trip_bounds.west must not be east of trip_bounds.east")
        if nums["east"] - nums["west"] > 360.0:
            raise ValueError("trip_bounds must be at most 360° wide")
        return cls(**nums)


@dataclass(frozen=True)
class VideoOptions:
    """*length_s*: the chosen length in fit pacing; in real-time, the
    computed total once known (``timeline.total_s``), which the timeline
    never reads — it recomputes it. *days*: the selected days, sorted and
    unique, or None for the full trip. *framing* and *context*: a
    selection's overview framing and the rest of the trip (D1), only with
    *days*; the camera they need is the API's to check."""
    length_s: Optional[float] = None
    pacing: str = "fit"
    seconds_per_day: Optional[float] = None
    days: Optional[Tuple[date, ...]] = None
    framing: str = FRAMINGS[0]
    context: str = CONTEXTS[0]

    def __post_init__(self) -> None:
        if self.pacing not in PACINGS:
            raise ValueError(f"unknown pacing {self.pacing!r}")
        if self.length_s is not None:
            object.__setattr__(self, "length_s", float(self.length_s))
        if self.pacing == "per_day":
            s = self.seconds_per_day
            if isinstance(s, bool) or not isinstance(s, (int, float)) \
                    or float(s) not in REAL_TIME_STEPS:
                raise ValueError(f"seconds_per_day must be one of {REAL_TIME_STEPS}")
            object.__setattr__(self, "seconds_per_day", float(s))
        else:
            if self.seconds_per_day is not None:
                raise ValueError("seconds_per_day is for real-time pacing only")
            if self.length_s is None:
                raise ValueError("fit pacing needs a length")
        if self.days is not None:
            days = tuple(sorted({_as_date(d) for d in self.days}))
            if len(days) > MAX_DAYS:
                raise ValueError(f"at most {MAX_DAYS} days")
            object.__setattr__(self, "days", days)
        if self.framing not in FRAMINGS:
            raise ValueError(f"overview_framing must be one of {FRAMINGS}")
        if self.context not in CONTEXTS:
            raise ValueError(f"overview_context must be one of {CONTEXTS}")
        if self.days is None and (self.framing != FRAMINGS[0] or self.context != CONTEXTS[0]):
            raise ValueError("overview_framing and overview_context need a selection of days")

    @classmethod
    def from_request(cls, request: Mapping[str, Any]) -> "VideoOptions":
        """The options of a request dict, or of a stored ``request_json``:
        a missing key means fit pacing, the full trip, and the defaults of
        the overview options."""
        days: Optional[Iterable[Any]] = request.get("days")
        return cls(length_s=request.get("length_s"),
                   pacing=request.get("pacing") or "fit",
                   seconds_per_day=request.get("seconds_per_day"),
                   days=None if days is None else tuple(days),
                   framing=request.get("overview_framing") or FRAMINGS[0],
                   context=request.get("overview_context") or CONTEXTS[0])

    def to_request(self) -> Dict[str, Any]:
        """The keys ``request_json`` stores (D10): ``length_s`` and
        ``pacing`` always, ``seconds_per_day`` in real-time, ``days`` (ISO,
        sorted) for a selection, ``overview_framing`` and
        ``overview_context`` only when not the default. A whole length is
        stored as an int, as it always was."""
        length = self.length_s
        out: Dict[str, Any] = {
            "length_s": int(length) if length is not None and length.is_integer() else length,
            "pacing": self.pacing,
        }
        if self.pacing == "per_day":
            out["seconds_per_day"] = self.seconds_per_day
        if self.days is not None:
            out["days"] = [d.isoformat() for d in self.days]
        if self.framing != FRAMINGS[0]:
            out["overview_framing"] = self.framing
        if self.context != CONTEXTS[0]:
            out["overview_context"] = self.context
        return out


def _aligned(selection: LegSet, trip: Sequence[Leg]) -> Tuple[LegSet, Tuple[Leg, ...]]:
    """*selection*'s legs with the coordinates of their copies among the
    whole *trip*'s legs, and the trip's legs that are not in the selection
    (D3, review R1-2). A selection is unwrapped from its own first leg, the
    trip from the trip's: taking the trip's points puts the selection, the
    rest of the trip and the box on one unwrapping, whatever lies between
    the selected days. The selection's legs are a subsequence of the trip's
    in item order, so each copy is the next trip leg of the same kind and
    ref."""
    legs: List[Leg] = []
    rest: List[Leg] = []
    it = iter(trip)
    for leg in selection.legs:
        for copy in it:
            if (copy.kind, copy.ref) == (leg.kind, leg.ref):
                legs.append(replace(leg, coords=copy.coords))
                break
            rest.append(copy)
        else:   # can't happen: both sets come from one project and geometry
            raise ValueError("a selected leg is missing from the trip")
    rest.extend(it)
    return LegSet(legs=tuple(legs), skipped=selection.skipped), tuple(rest)


def _bounds_box(bounds: TripBounds, centre_x: float) -> Box:
    """*bounds* in world units, shifted by the whole number of worlds that
    brings its centre nearest *centre_x* (D5)."""
    x0, y0 = lonlat_to_world(bounds.west, bounds.north)
    x1, y1 = lonlat_to_world(bounds.east, bounds.south)
    k = round(centre_x - (x0 + x1) / 2.0)
    return x0 + k, y0, x1 + k, y1


def _union(a: Box, b: Box) -> Box:
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def timeline_for_options(project: Project, options: VideoOptions,
                         geometry: Optional[Mapping[int, str]] = None,
                         fps: int = DEFAULT_FPS,
                         trip_bounds: Optional[TripBounds] = None) -> Timeline:
    """The timeline of *project* for *options* — the one builder the API
    and the renderer call (D10). Day 1 is the app's day 1 in every mode
    (:func:`trip_day_one`; reviews R1-3, R2-3).

    Fit pacing: :func:`build_timeline` at ``length_s`` over the legs in
    scope. Real-time: :func:`build_per_day_timeline` over the day axis, at
    :func:`real_time_length`.

    With framing ``"trip"`` or context ``"faded"`` (VIDEO_OVERVIEW_FRAMING_PLAN
    D2, D3) the whole trip's legs are built too, and the selection takes
    their coordinates (:func:`_aligned`). ``"faded"`` sets
    ``Timeline.context`` to the trip's legs outside the selection;
    ``"trip"`` sets ``Timeline.frame_box`` to the world-unit box of the
    selection, those legs and *trip_bounds* (shifted to the selection,
    D5). *trip_bounds* is ignored with framing ``"selection"``.

    Raises :class:`DaysOutsideTrip` when a selected day is outside the
    trip, in either pacing, before anything else;
    :class:`NothingToAnimate` when the scope has no leg,
    :class:`NoDates` (real-time) when there is no day axis,
    :class:`VideoTooLong` (real-time) over :data:`MAX_LENGTH_S`, and
    ValueError for a fit length under the minimum.
    """
    days = None if options.days is None else set(options.days)
    if days is not None:
        outside = days_outside_trip(project, days)
        if outside:
            raise DaysOutsideTrip(outside)
    legset = build_legs(project, geometry, days)
    context: Tuple[Leg, ...] = ()
    if options.framing == "trip" or options.context == "faded":
        legset, context = _aligned(legset, build_legs(project, geometry).legs)
    timeline = _paced_timeline(project, options, legset, days, fps)
    if options.framing == "trip":
        selected = _bbox(_world_points(timeline.legs))
        box = _union(selected, _bbox(_world_points(context))) if context else selected
        if trip_bounds is not None:
            box = _union(box, _bounds_box(trip_bounds, (selected[0] + selected[2]) / 2.0))
        timeline.frame_box = box
    if options.context == "faded":
        timeline.context = context
    return timeline


def _paced_timeline(project: Project, options: VideoOptions, legset: LegSet,
                    days: Optional[AbstractSet[date]], fps: int) -> Timeline:
    """:func:`timeline_for_options`' timeline of *legset*, in the options'
    pacing."""
    start = trip_day_one(project)
    if options.pacing == "fit":
        return build_timeline(legset, options.length_s, fps=fps, start_date=start)
    if not legset.legs:
        raise NothingToAnimate("nothing to animate")
    axis = day_axis(legset.legs, days)
    total = real_time_length(len(axis), options.seconds_per_day)
    if total > MAX_LENGTH_S:
        raise VideoTooLong(f"a {total} s video is over {MAX_LENGTH_S:g} s")
    return build_per_day_timeline(legset, axis, total, fps=fps, start_date=start)
