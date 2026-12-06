"""Tests for day metadata serialisation, persistence, and the full-replace
contract that the update_day_meta endpoint relies on.

Background: a previous bug caused all day metadata to be silently overwritten
with empty {} entries.  The root cause was _autoFillDaysToToday() calling
saveDayMeta() with stale/empty data, which the backend stored as a full
replace.  The fix makes _autoFillDaysToToday() update only in-memory state.

These tests guard against regressions at three layers:
  1. DayMeta model — fields and defaults.
  2. ProjectIO.to_dict() — the REST serialisation emitted by GET /api/projects/{name}.
  3. Repo round-trip — save_project → get_project cycle preserves real data.
  4. Full-replace semantics — overwriting with empty entries loses real data
     (intentional: the client is responsible for never sending stale data).
"""

from __future__ import annotations

import json

import pytest

from src.models.project import CounterEntry, DayMeta, Project, day_counters_from_json
from src.project.project_io import ProjectIO


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _project_with_day(date: str, **kwargs) -> Project:
    """Return a minimal Project with one DayMeta entry."""
    p = Project(name="test-trip")
    p.day_meta = {date: DayMeta(**kwargs)}
    return p


def _to_dict_day(p: Project, date: str) -> dict:
    return ProjectIO.to_dict(p)["day_meta"][date]


# ---------------------------------------------------------------------------
# 1. DayMeta model
# ---------------------------------------------------------------------------

class TestDayMetaModel:
    def test_all_fields_default_to_none_or_empty(self):
        dm = DayMeta()
        assert dm.difficulty is None
        assert dm.sleeping is None
        assert dm.weather is None
        assert dm.journal is None
        assert dm.tags is None
        assert dm.counters == []

    def test_full_construction(self):
        dm = DayMeta(
            difficulty="hard",
            sleeping="tent",
            weather="heavy_rain",
            journal="Col du Galibier in a storm.",
            tags=["alpine", "snow"],
            counters=[CounterEntry("km", 145.0), CounterEntry("ascent", 4200.0)],
        )
        assert dm.difficulty == "hard"
        assert dm.sleeping == "tent"
        assert dm.weather == "heavy_rain"
        assert dm.journal == "Col du Galibier in a storm."
        assert dm.tags == ["alpine", "snow"]
        assert dm.counters == [CounterEntry("km", 145.0), CounterEntry("ascent", 4200.0)]

    def test_same_counter_can_repeat_in_a_day(self):
        dm = DayMeta(counters=[CounterEntry("Coffee", 1.0), CounterEntry("Coffee", 2.0)])
        assert [e.value for e in dm.counters if e.name == "Coffee"] == [1.0, 2.0]


# ---------------------------------------------------------------------------
# 2. ProjectIO.to_dict() — REST serialisation
# ---------------------------------------------------------------------------

