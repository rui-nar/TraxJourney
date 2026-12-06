"""Item days, the selection filter in ``build_legs`` and the trip's day 1
(docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md, U2: D7, D8).

The day rule is pinned by ``tests/fixtures/day_index_cases.json``, which the
client's ``flutter_client/test/day_index_cases_test.dart`` replays through the
map's ``buildDayIndex``: the server and the map put every item on the same day.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

from src.models.activity import Activity
from src.models.encounter import Encounter
from src.models.journal import JournalEntry
from src.models.memory import Memory
from src.models.project import ConnectingSegment, DayMeta, Project, ProjectItem, SegmentEndpoint
from src.utils.trip_span import trip_day_one, trip_span
from src.video.legs import build_legs, item_days

ENVELOPE = "v1.d3JhcHBlZA.Y2lwaGVy"

_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "day_index_cases.json").read_text(encoding="utf-8")
)["cases"]


# ── builders ─────────────────────────────────────────────────────────────────

def _activity(id, when: datetime, *, track=True, polyline=None) -> Activity:
    lat = 45.0 + id * 0.01
    return Activity(
        id=id, name=f"act {id}", type="Ride", distance=20_000.0,
        moving_time=3600, elapsed_time=4000,
        total_elevation_gain=0.0, start_date=when, start_date_local=when,
        timezone="UTC", achievement_count=0, kudos_count=0, comment_count=0,
        athlete_count=1, photo_count=0, trainer=False, commute=False,
        manual=False, private=False, flagged=False, average_speed=0.0,
        max_speed=0.0, pr_count=0, total_photo_count=0,
        has_kudoed=False, summary_polyline=polyline,
        start_latlng=[lat, 6.0] if track else None,
        end_latlng=[lat + 0.1, 6.1] if track else None)


def _segment(id, day=None, n=0) -> ConnectingSegment:
    return ConnectingSegment(id=id, segment_type="train",
                             start=SegmentEndpoint(46.0 + n, 7.0), end=SegmentEndpoint(46.5 + n, 7.5),
                             date=day)


def _from_case(case) -> Project:
    """The fixture's client-shaped trip as a server ``Project``."""
    activities = [_activity(a["id"], datetime.fromisoformat(a["start_date_local"]),
                            track=a.get("track", True))
                  for a in case["activities"]]
    items = []
    for n, raw in enumerate(case["items"]):
        kind = raw["item_type"]
        if kind == "activity":
            items.append(ProjectItem(item_type="activity", activity_id=raw["activity_id"]))
        elif kind == "segment":
            body = raw["segment"]
            items.append(ProjectItem(item_type="segment",
                                     segment=_segment(body["id"], body.get("date"), n)))
        else:
            body = raw[kind]
            model = {"memory": Memory, "journal": JournalEntry, "encounter": Encounter}[kind]
            items.append(ProjectItem(item_type=kind,
                                     **{kind: model(id=body["id"], date=body["date"])}))
    return Project(name="Trip", items=items, activities=activities)


def _key(raw: str):
    kind, ref = raw.split(":", 1)
    return (kind, int(ref) if kind == "activity" else ref)


def _expected(case):
    return {_key(k): date.fromisoformat(v) for k, v in case["expected"].items() if v is not None}


# ── the shared day rule ──────────────────────────────────────────────────────

@pytest.mark.parametrize("case", _CASES, ids=[c["name"] for c in _CASES])
def test_item_days_match_the_map(case):
    assert item_days(_from_case(case)) == _expected(case)


@pytest.mark.parametrize("case", _CASES, ids=[c["name"] for c in _CASES])
def test_leg_dates_follow_the_item_days(case):
    legs = build_legs(_from_case(case)).legs
    assert [leg.date.isoformat() for leg in legs] == case["leg_dates"]


def test_fixture_has_the_cases_the_plan_names():
    assert len(_CASES) >= 7
    names = " ".join(c["name"] for c in _CASES)
    for needle in ("skipped dated activity", "after a dated segment", "leading undated",
                   "only a segment", "same day", "empty"):
        assert needle in names


# ── the selection filter ─────────────────────────────────────────────────────

def _case(name_part: str):
    return next(c for c in _CASES if name_part in c["name"])


def test_days_keep_whole_days_by_the_map_rule():
    project = _from_case(_case("after a dated segment"))
    legs = build_legs(project, days={date(2026, 5, 3)}).legs
    # The undated transfer is on the train's day, so a 3 May selection draws it.
    assert [leg.ref for leg in legs] == ["train", "transfer"]
    assert [leg.index for leg in legs] == [0, 1]
    assert {leg.date for leg in legs} == {date(2026, 5, 3)}


