"""Store schema 5: station names and how well served they are (#780).

The line chooser labels each rail line with the best-served station that tells
it apart, so the store keeps each station's OSM ``name`` and ``routes``, the
number of route relations stopping within 400 m. Same tables as schema 4 plus
two columns; a schema 4 store is read as before and answers no names.
"""
import shutil
import sqlite3

import osmium
import pytest
from osmium.osm import mutable

from src.rail.builder import build_store
from src.rail.store import (
    _SUPPORTED_SCHEMAS,
    SCHEMA_VERSION,
    RailStore,
    _dist_m,
    store_filename,
)
from src.services.rail_source import LocalRailSource, RailSource

NANCY = (48.6898, 6.1744)


def _downgrade_to_schema_4(src, dst):
    """The same store as the schema 4 builder wrote it: no ``station.name``
    and no ``station.routes``."""
    shutil.copy(src, dst)
    conn = sqlite3.connect(dst)
    conn.executescript("""
        ALTER TABLE station DROP COLUMN name;
        ALTER TABLE station DROP COLUMN routes;
        UPDATE meta SET value = '4' WHERE key = 'schema';
        PRAGMA user_version = 4;
    """)
    conn.commit()
    conn.close()
    return dst


def _write_extract(path):
    """Stations as a node, a way and a relation, named and not, one named
    node that is not a station, and the route relations that stop near them."""
    writer = osmium.SimpleWriter(str(path))
    nodes = {
        1: ((48.6898, 6.1744), {"railway": "station", "uic_ref": "8700001", "name": "Nancy-Ville"}),
        2: ((48.6950, 6.1800), {"railway": "halt", "uic_ref": "8700002", "name": "Near Halt"}),
        3: ((48.6905, 6.1750), {"railway": "station", "uic_ref": "8700003"}),            # unnamed
        4: ((48.7300, 6.2200), {"railway": "station", "uic_ref": "8700004", "name": "Far"}),
        5: ((48.6899, 6.1745), {"name": "Not a station", "uic_ref": "8700005"}),        # not a station
        6: ((48.6990, 6.1760), {}),
        7: ((48.6990, 6.1800), {}),
        8: ((48.7000, 6.1780), {}),
        # Stop nodes: a platform 167 m north of Nancy-Ville, and one 534 m south.
        9: ((48.6913, 6.1744), {"uic_ref": "8700009"}),
        10: ((48.6850, 6.1744), {"uic_ref": "8700010"}),
        11: ((48.6880, 6.1744), {}),     # 200 m off, but the extract does not locate it
    }
    for nid, ((lat, lon), tags) in sorted(nodes.items()):
        writer.add_node(mutable.Node(id=nid, location=(lon, lat), tags=tags))
    writer.add_way(mutable.Way(id=20, nodes=[6, 7], tags={
        "railway": "station", "uic_ref": "8700006", "name": "Way Station"}))
    writer.add_way(mutable.Way(id=21, nodes=[7, 8], tags={"railway": "rail"}))
    writer.add_relation(mutable.Relation(id=30, members=[("w", 21, "")], tags={
        "railway": "station", "uic_ref": "8700007", "name": "Relation Station"}))
    train = {"type": "route", "route": "train"}
    # 40 stops at Nancy-Ville and Near Halt; 41 at Nancy's platform, twice, and
    # at Nancy-Ville itself; 42 only 534 m away; 43 at a node the store cannot
    # place; 44 is a bus, which a rail store does not keep.
    routes = {
        40: [("n", 1, "stop"), ("n", 2, "stop"), ("w", 21, "")],
        41: [("n", 9, "stop"), ("n", 9, "stop"), ("n", 1, "stop")],
        42: [("n", 10, "stop")],
        43: [("n", 11, "stop")],
    }
    for rid, members in routes.items():
        writer.add_relation(mutable.Relation(id=rid, members=members, tags=train))
    writer.add_relation(mutable.Relation(id=44, members=[("n", 1, "stop")], tags={
        "type": "route", "route": "bus"}))
    writer.close()
    return path


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("schema5")
    pbf = _write_extract(d / "x.osm.pbf")
    out = d / store_filename("europe/test")
    build_store(pbf, out, region="europe/test")
    return out


def test_a_newly_built_store_is_schema_5(built):
    conn = sqlite3.connect(str(built))
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    assert conn.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()[0] == "5"
    conn.close()
    assert SCHEMA_VERSION == 5
    assert _SUPPORTED_SCHEMAS == (1, 2, 3, 4, 5)
    with RailStore(built) as store:
        assert store.schema == 5


