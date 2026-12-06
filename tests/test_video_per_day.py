"""Real-time pacing: the day axis, per-day timing and idle rest days
(docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md, U3: D3, D4, D5, D6).
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from src.models.activity import Activity
from src.models.journal import JournalEntry
from src.models.project import ConnectingSegment, Project, ProjectItem, SegmentEndpoint
from src.video.legs import Leg, LegSet, flat_coords, prefix_km
from src.video.options import VideoOptions, timeline_for_options
from src.video.pacing import MIN_CLIP_S, card_times, day_spans, per_day_clips
from src.video.timeline import (
    NoDates,
    NothingToAnimate,
    build_per_day_timeline,
    day_axis,
)

FPS = 30
D0 = date(2026, 5, 1)


# ── builders ─────────────────────────────────────────────────────────────────

def _activity(id, day: date, *, moving_time=3600, type="Ride", lon=None) -> Activity:
    when = datetime(day.year, day.month, day.day, 9, 0)
    lon = 6.0 + id * 0.05 if lon is None else lon
    return Activity(
        id=id, name=f"act {id}", type=type, distance=20_000.0,
        moving_time=moving_time, elapsed_time=moving_time + 400,
        total_elevation_gain=0.0, start_date=when, start_date_local=when,
        timezone="UTC", achievement_count=0, kudos_count=0, comment_count=0,
        athlete_count=1, photo_count=0, trainer=False, commute=False,
        manual=False, private=False, flagged=False, average_speed=0.0,
        max_speed=0.0, pr_count=0, total_photo_count=0,
        has_kudoed=False, summary_polyline=None,
        start_latlng=[45.0, lon], end_latlng=[45.1, lon + 0.04])


def _segment(id, day=None, n=0) -> ConnectingSegment:
    return ConnectingSegment(id=id, segment_type="train",
                             start=SegmentEndpoint(46.0 + n, 7.0),
                             end=SegmentEndpoint(46.5 + n, 7.5),
                             date=day.isoformat() if day else None)


def _project(*things, trip_start=None) -> Project:
    items, activities = [], []
    for t in things:
        if isinstance(t, Activity):
            activities.append(t)
            items.append(ProjectItem(item_type="activity", activity_id=t.id))
        elif isinstance(t, JournalEntry):
            items.append(ProjectItem(item_type="journal", journal=t))
        else:
            items.append(ProjectItem(item_type="segment", segment=t))
    return Project(name="Trip", items=items, activities=activities, trip_start=trip_start)


def _per_day(project, s=1.0, days=None, fps=FPS):
    options = VideoOptions(pacing="per_day", seconds_per_day=s, days=days)
    return timeline_for_options(project, options, fps=fps)


def _clip_states(tl):
    return [st for st in (tl.sample(n / tl.fps) for n in range(int(round(tl.total_s * tl.fps))))
            if st.kind == "clip"]


def _leg(i, day, real_s=3600.0) -> Leg:
    coords = flat_coords(((i * 0.1, 45.0), (i * 0.1 + 0.05, 45.02)))
    cum = prefix_km(coords)
    return Leg(index=i, kind="activity", ref=i, label=f"leg {i}", mode="ride",
               coords=coords, cum_km=cum, km=cum[-1], real_s=real_s, speed_kmh=20.0, date=day)


def _thirty_days() -> Project:
    """Rides on days 1, 2, 5, 10, 20 and 30: rest days in between."""
    return _project(*(_activity(k + 1, D0 + timedelta(days=k)) for k in (0, 1, 4, 9, 19, 29)))


# ── length and day starts ────────────────────────────────────────────────────

def test_thirty_days_at_one_second_is_thirty_seconds_plus_cards():
    tl = _per_day(_thirty_days())
    title_s, end_s = card_times(30.0)
    assert tl.total_s == pytest.approx(30.0 + title_s + end_s)
    assert (tl.title_s, tl.end_s) == pytest.approx((title_s, end_s))
    assert tl.clips_end_s - tl.title_s == pytest.approx(30.0)


def test_day_k_starts_at_title_plus_k_seconds():
    tl = _per_day(_thirty_days())
    states = [tl.sample(n / FPS) for n in range(int(round(tl.total_s * FPS)))]
    for k in range(30):
        first = next(n for n, st in enumerate(states)
                     if st.kind == "clip" and st.date == D0 + timedelta(days=k))
        assert abs(first / FPS - (tl.title_s + k)) <= 1.0 / FPS
        assert states[first].day == k + 1


def test_a_day_with_one_leg_runs_on_a_linear_clock():
    tl = _per_day(_thirty_days())
    leg = tl.legs[0]
    # Day 1 is the first ride alone: half its day is half its distance.
    st = tl.sample(tl.title_s + 0.5)
    assert st.km_by_mode["ride"] == pytest.approx(leg.km * 0.5, rel=1e-6)
    assert not tl.clips[0].subs[0].instant


# ── rest days ────────────────────────────────────────────────────────────────

def test_rest_day_is_idle_with_its_own_date_and_a_still_marker():
    tl = _per_day(_thirty_days())
    rest = D0 + timedelta(days=2)              # between the rides of days 2 and 5
    during = [st for st in _clip_states(tl) if st.date == rest]
    assert len(during) >= FPS - 1
    assert all(st.idle for st in during)
    assert all(st.speed_kmh == 0.0 for st in during)
    assert all(st.day == 3 for st in during)
    assert {(st.lon, st.lat) for st in during} == {(during[0].lon, during[0].lat)}
    assert {sum(st.km_by_mode.values()) for st in during} == {
        sum(during[0].km_by_mode.values())}
    # Held where the ride of day 2 ended, everything of day 2 travelled.
    day2 = tl.legs[1]
    assert (during[0].lon, during[0].lat) == pytest.approx(day2.point(-1))
    assert during[0].km_by_mode["ride"] == pytest.approx(tl.legs[0].km + day2.km)
    assert during[0].date_label.startswith("Day 3 · 3 May 2026")


def test_moving_days_are_not_idle():
    tl = _per_day(_thirty_days())
    ride_days = {leg.date for leg in tl.legs}
    for st in _clip_states(tl):
        assert st.idle == (st.date not in ride_days)


def test_a_leading_rest_day_holds_the_first_leg_start():
    p = _project(_activity(1, D0 + timedelta(days=1)), _activity(2, D0 + timedelta(days=2)),
                 trip_start=D0.isoformat())
    tl = _per_day(p, s=4.0, days={D0, D0 + timedelta(days=1), D0 + timedelta(days=2)})
    first = tl.sample(tl.title_s + 1.0)
    assert first.idle and first.date == D0 and first.day == 1
    assert (first.lon, first.lat) == pytest.approx(tl.legs[0].point(0))
    assert sum(first.km_by_mode.values()) == 0.0
    # The idle span belongs to clip 0.
    assert tl.clips[0].subs[0].idle


# ── inside a day ─────────────────────────────────────────────────────────────

def test_legs_of_one_day_share_it_by_real_duration():
    p = _project(_activity(1, D0, moving_time=3600), _activity(2, D0, moving_time=3 * 3600),
                 _activity(3, D0 + timedelta(days=1)))
    tl = _per_day(p, s=10.0)
    subs = [sub for clip in tl.clips for sub in clip.subs]
    assert [sub.leg.ref for sub in subs] == [1, 2, 3]
    assert subs[0].end_s - subs[0].start_s == pytest.approx(2.5)
    assert subs[1].end_s - subs[1].start_s == pytest.approx(7.5)


def test_legs_with_no_real_duration_share_their_day_evenly():
    spans = day_spans([_leg(0, D0, 0.0), _leg(1, D0, 0.0)], [D0], 3.0)
    assert [s.duration_s for s in spans] == [1.5, 1.5]


def test_a_leg_off_the_axis_is_refused():
    with pytest.raises(ValueError):
        day_spans([_leg(0, D0)], [D0 + timedelta(days=1)], 3.0)


# ── selection and day numbering ──────────────────────────────────────────────

def test_selection_jumps_the_days_left_out_and_keeps_their_numbers():
    d1, d2, d3 = D0, D0 + timedelta(days=1), D0 + timedelta(days=2)
    p = _project(_activity(1, d1), _activity(2, d2), _activity(3, d3))
    tl = _per_day(p, days={d1, d3})
    states = _clip_states(tl)
    assert d2 not in {st.date for st in states}
    assert [st.day for st in states][0] == 1 and states[-1].day == 3
    assert {st.day for st in states} == {1, 3}
    # Two days at 1 s are under the 7.5 s minimum: each stretches to 3.75 s.
    assert tl.total_s == pytest.approx(10.0)
    third = next(n for n, st in enumerate(states) if st.day == 3)
    assert third / FPS == pytest.approx(3.75, abs=1.0 / FPS)


def _long_trip(journal_before: bool) -> Project:
    """Rides every day from 1 May to 20 May, no trip_start; with
    *journal_before*, a journal entry on 30 April comes first."""
    things = [JournalEntry(id=1, date="2026-04-30")] if journal_before else []
    things += [_activity(k + 1, D0 + timedelta(days=k)) for k in range(20)]
    return _project(*things)


@pytest.mark.parametrize("pacing", ["fit", "per_day"])
@pytest.mark.parametrize("journal_before", [False, True])
def test_a_selection_keeps_the_app_day_numbers(pacing, journal_before):
    p = _long_trip(journal_before)
    day_one = D0 - timedelta(days=1) if journal_before else D0
    days = {day_one + timedelta(days=n - 1) for n in range(10, 17)}     # app Day 10-16
    if pacing == "fit":
        options = VideoOptions(length_s=30, days=days)
    else:
        options = VideoOptions(pacing="per_day", seconds_per_day=1.0, days=days)
    tl = timeline_for_options(p, options, fps=FPS)
    numbered = {st.day for st in _clip_states(tl)}
    assert numbered == set(range(10, 17))


# ── order and dates ──────────────────────────────────────────────────────────

def test_items_out_of_date_order_play_in_day_order():
    d = [D0 + timedelta(days=k) for k in range(3)]
    p = _project(_activity(1, d[2]), _activity(2, d[0]), _activity(3, d[1]))
    tl = _per_day(p)
    assert [leg.ref for leg in tl.legs] == [2, 3, 1]
    assert [leg.index for leg in tl.legs] == [0, 1, 2]
    dates = [st.date for st in _clip_states(tl)]
    assert dates == sorted(dates)
    # Fit pacing keeps item order.
    fit = timeline_for_options(p, VideoOptions(length_s=30))
    assert [leg.ref for leg in fit.legs] == [1, 2, 3]


def test_a_trip_with_no_dated_leg_has_no_day_axis():
    p = _project(_segment("a", n=0), _segment("b", n=1))
    with pytest.raises(NoDates):
        _per_day(p)
    fit = timeline_for_options(p, VideoOptions(length_s=30))
    assert len(fit.legs) == 2 and fit.sample(fit.title_s + 1).date is None


def test_day_axis():
    legs = [_leg(0, D0 + timedelta(days=3)), _leg(1, D0)]
    assert day_axis(legs) == [D0 + timedelta(days=k) for k in range(4)]
    assert day_axis(legs, {D0 + timedelta(days=9), D0}) == [D0, D0 + timedelta(days=9)]
    with pytest.raises(NoDates):
        day_axis([_leg(0, None)])
    with pytest.raises(NoDates):
        day_axis(legs, set())


def test_day_axis_warns_on_a_span_over_1000_days(caplog):
    legs = [_leg(0, D0), _leg(1, D0 + timedelta(days=1499))]
    with caplog.at_level("WARNING", logger="src.video.timeline"):
        assert len(day_axis(legs)) == 1500
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "1500" in warnings[0].getMessage()
    caplog.clear()
    with caplog.at_level("WARNING", logger="src.video.timeline"):
        day_axis([_leg(0, D0), _leg(1, D0 + timedelta(days=30))])
    assert not caplog.records


def test_a_selection_with_no_leg_has_nothing_to_animate():
    p = _project(_activity(1, D0), _activity(2, D0 + timedelta(days=10)))
    with pytest.raises(NothingToAnimate):
        _per_day(p, days={D0 + timedelta(days=5)})
    with pytest.raises(NothingToAnimate):
        build_per_day_timeline(LegSet((), ()), [D0], 10.0)


# ── the camera's clips ───────────────────────────────────────────────────────

def _busy_trip(n_days: int) -> Project:
    """Every day one to three items of mixed modes and durations; every
    fourth day a rest day."""
    things, aid = [], 0
    for k in range(n_days):
        day = D0 + timedelta(days=k)
        if k % 4 == 3:
            continue
        for j in range(1 + (k * 7) % 3):
            aid += 1
            if (k + j) % 5 == 4:
                things.append(_segment(f"s{aid}", day, n=aid % 7))
            else:
                things.append(_activity(aid, day, moving_time=600 + (aid * 997) % 9000,
                                        type=("Ride", "Hike", "Run")[aid % 3]))
    return _project(*things)


@pytest.mark.parametrize("n_days,s", [(60, 0.5), (30, 1.0), (12, 0.5), (60, 2.0), (3, 0.5)])
def test_no_clip_is_shorter_than_the_minimum_unless_alone(n_days, s):
    tl = _per_day(_busy_trip(n_days), s=s)
    durations = [clip.duration_s for clip in tl.clips]
    if len(durations) > 1:
        assert min(durations) >= MIN_CLIP_S - 1e-9
    # The clips tile the budget and every sub tiles its clip.
    assert tl.clips[0].start_s == pytest.approx(tl.title_s)
    assert tl.clips[-1].end_s == pytest.approx(tl.clips_end_s)
    for clip in tl.clips:
        assert clip.subs[0].start_s == 0.0
        assert clip.subs[-1].end_s == pytest.approx(clip.duration_s)
        for a, b in zip(clip.subs, clip.subs[1:]):
            assert a.end_s == b.start_s
    # Every leg is in exactly one clip, in order.
    assert [leg for clip in tl.clips for leg in clip.clip.legs] == list(tl.legs)


def _moded(i, day, mode) -> Leg:
    return replace(_leg(i, day), mode=mode)


def test_short_clips_merge_into_their_shorter_neighbour_down_to_one():
    legs = [_moded(0, D0, "ride"), _moded(1, D0 + timedelta(days=1), "hike"),
            _moded(2, D0 + timedelta(days=3), "run")]
    axis = [D0 + timedelta(days=k) for k in range(4)]
    spans = day_spans(legs, axis, 2.0)
    # Three clips of 0.5, 1.0 (the hike and the rest day after it) and 0.5 s:
    # the first merges right, then the last left, leaving one clip.
    groups = per_day_clips(legs, spans, 10)
    assert len(groups) == 1
    clip, part = groups[0]
    assert list(clip.legs) == legs
    assert part == tuple(spans)


def test_an_idle_span_joins_the_clip_before_it():
    legs = [_moded(0, D0, "ride"), _moded(1, D0 + timedelta(days=4), "hike")]
    axis = [D0 + timedelta(days=k) for k in range(5)]
    groups = per_day_clips(legs, day_spans(legs, axis, 10.0), 10)
    assert [len(part) for _, part in groups] == [4, 1]
    assert [s.leg is None for s in groups[0][1]] == [False, True, True, True]