def test_non_consecutive_days_are_drawn_back_to_back():
    project = _from_case(_case("after a dated segment"))
    legs = build_legs(project, days={date(2026, 5, 1), date(2026, 5, 4)}).legs
    assert [leg.ref for leg in legs] == [1, 2]
    assert [leg.index for leg in legs] == [0, 1]


def test_items_on_no_day_are_never_selected():
    project = _from_case(_case("leading undated"))
    legset = build_legs(project, days={date(2026, 5, 3)})
    # The leading segment would be back-filled to 3 May in a full-trip video,
    # but the map highlights it on no day, so a selection leaves it out — and
    # the missing activity 7 is not reported as skipped either.
    assert [leg.ref for leg in legset.legs] == [1]
    assert legset.skipped == ()


def test_items_outside_the_selection_are_not_skipped():
    """An encrypted activity on an unselected day is not the video's concern:
    it must not show up as skipped (and so in the consent list, D9)."""
    project = Project(name="Trip", activities=[
        _activity(1, datetime(2026, 5, 1, 9)),
        _activity(2, datetime(2026, 5, 2, 9), polyline=ENVELOPE),
    ], items=[ProjectItem(item_type="activity", activity_id=1),
              ProjectItem(item_type="activity", activity_id=2)])
    assert [s.ref for s in build_legs(project).skipped] == [2]
    legset = build_legs(project, days={date(2026, 5, 1)})
    assert [leg.ref for leg in legset.legs] == [1]
    assert legset.skipped == ()


def test_an_empty_or_unknown_selection_draws_nothing():
    project = _from_case(_case("dated items keep"))
    assert build_legs(project, days=set()).legs == ()
    assert build_legs(project, days={date(2030, 1, 1)}).legs == ()


# ── day 1 ────────────────────────────────────────────────────────────────────

def _ride_trip(**kw) -> Project:
    return Project(name="Trip", activities=[_activity(1, datetime(2026, 5, 10, 9))],
                   items=[ProjectItem(item_type="activity", activity_id=1)], **kw)


def _day_number(project, day: date) -> int:
    return (day - trip_day_one(project)).days + 1


def test_day_one_is_the_first_ride_when_nothing_comes_before_it():
    assert trip_day_one(_ride_trip()) == date(2026, 5, 10)


def test_a_journal_entry_the_day_before_makes_the_first_ride_day_2():
    project = _ride_trip(journal_entries=[JournalEntry(id=1, date="2026-05-09")])
    assert _day_number(project, date(2026, 5, 10)) == 2


def test_an_encounter_the_day_before_makes_the_first_ride_day_2():
    project = _ride_trip()
    project.items.insert(0, ProjectItem(item_type="encounter",
                                        encounter=Encounter(id=1, date="2026-05-09")))
    assert _day_number(project, date(2026, 5, 10)) == 2


def test_a_day_note_earlier_still_moves_day_one_to_it():
    project = _ride_trip(journal_entries=[JournalEntry(id=1, date="2026-05-09")],
                         day_meta={"2026-05-07": DayMeta()})
    assert trip_day_one(project) == date(2026, 5, 7)
    assert _day_number(project, date(2026, 5, 10)) == 4


def test_trip_start_wins_over_everything():
    project = _ride_trip(trip_start="2026-05-08",
                         journal_entries=[JournalEntry(id=1, date="2026-05-01")],
                         day_meta={"2026-04-30": DayMeta()})
    assert trip_day_one(project) == date(2026, 5, 8)


def test_a_trip_with_no_dates_has_no_day_one():
    assert trip_day_one(Project(name="Trip")) is None
    assert trip_span(Project(name="Trip")) == (None, None)


def test_day_notes_and_encounters_extend_the_span_end():
    project = _ride_trip(day_meta={"2026-05-20": DayMeta()})
    assert trip_span(project) == ("2026-05-10", "2026-05-20")


def test_trip_span_imports_no_framework():
    """The video core reads its day 1 here (review R3-3)."""
    code = ("import sys, src.utils.trip_span\n"
            "bad = [m for m in ('fastapi', 'PIL', 'sqlalchemy', 'sqlmodel', 'models.db',"
            " 'requests') if m in sys.modules]\n"
            "print(','.join(bad))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True)
    assert out.stdout.strip() == ""
