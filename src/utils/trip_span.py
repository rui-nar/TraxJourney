"""A trip's calendar span and its day 1, as the app counts them.

The app numbers trip days with one formula (``dayTripNumbering`` in
flutter_client/lib/src/projects/project_notifier.dart)::

    dayNumber = (date - day_one).days + 1

where day one is the project's explicit ``trip_start`` when set, and otherwise
the earliest day the trip touches: an activity, memory, journal entry,
encounter or segment, or a day with day notes (``ItemsFacet.orderedDayKeys``).
Rest days count, so the span comes from min/max over dates, never from list
order.

The poster and the video both number days through :func:`trip_span`, so a
"Day N" reads the same in the app, on a poster and in a video. This module
imports no framework (no sqlmodel, no Pillow): the video core, which must stay
importable without them, reads its day 1 here.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Iterable, List, Optional, Tuple


def normalise(value) -> str | None:
    """Reduce a stored date to ``YYYY-MM-DD``, or None if it isn't one.

    Dates arrive in two shapes: memories, journals and segments store a plain
    date, activities an ISO datetime. Anything unparseable is dropped rather
    than guessed at — a bad row must not silently stretch someone's trip.
    """
    if not value:
        return None
    text = str(value)[:10]
    try:
        date.fromisoformat(text)
    except ValueError:
        return None
    return text


def bounds(values: Iterable) -> tuple[str | None, str | None]:
    """(earliest, latest) of the parseable dates, or (None, None) if there are none."""
    dates = sorted(d for d in (normalise(v) for v in values) if d)
    if not dates:
        return None, None
    return dates[0], dates[-1]


def trip_span(project: Any) -> Tuple[Optional[str], Optional[str]]:
    """``(start, end)`` ISO dates for *project*, or ``(None, None)``.

    Collected from every dated thing the in-memory ``Project`` carries — a
    partially-loaded project (or a future one that drops a collection) simply
    contributes fewer dates rather than raising. ``trip_start`` / ``trip_end``
    override the earliest / latest when set.
    """
    values: List[Any] = []
    for activity in getattr(project, "activities", None) or []:
        values.append(getattr(activity, "start_date_local", None))
    for memory in getattr(project, "memories", None) or []:
        values.append(getattr(memory, "date", None))
    for entry in getattr(project, "journal_entries", None) or []:
        values.append(getattr(entry, "date", None))
    for item in getattr(project, "items", None) or []:
        for kind in ("segment", "memory", "journal", "encounter"):
            body = getattr(item, kind, None)
            if body is not None:
                values.append(getattr(body, "date", None))
    values.extend((getattr(project, "day_meta", None) or {}).keys())

    earliest, latest = bounds(values)
    start = normalise(getattr(project, "trip_start", None)) or earliest
    end = normalise(getattr(project, "trip_end", None)) or latest
    return start, end


def trip_day_one(project: Any) -> Optional[date]:
    """The app's day 1 of *project*: :func:`trip_span`'s start, or None when
    the trip has no date at all."""
    start, _ = trip_span(project)
    return date.fromisoformat(start) if start else None
