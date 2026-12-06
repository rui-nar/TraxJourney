"""Print a trip's video timeline: its clips, their screen time and the legs
merged into each.

    python -m src.video --trip-id 3f2b9c... --length 60
    python -m src.video --trip-id 3f2b9c... --seconds-per-day 1.5 \\
        --days 2026-07-04,2026-07-05,2026-07-09

``--trip-id`` is the trip's ``trip_id`` (``project.public_id``), as the API
and the app's URLs carry it (#681).

``--seconds-per-day`` makes a real-time video, whose length is computed;
``--days`` animates only those days (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md).
With ``--days``, ``--framing trip`` frames the overview on the whole trip and
``--context faded`` keeps the rest of the trip, faded
(docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md); ``--trip-bounds W,S,E,N``, for
testing, stands in for the box an encrypted trip's client would send. They
change only what is framed and drawn, so the clips are the same; the box
framed and the count of faded legs are printed after them.
Reads the database named by ``DATABASE_URL``, like the app does.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from typing import List, Mapping, Optional

from src.models.project import Project
from src.video.options import (
    CONTEXTS,
    FRAMINGS,
    DaysOutsideTrip,
    TripBounds,
    VideoOptions,
    VideoTooLong,
    timeline_for_options,
)
from src.video.camera import world_to_lonlat
from src.video.pacing import max_clips
from src.video.timeline import NoDates, NothingToAnimate, Timeline


def _hours(seconds: float) -> str:
    return f"{seconds / 3600:.1f} h"


def format_timeline(timeline: Timeline) -> str:
    """The allocation of *timeline* as plain text, one clip per block."""
    lines: List[str] = [
        f"{timeline.total_s:g} s video: title {timeline.title_s:g} s, "
        f"{len(timeline.clips)} clips (max {max_clips(timeline.total_s)}) "
        f"from {len(timeline.legs)} legs, end {timeline.end_s:g} s",
    ]
    for c in timeline.clips:
        lines.append(
            f"clip {c.index:>3}  {c.start_s:7.2f}-{c.end_s:7.2f} s  "
            f"{c.duration_s:5.2f} s  {c.clip.mode:<6}  real {_hours(c.clip.real_s)}  "
            f"{len(c.clip.legs)} leg(s)")
        for sub in c.subs:
            if sub.idle:
                lines.append(f"    {sub.idle_day}  rest day  {sub.end_s - sub.start_s:5.2f} s")
                continue
            leg = sub.leg
            lines.append(
                f"    {leg.date or '----------'}  {leg.mode:<6} {leg.km:8.1f} km  "
                f"{_hours(leg.real_s):>8}  {leg.speed_kmh:6.1f} km/h  "
                f"{sub.end_s - sub.start_s:5.2f} s{'  (instant)' if sub.instant else ''}  "
                f"{leg.label}")
    for s in timeline.skipped:
        lines.append(f"skipped {s.kind} {s.ref}: {s.reason}")
    totals = ", ".join(f"{m} {km:.1f} km" for m, km in timeline.km_totals.items())
    lines.append(f"totals: {totals}")
    return "\n".join(lines)


def format_overview(timeline: Timeline) -> List[str]:
    """The whole-trip box *timeline*'s overview fits, in degrees, and its
    faded legs, as lines (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md D3);
    none without those options."""
    lines: List[str] = []
    if timeline.frame_box is not None:
        x0, y0, x1, y1 = timeline.frame_box
        west, north = world_to_lonlat(x0, y0)
        east, south = world_to_lonlat(x1, y1)
        lines.append(f"overview frames the whole trip: W {west:.2f}, S {south:.2f}, "
                     f"E {east:.2f}, N {north:.2f}")
    if timeline.context:
        lines.append(f"rest of the trip, faded: {len(timeline.context)} leg(s)")
    return lines


def add_option_args(ap: argparse.ArgumentParser) -> None:
    """``--length``, ``--seconds-per-day``, ``--days``, ``--framing`` and
    ``--context``: the :class:`VideoOptions` a request carries, for this
    tool and the bench."""
    ap.add_argument("--length", type=float, default=60.0,
                    help="video length in seconds (fit pacing; ignored in real-time)")
    ap.add_argument("--seconds-per-day", type=float, default=None,
                    help="real-time pacing: seconds per day, 0.5 to 10 in steps of 0.5; "
                         "the length is computed from the days")
    ap.add_argument("--days", default=None,
                    help="comma-separated days (YYYY-MM-DD) to animate; default: the full trip")
    ap.add_argument("--framing", choices=FRAMINGS, default=FRAMINGS[0],
                    help="overview framing of a selection: the selection or the whole trip "
                         "(needs --days)")
    ap.add_argument("--context", choices=CONTEXTS, default=CONTEXTS[0],
                    help="the rest of the trip around a selection: none or faded (needs --days)")


def options_from_args(ap: argparse.ArgumentParser, args: argparse.Namespace) -> VideoOptions:
    """The :class:`VideoOptions` of :func:`add_option_args`' flags; an
    invalid combination exits with argparse's usage error."""
    try:
        days = None if args.days is None else tuple(
            date.fromisoformat(d.strip()) for d in args.days.split(",") if d.strip())
        overview = dict(days=days, framing=args.framing, context=args.context)
        if args.seconds_per_day is not None:
            return VideoOptions(pacing="per_day", seconds_per_day=args.seconds_per_day,
                                **overview)
        return VideoOptions(length_s=args.length, **overview)
    except ValueError as e:
        ap.error(str(e))
        raise  # unreachable: ap.error exits


