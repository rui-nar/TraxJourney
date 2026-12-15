"""The rail lines a leg can follow, and which one is drawn (#780).

Strategies A and B score every relation between the two stations and used to
keep only the winner. They now group the candidates into lines — relations
that run on the same track — and the result offers up to three of them,
labelled, draws a preferred one when asked, and lets a train's intermediate
stops choose when nobody has.

The shapes here are synthetic and symmetric so the labels are predictable: a
straight line along 48.0°N from A to B, and "peaked" lines that leave it at
2.5°E, reach their peak latitude at 5.0°E and rejoin it at 7.5°E.
"""
import math
import time

import polyline as polyline_lib
import pytest

import src.services.overpass_service as ov
from src.services.overpass_service import (
    RailGeometry,
    RailLine,
    _best_relation_geometry,
    _Candidate,
    _crow_km,
    _group_lines,
    _pick,
    _Plane,
    _polyline_km,
    _resolve_rail,
    get_rail_geometry,
)
from src.services.rail_source import RailSource, RailSourceOverload

A = (48.0, 2.0)
B = (48.0, 8.0)
STOPS = [{"lat": A[0], "lon": A[1], "uic": "8700001"},
         {"lat": B[0], "lon": B[1], "uic": "8700002"}]


def _way(ref, points):
    return {"type": "way", "ref": ref, "role": "",
            "geometry": [{"lat": lat, "lon": lon} for lat, lon in points]}


def _relation(rel_id, points, name=""):
    """A relation whose track is one chain of ways through *points*."""
    ways = [_way(rel_id * 100 + i, [a, b])
            for i, (a, b) in enumerate(zip(points, points[1:]))]
    return {"type": "relation", "id": rel_id,
            "tags": {"route": "train", "name": name},
            "members": ways, "missing_members": 0}


def _flat(rel_id, name="flat", offset=0.0):
    return _relation(rel_id, [(A[0] + offset, A[1]), (48.0 + offset, 5.0),
                              (B[0] + offset, B[1])], name)


def _peaked(rel_id, peak_lat, name=None):
    return _relation(rel_id, [A, (48.0, 2.5), (peak_lat, 5.0), (48.0, 7.5), B],
                     f"peak {peak_lat}" if name is None else name)


def _plateau(rel_id, peak_lat, name=None):
    """Another way to the same peak: it climbs by 4.0°E and runs level to 5.0°E."""
    return _relation(rel_id, [A, (48.0, 2.5), (peak_lat, 4.0), (peak_lat, 5.0),
                              (48.0, 7.5), B],
                     f"plateau {peak_lat}" if name is None else name)


def _station(lat, lon, name, routes):
    return {"lat": lat, "lon": lon, "name": name, "routes": routes}


class _Source(RailSource):
    """Strategy A answers from *relations*; B and C find nothing unless given."""

    def __init__(self, relations, stations=(), ways=(), overload=False):
        self.relations = relations
        self.stations = list(stations)
        self.ways = list(ways)
        self.overload = overload
        self.station_calls = []

    def nearest_station(self, lat, lon, radius_m=5000):
        return None

    def relations_for_uic_pair(self, uic1, uic2, near):
        return self.relations

    def relations_near(self, lat, lon, radius_m=25_000):
        return set()

    def relation_geometry(self, rel_ids, near):
        return []

    def ways_in_bbox(self, *box):
        if self.overload:
            raise RailSourceOverload("too big")
        return self.ways

    def stations_near(self, lat, lon, radius_m):
        self.station_calls.append((lat, lon, radius_m))
        near = [(_crow_km(lat, lon, s["lat"], s["lon"]), s) for s in self.stations]
        return [s for d, s in sorted(near, key=lambda t: t[0]) if d * 1000 <= radius_m]


def _resolve(relations, stops=STOPS, prefer=None, **kw):
    return _resolve_rail([dict(s) for s in stops], _Source(relations, **kw), prefer)


def _peak_of(poly):
    """The latitude a drawn polyline reaches at 5.0°E."""
    return max(lat for lon, lat in poly if abs(lon - 5.0) < 1e-9)


def _ids(result):
    return [line.relation_ids for line in result.lines]


# -- grouping -----------------------------------------------------------------

