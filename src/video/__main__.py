"""Print a trip's video timeline: its clips, their screen time and the legs
merged into each.

    python -m src.video --trip-id 3f2b9c... --length 60
    python -m src.video --trip-id 3f2b9c... --seconds-per-day 1.5 \\
        --days 2026-07-04,2026-07-05,2026-07-09

``--trip-id`` is the trip's ``trip_id`` (``project.public_id``), as the API
and the app's URLs carry it (#681).

``--seconds-per-day`` makes a real-time video, whose length is computed;
``--days`` animates only those days (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md).
Reads the database named by ``DATABASE_URL``, like the app does.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from typing import List, Mapping, Optional

from src.models.project import Project
from src.video.options import DaysOutsideTrip, VideoOptions, VideoTooLong, timeline_for_options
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


def add_option_args(ap: argparse.ArgumentParser) -> None:
    """``--length``, ``--seconds-per-day`` and ``--days``: the
    :class:`VideoOptions` a request carries, for this tool and the bench."""
    ap.add_argument("--length", type=float, default=60.0,
                    help="video length in seconds (fit pacing; ignored in real-time)")
    ap.add_argument("--seconds-per-day", type=float, default=None,
                    help="real-time pacing: seconds per day, 0.5 to 10 in steps of 0.5; "
                         "the length is computed from the days")
    ap.add_argument("--days", default=None,
                    help="comma-separated days (YYYY-MM-DD) to animate; default: the full trip")


def options_from_args(ap: argparse.ArgumentParser, args: argparse.Namespace) -> VideoOptions:
    """The :class:`VideoOptions` of :func:`add_option_args`' flags; an
    invalid combination exits with argparse's usage error."""
    try:
        days = None if args.days is None else tuple(
            date.fromisoformat(d.strip()) for d in args.days.split(",") if d.strip())
        if args.seconds_per_day is not None:
            return VideoOptions(pacing="per_day", seconds_per_day=args.seconds_per_day,
                                days=days)
        return VideoOptions(length_s=args.length, days=days)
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
                             geometry: Optional[Mapping[int, str]] = None) -> Optional[Timeline]:
    """:func:`timeline_for_options`, or None after printing why there is
    none: selected days outside the trip, nothing to animate, no dates for
    real-time, or over the maximum."""
    try:
        return timeline_for_options(project, options, geometry)
    except (DaysOutsideTrip, NothingToAnimate, NoDates, VideoTooLong) as e:
        print(str(e), file=sys.stderr)
        return None


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.video", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--trip-id", required=True, help="the trip's trip_id (project.public_id)")
    add_option_args(ap)
    args = ap.parse_args(argv)
    options = options_from_args(ap, args)

    project = load_trip(args.trip_id)
    if project is None:
        print(f"no trip {args.trip_id!r}", file=sys.stderr)
        return 1
    timeline = build_timeline_or_report(project, options)
    if timeline is None:
        return 1
    print(format_timeline(timeline))
    return 0


if __name__ == "__main__":
    sys.exit(main())
