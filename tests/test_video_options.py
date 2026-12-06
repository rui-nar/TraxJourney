"""The video's options, its real-time length and the one timeline builder
(docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md, U3: D3, D6, D10).
"""
from __future__ import annotations

import subprocess
import sys
from datetime import date, datetime, timedelta

import polyline as polyline_lib
import pytest

from src.models.activity import Activity
from src.models.memory import Memory
from src.models.project import ConnectingSegment, Project, ProjectItem, SegmentEndpoint
from src.video.options import (
    DaysOutsideTrip,
    MAX_DAYS,
    MAX_LENGTH_S,
    REAL_TIME_STEPS,
    VideoOptions,
    VideoTooLong,
    real_time_length,
    real_time_lengths,
    timeline_for_options,
)
from src.video.pacing import budget_for_length, card_times
from src.video.timeline import timeline_for_project

D0 = date(2026, 5, 1)


def _activity(id, day: date, *, type="Ride", moving_time=3600, polyline=None) -> Activity:
    when = datetime(day.year, day.month, day.day, 9, 0)
    return Activity(
        id=id, name=f"act {id}", type=type, distance=5_000.0 + 700.0 * id,
        moving_time=moving_time, elapsed_time=moving_time + 400,
        total_elevation_gain=0.0, start_date=when, start_date_local=when,
        timezone="UTC", achievement_count=0, kudos_count=0, comment_count=0,
        athlete_count=1, photo_count=0, trainer=False, commute=False,
        manual=False, private=False, flagged=False, average_speed=0.0,
        max_speed=0.0, pr_count=0, total_photo_count=0,
        has_kudoed=False, summary_polyline=polyline,
        start_latlng=[45.0, 6.0 + id * 0.05], end_latlng=[45.1, 6.04 + id * 0.05])


def _trip(n_days: int = 10, *, trip_start=None, memory_before=False) -> Project:
    """A ride every other day plus a train on some, mixed durations."""
    items, activities = [], []
    if memory_before:
        items.append(ProjectItem(item_type="memory",
                                 memory=Memory(id=1, date=(D0 - timedelta(days=2)).isoformat())))
    for k in range(0, n_days, 2):
        day = D0 + timedelta(days=k)
        pts = [(45.0 + k * 0.01 + i * 0.001, 6.0 + i * 0.002) for i in range(20)]
        a = _activity(k + 1, day, moving_time=900 + 400 * k, polyline=polyline_lib.encode(pts))
        activities.append(a)
        items.append(ProjectItem(item_type="activity", activity_id=a.id))
        if k % 4 == 2:
            items.append(ProjectItem(item_type="segment", segment=ConnectingSegment(
                id=f"t{k}", segment_type="train", start=SegmentEndpoint(45.2, 6.1),
                end=SegmentEndpoint(46.0, 7.0), date=day.isoformat())))
    return Project(name="Trip", items=items, activities=activities, trip_start=trip_start)


# ── the request ──────────────────────────────────────────────────────────────

def test_missing_keys_mean_fit_and_the_full_trip():
    opts = VideoOptions.from_request({"length_s": 30, "width": 1920, "camera": "variable"})
    assert opts == VideoOptions(length_s=30.0)
    assert (opts.pacing, opts.seconds_per_day, opts.days) == ("fit", None, None)
    # An old-shape request stores what it always did, plus the pacing.
    assert opts.to_request() == {"length_s": 30, "pacing": "fit"}
    assert isinstance(opts.to_request()["length_s"], int)


def test_request_round_trips():
    opts = VideoOptions(length_s=47.5, pacing="per_day", seconds_per_day=1,
                        days=["2026-05-03", date(2026, 5, 1), "2026-05-03"])
    assert opts.days == (date(2026, 5, 1), date(2026, 5, 3))
    assert opts.seconds_per_day == 1.0
    stored = opts.to_request()
    assert stored == {"length_s": 47.5, "pacing": "per_day", "seconds_per_day": 1.0,
                      "days": ["2026-05-01", "2026-05-03"]}
    assert VideoOptions.from_request(stored) == opts
    fit_selection = VideoOptions(length_s=10, days=[D0])
    assert fit_selection.to_request() == {"length_s": 10, "pacing": "fit",
                                          "days": ["2026-05-01"]}