def test_two_lines_and_a_near_duplicate_give_two_lines():
    """The duplicate runs 330 m off the flat line: same track, same line."""
    rels = [_flat(1), _flat(2, offset=0.003), _peaked(3, 48.8)]
    result = _resolve(rels)
    assert len(result.lines) == 2
    assert _ids(result) == [[1, 2], [3]]
    assert [line.key for line in result.lines] == ["r1", "r3"]
    assert result.line_key == "r1"


def test_five_distinct_lines_give_three():
    """The default first, then the shortest two others."""
    rels = [_flat(1), _peaked(2, 48.4), _peaked(3, 48.8), _peaked(4, 47.6),
            _peaked(5, 47.2)]
    result = _resolve(rels)
    assert len(result.lines) == 3
    assert result.lines[0].key == "r1"
    others = result.lines[1:]
    assert {line.key for line in others} == {"r2", "r4"}
    assert others[0].length_km <= others[1].length_km


def test_one_line_offers_nothing():
    result = _resolve([_flat(1), _flat(2, offset=0.003)])
    assert result.lines == []
    assert result.line_key == "r1"
    assert result.preference_found is None


def test_a_different_line_of_similar_length_is_not_merged():
    """Copenhagen - Odense: 157 and 160 km, 12 km apart at Roskilde.

    Grouping by length would put them together; by track it does not."""
    rels = [_flat(1), _peaked(2, 48.11)]   # 12 km off the flat line at its peak
    result = _resolve(rels)
    lengths = [line.length_km for line in result.lines]
    assert len(lengths) == 2
    assert abs(lengths[0] - lengths[1]) < 3


# -- what is drawn ------------------------------------------------------------

@pytest.mark.parametrize("order", [[1, 2, 3], [3, 2, 1], [2, 3, 1]])
def test_the_drawn_polyline_is_unchanged_without_a_preference(order):
    by_id = {1: _flat(1), 2: _flat(2, offset=0.003), 3: _peaked(3, 48.8)}
    rels = [by_id[i] for i in order]
    result = _resolve(rels)
    assert result.polyline == _best_relation_geometry(rels, *A, *B)
    assert result.strategy == "relation_uic"
    assert result.preference_found is None


def test_the_default_line_is_drawn_with_the_winner_itself():
    """Not with the member the #764 rules would pick inside its own group.

    The winner (2) beats 1 on length within the end tie. Candidate 3 runs on
    the winner's track and is shorter still, but its ends are 0.8 km worse
    than 1's — out of the global tie, inside the group's own. Re-picking within
    the group would draw 3 and move a line nobody asked to move.
    """
    plane = _Plane(48.0)
    flat = [[A[1], A[0]], [5.0, 48.0], [B[1], B[0]]]
    winner = _Candidate(0.4, 440.0, flat, 2, "winner")
    other = _Candidate(0.0, 500.0, [[A[1], A[0]], [5.0, 48.8], [B[1], B[0]]], 1, "")
    shorter = _Candidate(0.8, 430.0, flat, 3, "")
    cands = [other, winner, shorter]
    assert _pick(cands) is winner
    lines = _group_lines(cands, winner, plane)
    assert lines[0].drawn is winner
    assert [m.rel_id for m in lines[0].members] == [2, 3]


def test_a_preference_draws_the_other_line():
    rels = [_flat(1), _peaked(2, 48.8)]
    result = _resolve(rels, prefer={2})
    assert _peak_of(result.polyline) == pytest.approx(48.8)
    assert result.preference_found is True
    assert result.line_key == "r2"
    # The list offered does not move with the preference.
    assert [line.key for line in result.lines] == ["r1", "r2"]


def test_an_unknown_preference_draws_the_default_and_says_so():
    rels = [_flat(1), _peaked(2, 48.8)]
    result = _resolve(rels, prefer={999})
    assert result.polyline == _best_relation_geometry(rels, *A, *B)
    assert result.preference_found is False
    assert result.line_key == "r1"