class TestProjectIODayMeta:
    def test_real_fields_appear_in_output(self):
        d = _to_dict_day(
            _project_with_day("2025-06-01", difficulty="hard", sleeping="hotel"),
            "2025-06-01",
        )
        assert d["difficulty"] == "hard"
        assert d["sleeping"] == "hotel"

    def test_none_fields_are_excluded(self):
        d = _to_dict_day(
            _project_with_day("2025-06-01"),  # all defaults
            "2025-06-01",
        )
        assert "difficulty" not in d
        assert "sleeping" not in d
        assert "weather" not in d
        assert "journal" not in d

    def test_all_none_produces_empty_dict(self):
        """An empty DayMeta round-trips as {} in the API response."""
        d = _to_dict_day(_project_with_day("2025-06-01"), "2025-06-01")
        assert d == {}

    def test_tags_included_when_non_empty(self):
        d = _to_dict_day(
            _project_with_day("2025-06-01", tags=["border", "rain"]),
            "2025-06-01",
        )
        assert d["tags"] == ["border", "rain"]

    def test_tags_included_when_explicitly_empty(self):
        """An explicit tags=[] (issue #203: 'this day has no tags, don't
        inherit') must round-trip as [] rather than being dropped — dropping
        it would make it indistinguishable from "no tags data at all"."""
        d = _to_dict_day(
            _project_with_day("2025-06-01", tags=[]),
            "2025-06-01",
        )
        assert d["tags"] == []

    def test_tags_excluded_when_unset(self):
        d = _to_dict_day(
            _project_with_day("2025-06-01"),  # tags left at the default (None)
            "2025-06-01",
        )
        assert "tags" not in d

    def test_counters_included_when_non_empty(self):
        d = _to_dict_day(
            _project_with_day("2025-06-01", counters=[CounterEntry("km", 95.5)]),
            "2025-06-01",
        )
        assert d["counters"] == [{"name": "km", "value": pytest.approx(95.5)}]

    def test_counters_excluded_when_empty(self):
        d = _to_dict_day(
            _project_with_day("2025-06-01", counters=[]),
            "2025-06-01",
        )
        assert "counters" not in d

    def test_journal_included(self):
        d = _to_dict_day(
            _project_with_day("2025-06-01", journal="Great day!"),
            "2025-06-01",
        )
        assert d["journal"] == "Great day!"

    def test_weather_included(self):
        d = _to_dict_day(
            _project_with_day("2025-06-01", weather="some_rain"),
            "2025-06-01",
        )
        assert d["weather"] == "some_rain"

    def test_multiple_dates_all_present(self):
        p = Project(name="t")
        p.day_meta = {
            "2025-06-01": DayMeta(difficulty="easy"),
            "2025-06-02": DayMeta(sleeping="camping"),
            "2025-06-03": DayMeta(),
        }
        result = ProjectIO.to_dict(p)["day_meta"]
        assert "2025-06-01" in result
        assert "2025-06-02" in result
        assert "2025-06-03" in result
        assert result["2025-06-01"]["difficulty"] == "easy"
        assert result["2025-06-02"]["sleeping"] == "camping"
        assert result["2025-06-03"] == {}


# ---------------------------------------------------------------------------
# 3. Repo day_meta JSON parsing — the exact logic in _row_to_project
# ---------------------------------------------------------------------------

class TestDayMetaParsing:
    """Tests the parsing code in _row_to_project without a live database.

    _row_to_project() deserialises day_meta_json into DayMeta objects.
    This logic is the read-path: if it silently loses fields, every load
    would show empty metadata even if the database contains real data.
    """

    def _parse(self, day_meta_json: str) -> dict[str, DayMeta]:
        """Replicate the exact parsing fragment from project_repo._row_to_project."""
        raw_dm = json.loads(day_meta_json or "{}")
        return {
            dk: DayMeta(
                difficulty=v.get("difficulty"),
                sleeping=v.get("sleeping"),
                weather=v.get("weather"),
                journal=v.get("journal"),
                tags=v.get("tags"),
                counters=day_counters_from_json(v.get("counters")),
            )
            for dk, v in raw_dm.items()
        }

    def test_full_entry_parses_all_fields(self):
        raw = json.dumps({
            "2025-06-01": {
                "difficulty": "super_hard",
                "sleeping": "bivouac",
                "weather": "heavy_rain",
                "journal": "Brutal day.",
                "tags": ["snow", "heatwave"],
                "counters": [
                    {"name": "km", "value": 120.5},
                    {"name": "ascent", "value": 3200.0},
                ],
            }
        })
        result = self._parse(raw)
        dm = result["2025-06-01"]
        assert dm.difficulty == "super_hard"
        assert dm.sleeping == "bivouac"
        assert dm.weather == "heavy_rain"
        assert dm.journal == "Brutal day."
        assert dm.tags == ["snow", "heatwave"]
        assert dm.counters == [CounterEntry("km", 120.5), CounterEntry("ascent", 3200.0)]

    def test_legacy_map_counters_parse_to_entries(self):
        """Counters stored in the old {name: value} map form still load."""
        raw = json.dumps({"2025-06-01": {"counters": {"km": 120.5, "ascent": 3200.0}}})
        dm = self._parse(raw)["2025-06-01"]
        assert dm.counters == [CounterEntry("km", 120.5), CounterEntry("ascent", 3200.0)]

    def test_repeated_counter_entries_preserved(self):
        raw = json.dumps({
            "2025-06-01": {"counters": [
                {"name": "Coffee", "value": 1},
                {"name": "Coffee", "value": 2},
            ]}
        })
        dm = self._parse(raw)["2025-06-01"]
        assert dm.counters == [CounterEntry("Coffee", 1.0), CounterEntry("Coffee", 2.0)]

    def test_empty_dict_entry_gives_all_none(self):
        """The {} entries that _autoFillDaysToToday used to persist
        deserialise to all-None DayMeta — confirming data is invisible to stats."""
        result = self._parse(json.dumps({"2025-06-01": {}}))
        dm = result["2025-06-01"]
        assert dm.difficulty is None
        assert dm.sleeping is None
        assert dm.weather is None
        assert dm.journal is None
        assert dm.tags is None
        assert dm.counters == []

    def test_missing_fields_default_to_none(self):
        result = self._parse(json.dumps({"2025-06-01": {"difficulty": "easy"}}))
        dm = result["2025-06-01"]
        assert dm.difficulty == "easy"
        assert dm.sleeping is None

    def test_empty_json_gives_empty_dict(self):
        assert self._parse("{}") == {}

    def test_null_json_gives_empty_dict(self):
        assert self._parse(None) == {}  # noqa: simulates getattr returning None


