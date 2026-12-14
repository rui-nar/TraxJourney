"""Which relation is the leg, when several run between the same stations (#764).

The December 2026 extract routed Paris Est → Strasbourg over the classic line
through Nancy (500 km) instead of the LGV Est (438 km). An OSM edit split a way
near Noisy-le-Sec and left four ICE relations 8 km short of Paris Est, and of
the candidates left, the TER K1 relation's ends sat a few tens of metres closer
to the stations than the TGV relations' did. Ends were the only thing scored,
so tens of metres of noise chose the line.

Two changes, each tested here:

1. ends that differ by less than ``_ENDPOINT_TIE_KM`` are a tie, and a tie
   goes to the shorter routed line;
2. strategy A scores every relation naming both stations (up to
   ``_MAX_UIC_CANDIDATES``), not only the ten lowest ids.
"""
from src.services.overpass_service import (
    _ENDPOINT_TIE_KM,
    _MAX_RELATION_CANDIDATES,
    _MAX_UIC_CANDIDATES,
    _best_relation_geometry,
    _crow_km,
    _route_relation_segment,
)

START = (48.8768, 2.3590)       # Paris Est
END = (48.5850, 7.7345)         # Strasbourg
STOPS = ({"lat": START[0], "lon": START[1], "uic": "8711300"},
         {"lat": END[0], "lon": END[1], "uic": "8721202"})


def _way(ref, points):
    return {"type": "way", "ref": ref, "role": "",
            "geometry": [{"lat": lat, "lon": lon} for lat, lon in points]}


def _relation(rel_id, points, name="test"):
    """A relation whose track is one chain of ways through *points*."""
    ways = [_way(rel_id * 100 + i, [a, b])
            for i, (a, b) in enumerate(zip(points, points[1:]))]
    return {"type": "relation", "id": rel_id,
            "tags": {"route": "train", "name": name},
            "members": ways, "missing_members": 0}


def _north_of(point, km):
    return (point[0] + km / 111.2, point[1])


def _direct(rel_id, start_off_km):
    """The LGV shape: straight across, about 400 km."""
    return _relation(rel_id, [_north_of(START, start_off_km), (48.75, 5.0), END],
                     name="direct")


def _detour(rel_id, start_off_km):
    """The classic-line shape: a dip south through Nancy, about 500 km."""
    return _relation(rel_id, [_north_of(START, start_off_km), (48.30, 4.10),
                              (48.6921, 6.1844), END], name="via Nancy")


def _name_of(poly, relations):
    """Which relation *poly* was routed from: the one holding its middle vertex."""
    lon, lat = poly[len(poly) // 2]
    for rel in relations:
        if any((p["lat"], p["lon"]) == (lat, lon)
               for way in rel["members"] for p in way["geometry"]):
            return rel["tags"]["name"]
    raise AssertionError("poly is from none of these relations")


def _start_off_km(poly):
    return _crow_km(START[0], START[1], poly[0][1], poly[0][0])


def test_ends_within_the_tie_go_to_the_shorter_line():
    """The #764 shape: the detour's start is 0.1 km closer, the direct line wins."""
    direct, detour = _direct(1, 0.2), _detour(2, 0.1)
    for order in ([direct, detour], [detour, direct]):
        poly = _best_relation_geometry(order, *START, *END)
        assert poly is not None
        assert _name_of(poly, [direct, detour]) == "direct", \
            "the longer line won on tens of metres"


def test_ends_further_apart_than_the_tie_still_decide():
    """A clearly better station fit still beats length: that is #359's guard."""
    gap = _ENDPOINT_TIE_KM + 1.0
    direct, detour = _direct(1, 0.1 + gap), _detour(2, 0.1)
    for order in ([direct, detour], [detour, direct]):
        poly = _best_relation_geometry(order, *START, *END)
        assert _name_of(poly, [direct, detour]) == "via Nancy"


def test_the_tie_is_a_noise_floor_not_a_tolerance():
    """Well under the 5 km endpoint tolerance, and well over station-snap noise."""
    assert 0.2 <= _ENDPOINT_TIE_KM <= 1.0


def test_strategy_a_scores_candidates_past_the_tenth():
    """The direct Paris Est → Strasbourg TGV relations have the highest ids.

    Only the ten lowest were scored, so with the ICE relations broken upstream
    the right line was never even looked at.
    """
    unroutable = [_relation(i, [(45.0, 1.0), (45.1, 1.1)], name="elsewhere")
                  for i in range(1, _MAX_RELATION_CANDIDATES + 1)]
    right = _direct(_MAX_RELATION_CANDIDATES + 1, 0.1)

    class _Source:
        def relations_for_uic_pair(self, uic1, uic2, near):
            return [*unroutable, right]

    poly = _route_relation_segment(*STOPS, source=_Source())
    assert poly is not None, "the eleventh candidate was never scored"
    assert _start_off_km(poly) < 0.2


def test_strategy_a_scoring_is_still_bounded(monkeypatch):
    """65 candidates is the largest UIC pair in December's France and Germany
    extracts; the bound is a ceiling for a pathological pair, not a filter."""
    assert _MAX_UIC_CANDIDATES >= 65
    seen = []

    class _Source:
        def relations_for_uic_pair(self, uic1, uic2, near):
            return [_direct(i, 0.1) for i in range(1, _MAX_UIC_CANDIDATES + 20)]

    import src.services.overpass_service as svc
    real = svc._best_relation_geometry

    def counting(relations, *args):
        seen.append(len(relations))
        return real(relations, *args)

    monkeypatch.setattr(svc, "_best_relation_geometry", counting)
    _route_relation_segment(*STOPS, source=_Source())
    assert seen == [_MAX_UIC_CANDIDATES]


def test_on_the_same_line_the_relation_reaching_the_station_wins():
    """R1-3: within the end tie, a relation that stops short is also shorter.

    Two relations over the same track, one ending 0.4 km short of Paris Est
    (a missing throat member): length alone would pick the truncated one.
    Lengths within ``_LENGTH_TIE`` are the same line, and the ends decide.
    """
    first = (48.75, 5.0)
    along = 0.4 / _crow_km(START[0], START[1], *first)
    cut = (START[0] + (first[0] - START[0]) * along,
           START[1] + (first[1] - START[1]) * along)
    reaching = _relation(1, [START, first, END], name="reaching")
    short = _relation(2, [cut, first, END], name="short")
    for order in ([reaching, short], [short, reaching]):
        poly = _best_relation_geometry(order, *START, *END)
        assert _start_off_km(poly) < 0.05, "the truncated relation won on length"


def test_a_resolver_change_that_moves_lines_bumps_the_resolver_version():
    """R1-1: #764 changes the polyline for unchanged segments (Hamburg -> Munich
    934 -> 776 km), so segments stamped before it must be swept and redrawn."""
    from src.jobs.route_jobs import RESOLVER_VERSION
    assert RESOLVER_VERSION >= 2