def test_a_preference_for_a_line_not_offered_is_still_drawn():
    """Every line grouped is searched, not only the three kept."""
    rels = [_flat(1), _peaked(2, 48.4), _peaked(3, 48.8), _peaked(4, 47.6),
            _peaked(5, 47.2)]
    result = _resolve(rels, prefer={5})
    assert "r5" not in [line.key for line in result.lines]
    assert _peak_of(result.polyline) == pytest.approx(47.2)
    assert result.preference_found is True
    assert result.line_key == "r5"


def test_a_preference_matches_any_relation_of_the_line():
    rels = [_flat(1), _peaked(2, 48.8), _peaked(7, 48.8, name="twin")]
    result = _resolve(rels, prefer={7})
    assert _peak_of(result.polyline) == pytest.approx(48.8)
    assert result.preference_found is True
    assert result.line_key == "r2"


def test_strategy_c_with_a_preference_reports_it_not_found():
    track = [_way(1, [A, (48.0, 5.0), B])]
    result = _resolve([], prefer={2}, ways=track)
    assert result.strategy == "coordinate_dijkstra"
    assert result.preference_found is False
    assert result.lines == [] and result.line_key is None


def test_a_straight_line_with_a_preference_reports_it_not_found():
    result = _resolve([], prefer={2})
    assert result.strategy == "straight"
    assert result.preference_found is False


def test_strategy_c_without_a_preference_reports_none():
    assert _resolve([]).preference_found is None


def test_the_entry_point_passes_the_preference(monkeypatch):
    source = _Source([_flat(1), _peaked(2, 48.8)])
    monkeypatch.setattr(ov, "_local_rail_source", lambda: source)
    result = get_rail_geometry([dict(s) for s in STOPS], prefer_relations=[2])
    assert result.source == "local"
    assert _peak_of(result.polyline) == pytest.approx(48.8)
    assert result.preference_found is True

    unchanged = get_rail_geometry([dict(s) for s in STOPS])
    assert unchanged.preference_found is None
    assert unchanged.line_key == "r1"


def test_a_refused_box_with_a_preference_reports_it_not_found(monkeypatch):
    source = _Source([], overload=True)
    monkeypatch.setattr(ov, "_local_rail_source", lambda: source)
    result = get_rail_geometry([dict(s) for s in STOPS], prefer_relations=[2])
    assert result.strategy == "straight"
    assert result.preference_found is False


# -- intermediate stops -------------------------------------------------------

def test_an_intermediate_stop_on_the_longer_line_draws_it():
    """A MOTIS match without a shape: the stops say which line (#764 R1-2)."""
    rels = [_flat(1), _peaked(2, 48.8)]
    stops = [STOPS[0], {"lat": 48.79, "lon": 5.01}, STOPS[1]]
    result = _resolve(rels, stops=stops)
    assert _peak_of(result.polyline) == pytest.approx(48.8)
    assert result.line_key == "r2"
    assert result.preference_found is None


def test_a_stop_both_lines_pass_keeps_the_default():
    rels = [_flat(1), _peaked(2, 48.8)]
    stops = [STOPS[0], {"lat": 48.0, "lon": 2.2}, STOPS[1]]
    result = _resolve(rels, stops=stops)
    assert result.line_key == "r1"


def test_a_preference_wins_over_the_stops():
    rels = [_flat(1), _peaked(2, 48.8)]
    stops = [STOPS[0], {"lat": 48.79, "lon": 5.01}, STOPS[1]]
    result = _resolve(rels, stops=stops, prefer={1})
    assert result.line_key == "r1"
    assert result.preference_found is True


# -- labels and the RailLine contract ----------------------------------------

def test_labels_name_the_station_in_each_lines_own_stretch():
    rels = [_flat(1, name="Flat Express"), _peaked(2, 48.8, name="Peak Regional")]
    stations = [_station(48.80, 5.02, "Peakville", 3),
                _station(48.005, 4.98, "Flatton", 3),
                _station(A[0], A[1], "Start", 90)]
    result = _resolve(rels, stations=stations)
    assert [line.label for line in result.lines] == ["via Flatton", "via Peakville"]


def test_labels_fall_back_to_the_relation_name_then_line_n():
    rels = [_flat(1, name="Flat Express"), _peaked(2, 48.8, name="")]
    result = _resolve(rels)            # no station names at all (schema 4)
    assert [line.label for line in result.lines] == ["Flat Express", "Line 2"]