# ---------------------------------------------------------------------------
# 4. Repository round-trip — save_project → get_project
# ---------------------------------------------------------------------------

@pytest.fixture
def repo_db(monkeypatch):
    """Spin up an isolated in-memory SQLite database for one test.

    Patches models.db.engine so all repo calls go to this throwaway DB.
    Yields (repo, session, user_id).
    """
    import models.db as db_module
    from sqlmodel import Session, SQLModel, create_engine

    from models.user import UserInfo  # noqa: ensures table registered
    from models.project_db import DBProject, DBProjectItem  # noqa
    from src.project.project_repo import ProjectRepo

    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
    )
    monkeypatch.setattr(db_module, "engine", test_engine)
    SQLModel.metadata.create_all(test_engine)

    with Session(test_engine) as sess:
        user = UserInfo(display_name="Test User", email="test@example.com")
        sess.add(user)
        sess.commit()
        sess.refresh(user)
        user_id = user.id

    repo = ProjectRepo()
    with Session(test_engine) as sess:
        yield repo, sess, user_id


def _new_trip(repo, sess, uid: int, name: str) -> int:
    """Create the trip's row, as the create route does: save_project never
    creates one (#681, D7). Returns its row id."""
    from sqlmodel import select

    from models.project_db import DBProject

    trip_id = repo.create_project(sess, uid, name)
    return sess.exec(select(DBProject.id).where(DBProject.public_id == trip_id)).one()


