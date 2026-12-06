"""A selection framed on the whole trip, the rest of the trip as context, and
the client's box of encrypted activities
(docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md, U1: D1-D3, D5).
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta

import polyline as polyline_lib
import pytest

from src.models.activity import Activity
from src.models.project import ConnectingSegment, Project, ProjectItem, SegmentEndpoint
from src.video.camera import camera_path, lonlat_to_world, overview, viewport_bounds
from src.video.legs import build_legs, item_days
from src.video.options import (
    TripBounds,
    VideoOptions,
    real_time_length,
    timeline_for_options,
)
from src.video.timeline import build_per_day_timeline, build_timeline, day_axis

D0 = date(2026, 5, 1)
FPS = 30
HD = (1920, 1080)
PACED = [dict(length_s=30), dict(pacing="per_day", seconds_per_day=1.0)]


# ── builders ─────────────────────────────────────────────────────────────────

def _activity(id, day: date, pts) -> Activity:
    """A ride on *day* along *pts* ``(lat, lon)``."""
    when = datetime(day.year, day.month, day.day, 9, 0)
    return Activity(
        id=id, name=f"act {id}", type="Ride", distance=8_000.0, moving_time=3600,
        elapsed_time=4000, total_elevation_gain=0.0, start_date=when, start_date_local=when,
        timezone="UTC", achievement_count=0, kudos_count=0, comment_count=0,
        athlete_count=1, photo_count=0, trainer=False, commute=False,
        manual=False, private=False, flagged=False, average_speed=0.0,
        max_speed=0.0, pr_count=0, total_photo_count=0,
        has_kudoed=False, summary_polyline=polyline_lib.encode(pts),
        start_latlng=list(pts[0]), end_latlng=list(pts[-1]))


def _ride(lat, lon, k=0):
    """A short wiggly ride starting at (lat, lon)."""
    return [(lat + i * 0.002, lon + 0.003 * i + 0.001 * math.sin(i + k)) for i in range(15)]


def _project(stops, kind="train") -> Project:
    """A ride at each of *stops* ``(lat, lon)`` on days 1, 3, 5, …, joined by
    a *kind* segment on the day between, ending where the next ride starts."""
    items, activities = [], []
    for n, (lat, lon) in enumerate(stops):
        day = D0 + timedelta(days=2 * n)
        if n:
            plat, plon = stops[n - 1]
            prev_end = _ride(plat, plon, n - 1)[-1]
            items.append(ProjectItem(item_type="segment", segment=ConnectingSegment(
                id=f"s{n}", segment_type=kind,
                start=SegmentEndpoint(*prev_end), end=SegmentEndpoint(lat, lon),
                date=(day - timedelta(days=1)).isoformat())))
        a = _activity(n + 1, day, _ride(lat, lon, n))
        activities.append(a)
        items.append(ProjectItem(item_type="activity", activity_id=a.id))
    return Project(name="Trip", items=items, activities=activities)


def _two_clusters() -> Project:
    """Three rides in the Alps, a train, three rides around Paris."""
    return _project([(45.0, 6.0), (45.05, 6.1), (45.1, 6.2),
                     (48.85, 2.35), (48.86, 2.4), (48.87, 2.3)])


ALPS = [D0, D0 + timedelta(days=2), D0 + timedelta(days=4)]


def _pacific() -> Project:
    """Tokyo, a flight over the ±180° meridian, Los Angeles."""
    return _project([(35.68, 139.69), (34.05, -118.24)], kind="flight")


def _round_the_world() -> Project:
    """Sydney → Singapore → London → New York, flying between them."""
    return _project([(-33.87, 151.21), (1.35, 103.82), (51.51, -0.13), (40.71, -74.01)],
                    kind="flight")


def _opts(days, framing="selection", context="none", paced=PACED[0]) -> VideoOptions:
    return VideoOptions(days=days, framing=framing, context=context, **paced)


def _keys(legs):
    return [(leg.kind, leg.ref) for leg in legs]


def _points(legs):
    return [p for leg in legs for p in leg.points()]


def _in_box(box, points) -> bool:
    x0, y0, x1, y1 = box
    eps = 1e-12
    return all(x0 - eps <= x <= x1 + eps and y0 - eps <= y <= y1 + eps
               for x, y in (lonlat_to_world(lon, lat) for lon, lat in points))


# ── Convention 1: no new option, no change ──────────────────────────────────

@pytest.mark.parametrize("paced", PACED)
@pytest.mark.parametrize("days", [None, ALPS, [D0 + timedelta(days=6)]])
def test_without_the_new_options_the_timeline_is_todays(paced, days):
    project = _two_clusters()
    got = timeline_for_options(project, VideoOptions(days=days, **paced))
    scope = None if days is None else set(days)
    legset = build_legs(project, None, scope)
    if "length_s" in paced:
        expected = build_timeline(legset, 30, start_date=D0)
    else:
        axis = day_axis(legset.legs, scope)
        expected = build_per_day_timeline(legset, axis, real_time_length(len(axis), 1.0),
                                          start_date=D0)
    assert got.frame_box is None and got.context == ()
    assert got.legs == expected.legs and got.total_s == expected.total_s
    for n in range(int(round(got.total_s * FPS))):
        assert got.sample(n / FPS) == expected.sample(n / FPS)
    assert overview(got, HD) == overview(expected, HD)


# ── framing ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("paced", PACED)
def test_trip_framing_zooms_out_to_hold_the_whole_trip(paced):
    project = _two_clusters()
    selection = timeline_for_options(project, _opts(ALPS, paced=paced))
    trip = timeline_for_options(project, _opts(ALPS, "trip", paced=paced))
    assert overview(trip, HD)[2] < overview(selection, HD)[2]
    every = _points(build_legs(project).legs)
    assert _in_box(trip.frame_box, every)
    # Only the selection animates; nothing is drawn of the rest.
    assert _keys(trip.legs) == _keys(selection.legs) and trip.context == ()


def test_the_overview_path_is_one_shot_of_the_whole_trip():
    project = _two_clusters()
    tl = timeline_for_options(project, _opts(ALPS, "trip"))
    shots = set(camera_path(tl, FPS, HD, "overview"))
    assert len(shots) == 1
    (shot,) = shots
    view = viewport_bounds(shot.lon, shot.lat, shot.zoom, HD)
    for lon, lat in _points(build_legs(project).legs):
        assert view["west"] <= lon <= view["east"] and view["south"] <= lat <= view["north"]
    # The selection framing leaves Paris out.
    sel = camera_path(timeline_for_options(project, _opts(ALPS)), FPS, HD, "overview")[0]
    assert viewport_bounds(sel.lon, sel.lat, sel.zoom, HD)["north"] < 48.0


# ── context ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("paced", PACED)
@pytest.mark.parametrize("framing", ["selection", "trip"])
def test_faded_context_is_exactly_the_legs_off_the_selected_days(paced, framing):
    project = _two_clusters()
    days = [D0 + timedelta(days=2), D0 + timedelta(days=8)]
    tl = timeline_for_options(project, _opts(days, framing, "faded", paced))
    on = item_days(project)
    full = build_legs(project).legs
    assert _keys(tl.context) == [k for k in _keys(full) if on[k] not in days]
    assert _keys(tl.legs) == _keys(build_legs(project, None, set(days)).legs)
    assert (tl.frame_box is None) == (framing == "selection")


def test_the_context_meets_a_selection_past_the_antimeridian():
    # Selected: Los Angeles, after the crossing. Alone it is unwrapped near
    # -118°; Tokyo, before the crossing, is drawn from the trip at +139°.
    project = _pacific()
    la = [D0 + timedelta(days=2)]
    assert build_legs(project, None, set(la)).legs[0].point(0)[0] < 0
    tl = timeline_for_options(project, _opts(la, "trip", "faded"))
    sel = [lon for lon, _ in _points(tl.legs)]
    centre = (min(sel) + max(sel)) / 2
    assert tl.context and all(abs(lon - centre) < 180 for lon, _ in _points(tl.context))
    x0, _, x1, _ = tl.frame_box
    assert x1 - x0 < 0.5


@pytest.mark.parametrize("paced", PACED)
def test_a_round_the_world_selection_shares_the_trips_unwrapping(paced):
    # Review R1-2: Sydney and New York selected. Alone, New York is unwrapped
    # from Sydney (+286°); on the trip it is reached westward (-74°).
    project = _round_the_world()
    days = [D0, D0 + timedelta(days=6)]
    alone = build_legs(project, None, set(days)).legs
    assert alone[-1].point(0)[0] > 180
    tl = timeline_for_options(project, _opts(days, "trip", "faded", paced))
    full = {(leg.kind, leg.ref): leg for leg in build_legs(project).legs}
    for leg in tl.legs:
        assert leg.coords == full[(leg.kind, leg.ref)].coords
    new_york = next(leg for leg in tl.legs if leg.ref == 4)
    flight_in = next(leg for leg in tl.context if leg.ref == "s3")
    (lon0, lat0), (lon1, lat1) = flight_in.point(-1), new_york.point(0)
    assert abs(lon0 - lon1) < 1e-3 and abs(lat0 - lat1) < 1e-3
    x0, _, x1, _ = tl.frame_box
    assert x1 - x0 < 1.0
    assert _in_box(tl.frame_box, _points(tl.legs) + _points(tl.context))


# ── the client's box (D5) ────────────────────────────────────────────────────

def test_trip_bounds_widen_the_box_only_when_given():
    project = _two_clusters()
    plain = timeline_for_options(project, _opts(ALPS, "trip")).frame_box
    far = TripBounds(west=20.0, south=50.0, east=25.0, north=55.0)
    wide = timeline_for_options(project, _opts(ALPS, "trip"), trip_bounds=far).frame_box
    assert wide[2] > plain[2] and wide[1] < plain[1]
    assert wide[0] == plain[0] and wide[3] == plain[3]
    # Inside the trip's box, it changes nothing.
    inside = TripBounds(west=3.0, south=46.0, east=4.0, north=47.0)
    assert timeline_for_options(project, _opts(ALPS, "trip"),
                                trip_bounds=inside).frame_box == plain
    # The selection framing ignores it.
    assert timeline_for_options(project, _opts(ALPS), trip_bounds=far).frame_box is None


@pytest.mark.parametrize("turns", [1, -1])
def test_trip_bounds_a_world_off_are_shifted_back(turns):
    project = _two_clusters()
    far = TripBounds(west=20.0, south=50.0, east=25.0, north=55.0)
    off = TripBounds(west=20.0 + 360 * turns, south=50.0, east=25.0 + 360 * turns, north=55.0)
    want = timeline_for_options(project, _opts(ALPS, "trip"), trip_bounds=far).frame_box
    got = timeline_for_options(project, _opts(ALPS, "trip"), trip_bounds=off).frame_box
    assert got == pytest.approx(want, abs=1e-12)


def test_trip_bounds_parse():
    b = TripBounds.parse({"west": -10, "south": 40.5, "east": 350, "north": 60})
    assert b == TripBounds(-10.0, 40.5, 350.0, 60.0)
    assert all(type(v) is float for v in (b.west, b.south, b.east, b.north))
    TripBounds.parse({"west": -540, "south": -90, "east": -180, "north": 90})


GOOD = {"west": 1.2345, "south": 2.3456, "east": 3.4567, "north": 4.5678}


@pytest.mark.parametrize("bad", [
    {**GOOD, "west": float("nan")},
    {**GOOD, "north": float("inf")},
    {**GOOD, "south": 5.6789},                       # south > north
    {**GOOD, "west": 3.9876},                        # west > east
    {**GOOD, "west": -200.1234, "east": 160.4321},   # 360.56° wide
    {**GOOD, "north": 90.4321},
    {**GOOD, "south": -91.2345, "north": 4.5678},
    {**GOOD, "west": -540.5432},
    {**GOOD, "east": 541.2345, "west": 400.1234},
    {k: v for k, v in GOOD.items() if k != "east"},
    {**GOOD, "south": True},
    {**GOOD, "south": "2.3456"},
    {**GOOD, "north": None},
])
def test_bad_trip_bounds_are_refused_without_their_values(bad):
    with pytest.raises(ValueError) as info:
        TripBounds.parse(bad)
    message = str(info.value)
    for value in bad.values():
        if isinstance(value, (float, str)):
            assert str(value) not in message


def test_trip_bounds_must_be_an_object():
    with pytest.raises(ValueError):
        TripBounds.parse([1, 2, 3, 4])