def test_a_station_too_far_from_the_stretch_is_not_used():
    rels = [_flat(1, name="Flat Express"), _peaked(2, 48.8, name="Peak Regional")]
    far = [_station(48.82, 5.0, "Faraway", 50)]   # 2 km above the peak
    result = _resolve(rels, stations=far)
    assert [line.label for line in result.lines] == ["Flat Express", "Peak Regional"]


def test_the_label_is_the_best_served_station_along_the_stretch():
    """Not the halt at the middle: the town more routes stop at (Decision 3).

    The peaked line is at 48.48N where it crosses 4.0E, 53 km off the flat one.
    """
    rels = [_flat(1, name="Flat Express"), _peaked(2, 48.8)]
    stations = [_station(48.80, 5.00, "Halt", 4),
                _station(48.48, 4.00, "City", 42),
                _station(48.51, 4.00, "Hub", 90)]        # 3 km off the track
    result = _resolve(rels, stations=stations)
    assert [line.label for line in result.lines] == ["Flat Express", "via City"]


def test_a_stretch_in_two_runs_is_searched_whole():
    """A line that leaves the default twice: the better-served town is on the
    shorter of its two own runs, and is still the label."""
    bumps = _relation(2, [A, (48.0, 2.5), (48.4, 3.25), (48.0, 4.0), (48.0, 5.5),
                          (48.3, 6.0), (48.0, 6.5), B], "bumps")
    rels = [_flat(1, name="Flat Express"), bumps]
    stations = [_station(48.4, 3.25, "Halt", 2), _station(48.3, 6.0, "City", 30)]
    result = _resolve(rels, stations=stations)
    assert result.lines[1].label == "via City"


@pytest.mark.parametrize("reverse", [False, True])
def test_equally_served_stations_tie_to_the_middle_of_the_stretch(reverse):
    rels = [_flat(1, name="Flat Express"), _peaked(2, 48.8)]
    stations = [_station(48.48, 4.00, "Side", 10), _station(48.80, 5.00, "Middle", 10)]
    if reverse:
        stations.reverse()
    result = _resolve(rels, stations=stations)
    assert result.lines[1].label == "via Middle"


def test_two_ways_through_the_same_station_offer_only_the_shorter():
    """Two lines "via Metz" are one way to a traveller (Decision 2)."""
    rels = [_flat(1), _peaked(2, 48.8), _plateau(3, 48.8), _peaked(4, 47.0)]
    stations = [_station(48.8, 5.0, "Metz", 48), _station(47.0, 5.0, "Southton", 20)]
    # Without names the plateau, shorter than the southern line, is offered.
    assert [line.key for line in _resolve(rels).lines] == ["r1", "r2", "r3"]

    result = _resolve(rels, stations=stations)
    assert [line.key for line in result.lines] == ["r1", "r2", "r4"]
    assert [line.label for line in result.lines][1:] == ["via Metz", "via Southton"]


def _five_ways():
    """Paris Est -> Strasbourg's shape: the default and two ways each through
    Metz and Nancy, the longer of each pair longer than the other pair's shorter."""
    rels = [_flat(1), _peaked(2, 48.8), _plateau(3, 48.8), _peaked(4, 47.1),
            _plateau(5, 47.1)]
    stations = [_station(48.8, 5.0, "Metz", 48), _station(47.1, 5.0, "Nancy", 42),
                _station(48.8, 4.5, "Small Halt", 3)]
    return rels, stations


def test_five_lines_offer_the_default_and_two_distinct_ways():
    rels, stations = _five_ways()
    result = _resolve(rels, stations=stations)
    assert [line.key for line in result.lines] == ["r1", "r2", "r4"]
    assert [line.label for line in result.lines][1:] == ["via Metz", "via Nancy"]
    assert result.line_key == "r1"


def test_a_preference_for_a_way_that_was_collapsed_is_still_drawn():
    rels, stations = _five_ways()
    result = _resolve(rels, stations=stations, prefer={5})
    assert "r5" not in [line.key for line in result.lines]
    assert result.line_key == "r5"
    assert result.preference_found is True
    assert _peak_of(result.polyline) == pytest.approx(47.1)