class TestDayMetaRepoRoundTrip:
    def test_full_metadata_survives_round_trip(self, repo_db):
        repo, sess, uid = repo_db
        pid = _new_trip(repo, sess, uid, "velodyssee")
        p = Project(name="velodyssee")
        p.day_meta = {
            "2023-07-14": DayMeta(
                difficulty="hard",
                sleeping="bivouac",
                weather="clear",
                journal="Bastille Day on the road.",
                tags=["rest-day", "market"],
                counters=[CounterEntry("km", 142.0)],
            ),
        }
        repo.save_project(sess, pid, p)

        loaded = repo.get_project(sess, pid)
        assert loaded is not None
        dm = loaded.day_meta["2023-07-14"]
        assert dm.difficulty == "hard"
        assert dm.sleeping == "bivouac"
        assert dm.weather == "clear"
        assert dm.journal == "Bastille Day on the road."
        assert dm.tags == ["rest-day", "market"]
        assert dm.counters == [CounterEntry("km", 142.0)]

    def test_multiple_dates_all_preserved(self, repo_db):
        repo, sess, uid = repo_db
        pid = _new_trip(repo, sess, uid, "trip")
        p = Project(name="trip")
        p.day_meta = {
            "2025-06-01": DayMeta(difficulty="easy"),
            "2025-06-02": DayMeta(sleeping="hotel", tags=["city"]),
            "2025-06-03": DayMeta(),  # intentionally empty
        }
        repo.save_project(sess, pid, p)

        loaded = repo.get_project(sess, pid)
        assert loaded.day_meta["2025-06-01"].difficulty == "easy"
        assert loaded.day_meta["2025-06-02"].sleeping == "hotel"
        assert loaded.day_meta["2025-06-02"].tags == ["city"]
        assert "2025-06-03" in loaded.day_meta

    def test_full_replace_semantics_overwrite_drops_old_dates(self, repo_db):
        """save_project is a full replace of day_meta_json.

        Saving with a subset of dates does NOT preserve dates omitted from
        the new payload.  This is intentional: the client always sends the
        full map; orphan trimming (e.g. the trip-end cutoff) relies on this.
        """
        repo, sess, uid = repo_db
        pid = _new_trip(repo, sess, uid, "trip")
        p = Project(name="trip")
        p.day_meta = {
            "2025-06-01": DayMeta(difficulty="hard"),
            "2025-06-02": DayMeta(difficulty="easy"),
        }
        repo.save_project(sess, pid, p)

        # Second save omits 2025-06-01 entirely
        p2 = Project(name="trip")
        p2.day_meta = {"2025-06-02": DayMeta(difficulty="super_hard")}
        repo.save_project(sess, pid, p2)

        loaded = repo.get_project(sess, pid)
        assert "2025-06-01" not in loaded.day_meta  # removed by full replace
        assert loaded.day_meta["2025-06-02"].difficulty == "super_hard"

    def test_saving_only_empty_entries_wipes_real_data(self, repo_db):
        """Critical regression guard: the scenario that caused the data loss.

        If real metadata is replaced by a payload containing only {} entries
        (the shape _autoFillDaysToToday used to produce), the real data is
        gone.  _autoFillDaysToToday no longer calls saveDayMeta, so this
        cannot happen via the auto-fill path — but this test ensures the
        full-replace contract stays visible and any future code that writes
        to the day-meta endpoint must send complete data.
        """
        repo, sess, uid = repo_db
        pid = _new_trip(repo, sess, uid, "trip")

        # Step 1: write real metadata
        p = Project(name="trip")
        p.day_meta = {
            "2025-06-01": DayMeta(difficulty="hard", sleeping="tent"),
            "2025-06-02": DayMeta(difficulty="easy", weather="clear"),
        }
        repo.save_project(sess, pid, p)

        # Verify it's there
        loaded = repo.get_project(sess, pid)
        assert loaded.day_meta["2025-06-01"].difficulty == "hard"

        # Step 2: save only empty {} entries (the old bug scenario)
        p_empty = Project(name="trip")
        p_empty.day_meta = {
            "2025-06-01": DayMeta(),
            "2025-06-02": DayMeta(),
        }
        repo.save_project(sess, pid, p_empty)

        # Step 3: real data is gone — full replace semantics
        clobbered = repo.get_project(sess, pid)
        dm1 = clobbered.day_meta["2025-06-01"]
        assert dm1.difficulty is None, (
            "Real metadata was overwritten by empty entries — "
            "the client must never send stale/empty data to update_day_meta"
        )
        assert dm1.sleeping is None
        dm2 = clobbered.day_meta["2025-06-02"]
        assert dm2.difficulty is None
        assert dm2.weather is None

    def test_counters_and_sleeping_options_round_trip(self, repo_db):
        repo, sess, uid = repo_db
        pid = _new_trip(repo, sess, uid, "trip")  # creates with defaults

        p = repo.get_project(sess, pid)
        p.day_meta = {
            "2025-06-01": DayMeta(
                counters=[CounterEntry("km", 80.0), CounterEntry("climbing", 1500.0)]
            )
        }
        p.sleeping_options = ["Camping", "Hotel", "Friend"]
        repo.save_project(sess, pid, p)

        loaded = repo.get_project(sess, pid)
        assert loaded.day_meta["2025-06-01"].counters == [
            CounterEntry("km", 80.0), CounterEntry("climbing", 1500.0)
        ]
        assert "Camping" in loaded.sleeping_options
        assert "Hotel" in loaded.sleeping_options


# ---------------------------------------------------------------------------
# 5. Counter-preservation merge — _merge_day_meta_preserve_counters
# ---------------------------------------------------------------------------

from api.projects import _merge_day_meta_preserve_counters as _merge_counters