def trip_bounds_from_args(ap: argparse.ArgumentParser,
                          value: Optional[str]) -> Optional[TripBounds]:
    """The :class:`TripBounds` of ``--trip-bounds W,S,E,N``, checked as the
    API checks it; an invalid box exits with argparse's usage error."""
    if value is None:
        return None
    try:
        parts = [float(v) for v in value.split(",")]
        if len(parts) != 4:
            raise ValueError("--trip-bounds takes four numbers: W,S,E,N")
        return TripBounds.parse(dict(zip(("west", "south", "east", "north"), parts)))
    except ValueError as e:
        ap.error(str(e))
        raise  # unreachable: ap.error exits


def load_trip(trip_id: str) -> Optional[Project]:
    """The trip whose ``trip_id`` (``project.public_id``) is *trip_id*, for
    this tool and the bench, or None if there is none."""
    # Imported here, not at the top: models.db builds its engine on import.
    from sqlmodel import select

    from models.db import get_session
    from models.project_db import DBProject
    from src.project.project_repo import ProjectRepo

    with get_session() as sess:
        project_id = sess.exec(
            select(DBProject.id).where(DBProject.public_id == trip_id)).first()
        if project_id is None:
            return None
        return ProjectRepo().get_project(sess, project_id, include_elevation=False)


def build_timeline_or_report(project: Project, options: VideoOptions,
                             geometry: Optional[Mapping[int, str]] = None,
                             trip_bounds: Optional[TripBounds] = None) -> Optional[Timeline]:
    """:func:`timeline_for_options`, or None after printing why there is
    none: selected days outside the trip, nothing to animate, no dates for
    real-time, or over the maximum."""
    try:
        return timeline_for_options(project, options, geometry, trip_bounds=trip_bounds)
    except (DaysOutsideTrip, NothingToAnimate, NoDates, VideoTooLong) as e:
        print(str(e), file=sys.stderr)
        return None


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.video", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--trip-id", required=True, help="the trip's trip_id (project.public_id)")
    add_option_args(ap)
    ap.add_argument("--trip-bounds", default=None, metavar="W,S,E,N",
                    help="for testing: the box (degrees) an encrypted trip's client sends "
                         "for --framing trip")
    args = ap.parse_args(argv)
    options = options_from_args(ap, args)
    trip_bounds = trip_bounds_from_args(ap, args.trip_bounds)

    project = load_trip(args.trip_id)
    if project is None:
        print(f"no trip {args.trip_id!r}", file=sys.stderr)
        return 1
    timeline = build_timeline_or_report(project, options, trip_bounds=trip_bounds)
    if timeline is None:
        return 1
    print(format_timeline(timeline))
    for line in format_overview(timeline):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