def test_lines_with_no_station_label_are_each_their_own_way():
    """A source without names (Overpass, schema 4) offers the 3 shortest, as before."""
    rels, _ = _five_ways()
    result = _resolve(rels)
    assert len(result.lines) == 3
    assert result.lines[0].key == "r1"
    by_length = sorted(result.lines[1:], key=lambda line: line.length_km)
    assert result.lines[1:] == by_length


def test_lines_beyond_those_offered_are_not_labelled():
    """Station lookups stop once two distinct ways are found: the two longest
    lines here (peaks at 48.8 and 47.2) are never asked about."""
    rels = [_flat(1), _peaked(2, 48.4), _peaked(3, 48.8), _peaked(4, 47.6),
            _peaked(5, 47.2)]
    source = _Source(rels)
    _resolve_rail([dict(s) for s in STOPS], source)
    assert source.station_calls
    assert all(47.55 < lat < 48.45 for lat, _, _ in source.station_calls)
    assert all(r == pytest.approx(math.hypot(1000, 1000)) for _, _, r in source.station_calls)


def test_rail_line_fields_and_preview():
    rels = [_flat(1), _flat(2, offset=0.003), _peaked(3, 48.8)]
    result = _resolve(rels)
    flat, peak = result.lines
    assert flat.to_dict() == {
        "key": "r1", "label": flat.label, "length_km": flat.length_km,
        "relation_ids": [1, 2], "shortest": True, "preview": flat.preview}
    assert peak.shortest is False
    assert flat.length_km == round(_polyline_km(result.polyline), 1)
    for line in result.lines:
        points = polyline_lib.decode(line.preview, 5)
        assert 2 <= len(points) <= 150
        assert points[0] == pytest.approx(A, abs=1e-4)
        assert points[-1] == pytest.approx(B, abs=1e-4)


def test_a_long_track_previews_in_at_most_150_points():
    dense = [(48.0, 2.0 + 6.0 * i / 999) for i in range(1000)]
    rels = [_relation(1, dense), _peaked(2, 48.8)]
    result = _resolve(rels)
    assert len(polyline_lib.decode(result.lines[0].preview, 5)) == 150


def test_rail_geometry_defaults_keep_older_callers_working():
    geo = RailGeometry([[0, 0], [1, 1]], "straight", True)
    assert (geo.lines, geo.line_key, geo.preference_found) == ([], None, None)
    assert isinstance(RailLine("r1", "x", 1.0, [1], True, "").to_dict(), dict)


# -- cost ---------------------------------------------------------------------

def _dense(shape, n, jitter):
    """*n* points along the (lat, lon) *shape*, shifted north by *jitter*°."""
    pts = []
    for i in range(n):
        f = i / (n - 1) * (len(shape) - 1)
        k = min(int(f), len(shape) - 2)
        t = f - k
        (la, lo), (lb, lb_lon) = shape[k], shape[k + 1]
        pts.append([lo + (lb_lon - lo) * t, la + (lb - la) * t + jitter])
    return pts


def test_grouping_32_candidates_of_6500_points_is_fast():
    """Paris Est -> Strasbourg's size: 32 candidates of about 6,500 points."""
    flat = [A, (48.0, 5.0), B]
    peak = [A, (48.0, 2.5), (48.8, 5.0), (48.0, 7.5), B]
    cands = []
    for i in range(32):
        geom = _dense(flat if i % 2 == 0 else peak, 6500, (i // 2) * 0.0003)
        cands.append(_Candidate(0.0, _polyline_km(geom), geom, i + 1, ""))
    winner = _pick(cands)
    t0 = time.perf_counter()
    lines = _group_lines(cands, winner, _Plane(48.0))
    elapsed = time.perf_counter() - t0
    assert len(lines) == 2
    assert sorted(len(line.members) for line in lines) == [16, 16]
    assert elapsed < 1.0, f"grouping took {elapsed:.2f}s"


def test_samples_are_at_most_two_km_apart():
    from src.services.overpass_service import _Track
    track = _Track([[A[1], A[0]], [B[1], B[0]]], _Plane(48.0))
    gaps = [math.dist(a, b) for a, b in zip(track.samples, track.samples[1:])]
    assert max(gaps) <= 2.0 + 1e-9