class TestMergeDayMetaPreserveCounters:
    """Guard the merge logic that prevents a stale Flutter-app save from wiping
    per-day counter values written by an enrichment script after the app loaded."""

    def test_counters_preserved_when_omitted_from_incoming(self):
        existing = json.dumps({
            "2026-06-07": {"sleeping": "Apartment", "counters": {"Chamallows": 1, "Rennes vues": 32}},
        })
        incoming = {"2026-06-07": {"sleeping": "Apartment"}}  # no "counters" key
        result = _merge_counters(incoming, existing)
        assert result["2026-06-07"]["counters"] == {"Chamallows": 1, "Rennes vues": 32}

    def test_explicit_empty_counters_clears_them(self):
        existing = json.dumps({
            "2026-06-07": {"sleeping": "Apartment", "counters": {"Chamallows": 1}},
        })
        incoming = {"2026-06-07": {"sleeping": "Apartment", "counters": {}}}
        result = _merge_counters(incoming, existing)
        assert result["2026-06-07"]["counters"] == {}

    def test_incoming_counters_take_priority(self):
        existing = json.dumps({
            "2026-06-07": {"counters": {"Chamallows": 1}},
        })
        incoming = {"2026-06-07": {"counters": {"Chamallows": 5}}}
        result = _merge_counters(incoming, existing)
        assert result["2026-06-07"]["counters"] == {"Chamallows": 5}

    def test_other_fields_not_affected(self):
        existing = json.dumps({
            "2026-06-07": {"sleeping": "Camping", "tags": ["EV10"], "counters": {"km": 80}},
        })
        incoming = {"2026-06-07": {"sleeping": "Apartment", "tags": ["EV10 - North Cape"]}}
        result = _merge_counters(incoming, existing)
        assert result["2026-06-07"]["sleeping"] == "Apartment"
        assert result["2026-06-07"]["tags"] == ["EV10 - North Cape"]
        assert result["2026-06-07"]["counters"] == {"km": 80}

    def test_date_absent_in_incoming_not_added(self):
        existing = json.dumps({
            "2026-06-07": {"counters": {"Chamallows": 1}},
            "2026-06-06": {"counters": {"Rennes vues": 14}},
        })
        incoming = {"2026-06-07": {"sleeping": "Apartment"}}  # 2026-06-06 absent
        result = _merge_counters(incoming, existing)
        assert "2026-06-06" not in result  # not re-injected

    def test_no_existing_json_returns_incoming_unchanged(self):
        incoming = {"2026-06-07": {"sleeping": "Apartment"}}
        result = _merge_counters(incoming, None)
        assert result == incoming

    def test_multiple_days_only_missing_counters_backfilled(self):
        existing = json.dumps({
            "2026-06-05": {"counters": {"Rennes vues": 3}},
            "2026-06-06": {"counters": {"Rennes vues": 14}},
            "2026-06-07": {"counters": {"Rennes vues": 32}},
        })
        incoming = {
            "2026-06-05": {"sleeping": "Bivouac"},                      # no counters → backfill
            "2026-06-06": {"sleeping": "Camping", "counters": {}},      # explicit empty → clear
            "2026-06-07": {"sleeping": "Apartment", "counters": {"Rennes vues": 99}},  # override
        }
        result = _merge_counters(incoming, existing)
        assert result["2026-06-05"]["counters"] == {"Rennes vues": 3}
        assert result["2026-06-06"]["counters"] == {}
        assert result["2026-06-07"]["counters"] == {"Rennes vues": 99}


# ---------------------------------------------------------------------------
# 6. Counter stats aggregation — _compute_counter_stats
# ---------------------------------------------------------------------------

from src.models.project import Counter
from src.project.project_repo import _compute_counter_stats


class TestComputeCounterStats:
    def test_repeated_entries_sum_per_day(self):
        """Several entries of the same counter in one day sum into that day."""
        p = Project(name="t")
        p.counters = [Counter(name="Coffee", start=0.0)]
        p.day_meta = {
            "2025-06-01": DayMeta(counters=[CounterEntry("Coffee", 1), CounterEntry("Coffee", 2)]),
            "2025-06-02": DayMeta(counters=[CounterEntry("Coffee", 1)]),
        }
        stats = _compute_counter_stats(p)
        coffee = next(c for c in stats if c["name"] == "Coffee")
        # Day 1 sums to 3 (cumulative 3), day 2 adds 1 (cumulative 4).
        assert [pt["value"] for pt in coffee["series"]] == [3.0, 4.0]
        assert coffee["total"] == pytest.approx(4.0)

    def test_start_offset_included_in_cumulative(self):
        p = Project(name="t")
        p.counters = [Counter(name="Pages", start=10.0)]
        p.day_meta = {"2025-06-01": DayMeta(counters=[CounterEntry("Pages", 5)])}
        stats = _compute_counter_stats(p)
        assert stats[0]["total"] == pytest.approx(15.0)