@pytest.mark.parametrize("request_dict", [
    {"length_s": 30, "pacing": "slow"},
    {"pacing": "per_day"},                                        # no seconds_per_day
    {"pacing": "per_day", "seconds_per_day": 0.7},                # off step
    {"pacing": "per_day", "seconds_per_day": 10.5},               # over the top step
    {"pacing": "per_day", "seconds_per_day": True},
    {"pacing": "per_day", "seconds_per_day": "1.0"},
    {"length_s": 30, "seconds_per_day": 1.0},                     # with fit
    {"pacing": "fit"},                                            # fit with no length
    {"length_s": 30, "days": ["2026-13-01"]},
    {"length_s": 30, "days": [20260501]},
    {"length_s": 30, "days": [(D0 + timedelta(days=k)).isoformat()
                              for k in range(MAX_DAYS + 1)]},
])
def test_bad_options_are_refused(request_dict):
    with pytest.raises(ValueError):
        VideoOptions.from_request(request_dict)


def test_overview_options_round_trip():
    # VIDEO_OVERVIEW_FRAMING_PLAN D1: stored only when not the default.
    defaults = VideoOptions.from_request({"length_s": 30, "days": ["2026-05-01"]})
    assert (defaults.framing, defaults.context) == ("selection", "none")
    assert defaults.to_request() == {"length_s": 30, "pacing": "fit", "days": ["2026-05-01"]}
    explicit = VideoOptions.from_request({"length_s": 30, "days": ["2026-05-01"],
                                          "overview_framing": "selection",
                                          "overview_context": "none"})
    assert explicit == defaults and explicit.to_request() == defaults.to_request()
    for framing, context in [("trip", "none"), ("selection", "faded"), ("trip", "faded")]:
        opts = VideoOptions(length_s=30, days=[D0], framing=framing, context=context)
        stored = opts.to_request()
        assert stored.get("overview_framing", "selection") == framing
        assert stored.get("overview_context", "none") == context
        assert ("overview_framing" in stored) == (framing != "selection")
        assert ("overview_context" in stored) == (context != "none")
        assert VideoOptions.from_request(stored) == opts


@pytest.mark.parametrize("request_dict", [
    {"length_s": 30, "overview_framing": "trip"},                 # no days
    {"length_s": 30, "overview_context": "faded"},                # no days
    {"length_s": 30, "days": ["2026-05-01"], "overview_framing": "world"},
    {"length_s": 30, "days": ["2026-05-01"], "overview_context": "dim"},
    {"length_s": 30, "days": ["2026-05-01"], "overview_framing": True},
])
def test_bad_overview_options_are_refused(request_dict):
    with pytest.raises(ValueError):
        VideoOptions.from_request(request_dict)


def test_steps_and_the_cap():
    assert REAL_TIME_STEPS[0] == 0.5 and REAL_TIME_STEPS[-1] == 10.0
    assert len(REAL_TIME_STEPS) == 20
    assert MAX_LENGTH_S == 180
    VideoOptions(length_s=30, days=[(D0 + timedelta(days=k)).isoformat()
                                     for k in range(MAX_DAYS)])


# ── the real-time length ─────────────────────────────────────────────────────

def test_real_time_length_is_the_days_plus_their_cards():
    title_s, end_s = card_times(30.0)
    assert real_time_length(30, 1.0) == pytest.approx(30.0 + title_s + end_s)
    assert real_time_length(47, 1.0) == pytest.approx(52.5)
    # The days' budget is the clip budget of the length.
    for n in (1, 5, 13, 30, 100):
        for s in REAL_TIME_STEPS:
            total = real_time_length(n, s)
            assert budget_for_length(total) == pytest.approx(max(n * s, 7.5), abs=1e-3)


def test_real_time_length_has_a_ten_second_minimum():
    assert real_time_length(2, 0.5) == 10.0
    assert real_time_length(1, 7.5) == 10.0
    assert real_time_length(1, 8.0) > 10.0


def test_real_time_length_over_the_cap():
    assert real_time_length(18, 10.0) > MAX_LENGTH_S
    assert real_time_length(174, 1.0) == 179.5
    assert real_time_length(175, 1.0) > MAX_LENGTH_S


def test_real_time_lengths_for_the_plan():
    lengths = real_time_lengths(18)
    assert list(lengths) == [f"{s:.1f}" for s in REAL_TIME_STEPS]
    assert lengths["1.0"] == pytest.approx(18.0 + 2.4 + 3.0)
    assert lengths["1.0"] == real_time_length(18, 1.0)
    assert lengths["10.0"] is None
    assert lengths["9.5"] == real_time_length(18, 9.5) <= MAX_LENGTH_S
    assert set(real_time_lengths(0).values()) == {None}


# ── the one builder ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("length", [10, 30, 60, 90])
@pytest.mark.parametrize("trip_start,memory_before", [(None, False), ("2026-04-20", False),
                                                      (None, True)])
def test_fit_equals_timeline_for_project_sample_for_sample(length, trip_start, memory_before):
    project = _trip(12, trip_start=trip_start, memory_before=memory_before)
    expected = timeline_for_project(project, length)
    got = timeline_for_options(project, VideoOptions.from_request({"length_s": length}))
    assert got.total_s == expected.total_s
    assert [c.duration_s for c in got.clips] == [c.duration_s for c in expected.clips]
    for n in range(int(round(length * 30))):
        assert got.sample(n / 30) == expected.sample(n / 30)