def test_stations_near_lists_named_stations_nearest_first(built):
    with RailStore(built) as store:
        found = store.stations_near(*NANCY, 5000)
    names = [s["name"] for s in found]
    assert names[0] == "Nancy-Ville"
    assert set(names) == {"Nancy-Ville", "Near Halt", "Way Station", "Relation Station"}
    # Unnamed stations, non-stations and stations beyond the radius are left out.
    assert "Far" not in names and "Not a station" not in names
    assert all(set(s) == {"lat", "lon", "name", "routes"} for s in found)
    # Nearest first, in metres.
    d = [_dist_m(*NANCY, s["lat"], s["lon"]) for s in found]
    assert d == sorted(d)


def test_routes_count_the_relations_stopping_within_400_m(built):
    with RailStore(built) as store:
        routes = {s["name"]: s["routes"] for s in store.stations_near(*NANCY, 5000)}
    # 40 and 41, each once; not 42 (534 m), 43 (unlocated) or 44 (a bus).
    assert routes == {"Nancy-Ville": 2, "Near Halt": 1, "Way Station": 0,
                      "Relation Station": 0}
    conn = sqlite3.connect(str(built))
    unnamed = conn.execute("SELECT routes FROM station WHERE name IS NULL").fetchall()
    conn.close()
    assert unnamed == [(2,)]          # 78 m from Nancy-Ville, 89 m from its platform


def test_the_radius_is_in_metres(built):
    with RailStore(built) as store:
        assert [s["name"] for s in store.stations_near(*NANCY, 100)] == ["Nancy-Ville"]
        assert "Far" in [s["name"] for s in store.stations_near(*NANCY, 10_000)]
        assert store.stations_near(0.0, 0.0, 5000) == []


def test_a_schema_4_store_opens_answers_no_names_and_keeps_every_other_lookup(built, tmp_path):
    old = _downgrade_to_schema_4(str(built), str(tmp_path / "old.rail.sqlite"))
    with RailStore(built) as new, RailStore(old) as store:
        assert store.schema == 4
        assert store.stations_near(*NANCY, 5000) == []
        assert store.nearest_station(*NANCY) == new.nearest_station(*NANCY)
        assert store.nearest_station(*NANCY)["uic"] == "8700001"
        box = (48.0, 6.0, 49.0, 7.0)
        assert ({w["id"] for w in store.ways_in_bbox(*box)}
                == {w["id"] for w in new.ways_in_bbox(*box)})


def test_the_local_source_merges_overlapping_regions_without_duplicates(tmp_path):
    from tests.test_rail_source import build_region, ok_entry, write_manifest

    pbf = _write_extract(tmp_path / "x.osm.pbf")
    entries = []
    for region in ("europe/one", "europe/two"):     # the same file, as at a border
        entries.append(ok_entry(region, build_region(str(tmp_path), region, pbf)))
    write_manifest(str(tmp_path), entries)
    found = LocalRailSource(tmp_path).stations_near(*NANCY, 5000)
    names = [s["name"] for s in found]
    assert names[0] == "Nancy-Ville"
    assert sorted(names) == sorted(set(names)) == sorted(
        ["Nancy-Ville", "Near Halt", "Way Station", "Relation Station"])
    assert {s["name"]: s["routes"] for s in found}["Nancy-Ville"] == 2


def test_a_local_source_over_schema_4_stores_answers_no_names(tmp_path):
    from tests.test_rail_source import build_region, ok_entry, write_manifest

    pbf = _write_extract(tmp_path / "x.osm.pbf")
    entry = ok_entry("europe/one", build_region(str(tmp_path), "europe/one", pbf))
    path = tmp_path / store_filename("europe/one")
    old = _downgrade_to_schema_4(str(path), str(tmp_path / "old.sqlite"))
    shutil.move(old, path)
    write_manifest(str(tmp_path), [entry])
    src = LocalRailSource(tmp_path)
    assert src.stations_near(*NANCY, 5000) == []
    assert src.nearest_station(*NANCY, 5000)["uic"] == "8700001"


def test_the_base_source_answers_no_names_without_being_abstract():
    assert "stations_near" not in RailSource.__abstractmethods__
    from src.services.overpass_service import OverpassRailSource
    assert OverpassRailSource().stations_near(*NANCY, 5000) == []
