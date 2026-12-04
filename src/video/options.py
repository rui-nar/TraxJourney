"""What a trip video is asked to be, and the one timeline builder for it
(docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md, D3, D6, D7, D10).

:class:`VideoOptions` is the length, the pacing (``"fit"``: the clips share a
chosen length; ``"per_day"``: real-time, every day *s* seconds) and the
selected days. The API parses a request into it, stores
:meth:`VideoOptions.to_request` in ``videojob.request_json``, and the worker
reads that back with :meth:`VideoOptions.from_request`; both then build the
timeline with :func:`timeline_for_options`, so the length the API computed
is the one the worker renders.

Like the rest of the video core, this module imports no framework.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

from src.models.project import Project
from src.utils.trip_span import trip_day_one, trip_span
from src.video.legs import build_legs, item_days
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
class VideoOptions:
    """*length_s*: the chosen length in fit pacing; in real-time, the
    computed total once known (``timeline.total_s``), which the timeline
    never reads — it recomputes it. *days*: the selected days, sorted and
    unique, or None for the full trip."""
    length_s: Optional[float] = None
    pacing: str = "fit"
    seconds_per_day: Optional[float] = None
    days: Optional[Tuple[date, ...]] = None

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

    @classmethod
    def from_request(cls, request: Mapping[str, Any]) -> "VideoOptions":
        """The options of a request dict, or of a stored ``request_json``:
        a missing key means fit pacing, the full trip."""
        days: Optional[Iterable[Any]] = request.get("days")
        return cls(length_s=request.get("length_s"),
                   pacing=request.get("pacing") or "fit",
                   seconds_per_day=request.get("seconds_per_day"),
                   days=None if days is None else tuple(days))

    def to_request(self) -> Dict[str, Any]:
        """The keys ``request_json`` stores (D10): ``length_s`` and
        ``pacing`` always, ``seconds_per_day`` in real-time, ``days`` (ISO,
        sorted) for a selection. A whole length is stored as an int, as it
        always was."""
        length = self.length_s
        out: Dict[str, Any] = {
            "length_s": int(length) if length is not None and length.is_integer() else length,
            "pacing": self.pacing,
        }
        if self.pacing == "per_day":
            out["seconds_per_day"] = self.seconds_per_day
        if self.days is not None:
            out["days"] = [d.isoformat() for d in self.days]
        return out


def timeline_for_options(project: Project, options: VideoOptions,
                         geometry: Optional[Mapping[int, str]] = None,
                         fps: int = DEFAULT_FPS) -> Timeline:
    """The timeline of *project* for *options* — the one builder the API
    and the renderer call (D10). Day 1 is the app's day 1 in every mode
    (:func:`trip_day_one`; reviews R1-3, R2-3).

    Fit pacing: :func:`build_timeline` at ``length_s`` over the legs in
    scope. Real-time: :func:`build_per_day_timeline` over the day axis, at
    :func:`real_time_length`.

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