def test_day_one_is_the_apps_day_one():
    # A memory two days before the first ride: that ride is Day 3.
    tl = timeline_for_project(_trip(4, memory_before=True), 30)
    assert tl.sample(tl.title_s + 0.1).day == 3
    per_day = timeline_for_options(_trip(4, memory_before=True),
                                   VideoOptions(pacing="per_day", seconds_per_day=1.0))
    assert per_day.sample(per_day.title_s + 0.1).day == 3


def test_per_day_length_comes_from_the_day_axis():
    project = _trip(10)            # rides on days 1, 3, 5, 7, 9: a 9-day axis
    tl = timeline_for_options(project, VideoOptions(pacing="per_day", seconds_per_day=2.0))
    assert tl.total_s == real_time_length(9, 2.0)
    # A stored length is never trusted: the worker recomputes it.
    again = timeline_for_options(project, VideoOptions(length_s=999, pacing="per_day",
                                                       seconds_per_day=2.0))
    assert again.total_s == tl.total_s


def test_per_day_over_the_cap_is_refused():
    with pytest.raises(VideoTooLong):
        timeline_for_options(_trip(20), VideoOptions(pacing="per_day", seconds_per_day=10.0))


# ── a selection stays inside the trip ───────────────────────────────────────

PACED = [dict(length_s=30), dict(pacing="per_day", seconds_per_day=1.0)]


@pytest.mark.parametrize("paced", PACED)
def test_days_before_the_trip_are_refused_and_named(paced):
    # The G1 bench on val: a list starting before day one gave the empty days
    # screen time, numbered "Day -58" (2026-12-04).
    before = [D0 - timedelta(days=2), D0 - timedelta(days=1)]
    with pytest.raises(DaysOutsideTrip) as info:
        timeline_for_options(_trip(10), VideoOptions(days=[*before, D0], **paced))
    assert info.value.days == tuple(before)
    assert "2026-04-29" in str(info.value) and "2026-05-01" not in str(info.value)


@pytest.mark.parametrize("paced", PACED)
def test_a_day_after_the_trip_is_refused(paced):
    last = D0 + timedelta(days=8)                  # _trip(10)'s last ride
    with pytest.raises(DaysOutsideTrip) as info:
        timeline_for_options(_trip(10), VideoOptions(days=[last, last + timedelta(days=1)],
                                                     **paced))
    assert info.value.days == (last + timedelta(days=1),)


def test_rest_days_inside_the_trip_are_kept():
    tl = timeline_for_options(_trip(10), VideoOptions(pacing="per_day", seconds_per_day=1.0,
                                                      days=[D0, D0 + timedelta(days=1)]))
    assert tl.total_s == real_time_length(2, 1.0)


def test_the_span_runs_from_trip_start_and_from_a_memory():
    # A trip_start before the first ride, and a memory two days before it,
    # both open their days to a selection, numbered from the app's day one.
    with_start = _trip(4, trip_start="2026-04-20")
    tl = timeline_for_options(with_start, VideoOptions(
        pacing="per_day", seconds_per_day=1.0, days=[date(2026, 4, 25), D0]))
    assert tl.sample(tl.title_s + 0.1).day == 6
    with_memory = _trip(4, memory_before=True)
    timeline_for_options(with_memory, VideoOptions(
        pacing="per_day", seconds_per_day=1.0, days=[D0 - timedelta(days=2), D0]))
    with pytest.raises(DaysOutsideTrip):
        timeline_for_options(with_memory, VideoOptions(
            pacing="per_day", seconds_per_day=1.0, days=[D0 - timedelta(days=3), D0]))


def test_an_items_day_past_an_earlier_trip_end_is_kept():
    # The map highlights every item's day, so a selection can hold one past
    # an explicit trip_end; refusing it would refuse a selection the app made.
    project = _trip(10)
    project.trip_end = (D0 + timedelta(days=2)).isoformat()
    last = D0 + timedelta(days=8)
    timeline_for_options(project, VideoOptions(length_s=30, days=[last]))
    with pytest.raises(DaysOutsideTrip):
        timeline_for_options(project, VideoOptions(length_s=30,
                                                   days=[last + timedelta(days=1)]))


def test_options_import_no_framework():
    code = ("import sys, src.video.options\n"
            "bad = [m for m in ('fastapi', 'PIL', 'sqlalchemy', 'sqlmodel', 'models.db',"
            " 'requests') if m in sys.modules]\n"
            "print(','.join(bad))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True)
    assert out.stdout.strip() == ""
