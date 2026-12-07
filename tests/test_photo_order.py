"""Tests for the rank placement helpers in ``api/photo_order.py`` (issue #237)
and the content hashes (issue #566) and sources (issue #33) they carry.

Pure functions, so every test also checks its inputs come back unchanged.
"""
from __future__ import annotations

import copy
import itertools
import json

import pytest

from api.photo_order import (clear, dump_state, fill_hashes, has_hash, load_state, place, remove, replace,
                             rerank, source_of, uuid_with_hash)

_H1, _H2, _H3 = ("a" * 64, "0123456789abcdef" * 4, "f" * 64)


def _state(ranks=None, epoch=0, hashes=None, sources=None):
    return {"epoch": epoch, "ranks": dict(ranks or {}), "hashes": dict(hashes or {}),
            "sources": dict(sources or {})}


def _place_all(arrivals, photos=None, state=None):
    """Feed ``(uuid, rank)`` arrivals through ``place``, checking inputs stay untouched."""
    photos = list(photos or [])
    state = state or _state()
    for uuid, rank in arrivals:
        before = (copy.deepcopy(photos), copy.deepcopy(state))
        new_photos, new_state = place(photos, state, uuid, rank)
        assert (photos, state) == before
        photos, state = new_photos, new_state
    return photos, state


@pytest.mark.parametrize("arrival", list(itertools.permutations(range(5))))
def test_every_arrival_order_ends_in_rank_order(arrival):
    photos, state = _place_all([(f"p{r}", r) for r in arrival])
    assert photos == ["p0", "p1", "p2", "p3", "p4"]
    assert state["ranks"] == {f"p{r}": r for r in range(5)}


@pytest.mark.parametrize("manual_after", range(6))
def test_a_manual_append_during_an_import_ends_after_every_ranked_photo(manual_after):
    arrivals = [(f"p{r}", r) for r in (3, 0, 4, 1, 2)]
    arrivals.insert(manual_after, ("manual", None))
    photos, state = _place_all(arrivals)
    assert photos == ["p0", "p1", "p2", "p3", "p4", "manual"]
    assert "manual" not in state["ranks"]


def test_equal_ranks_keep_arrival_order_and_both_survive():
    photos, state = _place_all([("b", 1), ("first1", 1), ("a", 0), ("second1", 1), ("c", 2)])
    assert photos == ["a", "b", "first1", "second1", "c"]
    assert state["ranks"] == {"a": 0, "b": 1, "first1": 1, "second1": 1, "c": 2}


def test_remove_then_late_arrival_places_correctly():
    # The positional design shifted later slots after a delete; ranks don't.
    photos, state = _place_all([("p0", 0), ("p1", 1), ("p3", 3)])
    before = (copy.deepcopy(photos), copy.deepcopy(state))
    photos2, state2 = remove(photos, state, "p1")
    assert (photos, state) == before
    assert photos2 == ["p0", "p3"]
    assert state2["ranks"] == {"p0": 0, "p3": 3}
    photos3, _ = _place_all([("p2", 2), ("p4", 4)], photos2, state2)
    assert photos3 == ["p0", "p2", "p3", "p4"]


def test_remove_of_an_absent_uuid_changes_nothing():
    photos, state = ["a", "b"], _state({"a": 0}, epoch=2)
    assert remove(photos, state, "zz") == (["a", "b"], _state({"a": 0}, epoch=2))


def test_replace_keeps_position_and_rank():
    photos, state = _place_all([("p0", 0), ("p1", 1), ("p2", 2), ("m", None)])
    before = (copy.deepcopy(photos), copy.deepcopy(state))
    photos2, state2 = replace(photos, state, "p1", "new")
    assert (photos, state) == before
    assert photos2 == ["p0", "new", "p2", "m"]
    assert state2["ranks"] == {"p0": 0, "new": 1, "p2": 2}
    # A later arrival still lands by rank around the replacement.
    photos3, _ = _place_all([("late1", 1)], photos2, state2)
    assert photos3 == ["p0", "new", "late1", "p2", "m"]


def test_replace_of_an_unranked_photo_leaves_the_new_one_unranked():
    photos, state = _place_all([("p0", 0), ("m", None)])
    photos2, state2 = replace(photos, state, "m", "m2")
    assert photos2 == ["p0", "m2"]
    assert state2["ranks"] == {"p0": 0}


def test_replace_of_an_absent_old_returns_none_and_changes_nothing():
    photos, state = ["a", "b"], _state({"a": 0, "b": 1}, epoch=3)
    before = (copy.deepcopy(photos), copy.deepcopy(state))
    assert replace(photos, state, "gone", "new") is None
    assert (photos, state) == before


def test_stale_rank_entries_for_absent_uuids_are_ignored():
    # Archive import rewrote photos_json without touching ranks.
    photos = ["x", "y"]
    state = _state({"ghost0": 0, "ghost9": 9})
    photos2, state2 = place(photos, state, "p5", 5)
    assert photos2 == ["p5", "x", "y"]  # x, y unranked; ghosts don't count
    photos3, _ = place(["p5", "x"], _state({"p5": 5, "ghost2": 2}), "p3", 3)
    assert photos3 == ["p3", "p5", "x"]


def test_placing_an_unranked_uuid_drops_a_stale_rank_for_it():
    photos, state = place([], _state({"u": 4}), "u", None)
    assert photos == ["u"]
    assert state["ranks"] == {}


def test_placing_an_already_present_uuid_is_refused():
    with pytest.raises(ValueError):
        place(["a"], _state(), "a", 0)


def test_place_keeps_the_epoch():
    _, state = place([], _state(epoch=7), "a", 0)
    assert state["epoch"] == 7


@pytest.mark.parametrize("raw", [None, "", "{}", "not json", "[1, 2]", "42", "null",
                                 '{"epoch": "x", "ranks": []}'])
def test_load_state_defaults_on_missing_or_unreadable(raw):
    assert load_state(raw) == {"epoch": 0, "ranks": {}, "hashes": {}, "sources": {}}


def test_load_state_keeps_the_epoch_when_ranks_are_unreadable():
    assert load_state('{"epoch": 4, "ranks": "junk"}') == {"epoch": 4, "ranks": {}, "hashes": {}, "sources": {}}


def test_load_state_drops_malformed_rank_entries_only():
    raw = json.dumps({"epoch": 1, "ranks": {"a": 2, "b": "3", "c": None, "d": True, "e": 0}})
    assert load_state(raw) == {"epoch": 1, "ranks": {"a": 2, "e": 0}, "hashes": {}, "sources": {}}


def test_dump_then_load_round_trips():
    state = _state({"a": 0, "b": 3}, epoch=5, hashes={"a": _H1, "c": _H2})
    before = copy.deepcopy(state)
    assert load_state(dump_state(state)) == state
    assert state == before


def test_dump_writes_all_four_keys():
    assert json.loads(dump_state(_state())) == {"epoch": 0, "ranks": {}, "hashes": {}, "sources": {}}


def test_a_state_written_before_hashes_existed_reads_as_no_hashes():
    assert load_state('{"epoch": 2, "ranks": {"a": 0}}') == {"epoch": 2, "ranks": {"a": 0}, "hashes": {}, "sources": {}}


@pytest.mark.parametrize("hashes", ['"junk"', "[]", "null", "42", '{"a": 1}'])
def test_malformed_hashes_never_reset_the_epoch_or_ranks(hashes):
    raw = '{"epoch": 6, "ranks": {"a": 1}, "hashes": %s}' % hashes
    assert load_state(raw) == {"epoch": 6, "ranks": {"a": 1}, "hashes": {}, "sources": {}}


def test_load_state_drops_malformed_hash_entries_only():
    raw = json.dumps({"epoch": 1, "ranks": {}, "hashes": {
        "ok": _H1,
        "upper": _H1.upper(),
        "short": _H1[:63],
        "long": _H1 + "a",
        "newline": _H1 + "\n",
        "not-hex": "g" * 64,
        "int": 7,
        "none": None,
        "ok2": _H2,
    }})
    assert load_state(raw)["hashes"] == {"ok": _H1, "ok2": _H2}


def test_clear_bumps_the_epoch_and_empties_ranks():
    state = _state({"a": 0, "b": 1}, epoch=2)
    before = copy.deepcopy(state)
    assert clear(state) == {"epoch": 3, "ranks": {}, "hashes": {}, "sources": {}}
    assert state == before
    assert clear(load_state(None)) == {"epoch": 1, "ranks": {}, "hashes": {}, "sources": {}}


# ── Content hashes (issue #566) ─────────────────────────────────────────────

def test_place_with_a_hash_records_it():
    state = _state({"a": 0}, epoch=4, hashes={"a": _H1})
    before = copy.deepcopy(state)
    photos, state2 = place(["a"], state, "b", 1, content_hash=_H2)
    assert state == before
    assert photos == ["a", "b"]
    assert state2 == _state({"a": 0, "b": 1}, epoch=4, hashes={"a": _H1, "b": _H2})


def test_place_of_an_unranked_photo_records_its_hash_too():
    _, state = place([], _state(), "m", None, content_hash=_H1)
    assert state["hashes"] == {"m": _H1}


def test_place_without_a_hash_keeps_the_others_and_drops_a_stale_one_for_it():
    _, state = place(["a"], _state(hashes={"a": _H1, "u": _H2}), "u", None)
    assert state["hashes"] == {"a": _H1}


def test_remove_drops_the_hash():
    photos, state = ["a", "b"], _state({"a": 0, "b": 1}, epoch=2, hashes={"a": _H1, "b": _H2})
    before = (copy.deepcopy(photos), copy.deepcopy(state))
    photos2, state2 = remove(photos, state, "a")
    assert (photos, state) == before
    assert photos2 == ["b"]
    assert state2 == _state({"b": 1}, epoch=2, hashes={"b": _H2})


def test_replace_carries_the_hash_to_the_new_photo():
    photos, state = ["a", "b"], _state({"a": 0}, hashes={"a": _H1, "b": _H2})
    before = (copy.deepcopy(photos), copy.deepcopy(state))
    photos2, state2 = replace(photos, state, "a", "new")
    assert (photos, state) == before
    assert photos2 == ["new", "b"]
    assert state2["hashes"] == {"new": _H1, "b": _H2}
    # The replaced download still counts as present; the original does not
    # come back on a re-import.
    assert has_hash(state2, photos2, _H1)


def test_replace_of_an_unhashed_photo_leaves_the_new_one_unhashed():
    _, state = replace(["m"], _state(hashes={"new": _H3}), "m", "new")
    assert state["hashes"] == {}


def test_clear_empties_the_hashes():
    assert clear(_state(hashes={"a": _H1}, epoch=1))["hashes"] == {}


def test_has_hash_only_counts_photos_in_the_list():
    state = _state(hashes={"a": _H1, "gone": _H2})
    before = copy.deepcopy(state)
    assert has_hash(state, ["a", "b"], _H1)
    assert not has_hash(state, ["a", "b"], _H2)  # stale entry for a removed UUID
    assert not has_hash(state, ["a", "b"], _H3)
    assert not has_hash(_state(), [], _H1)
    assert state == before


def test_has_hash_never_matches_a_missing_hash():
    # "m" is a manual upload: it records no hash, so hashes.get("m") is None.
    state = _state(hashes={"a": _H1})
    assert not has_hash(state, ["a", "m"], None)


@pytest.mark.parametrize("bad", ["", "junk", _H1.upper(), _H1[:63], _H1 + "\n"])
def test_has_hash_never_matches_a_malformed_hash(bad):
    # Even a malformed entry already stored in the state does not match.
    assert not has_hash(_state(hashes={"a": _H1, "m": bad}), ["a", "m"], bad)


# ── Sources (issue #33) ─────────────────────────────────────────────────────

_S1, _S2 = "immich:0b3e7c1a-2d4f-4e8a-9c6b-5f1d2e3a4b5c", "immich:asset-2"


def test_sources_round_trip():
    state = _state({"a": 0}, epoch=3, hashes={"a": _H1}, sources={"a": _S1, "b": _S2})
    before = copy.deepcopy(state)
    assert load_state(dump_state(state)) == state
    assert state == before


def test_a_state_written_before_sources_existed_reads_as_no_sources():
    raw = json.dumps({"epoch": 2, "ranks": {"a": 0}, "hashes": {"a": _H1}})
    assert load_state(raw) == _state({"a": 0}, epoch=2, hashes={"a": _H1})


@pytest.mark.parametrize("sources", ['"junk"', "[]", "null", "42", '{"a": 1}'])
def test_malformed_sources_never_reset_the_epoch_ranks_or_hashes(sources):
    raw = '{"epoch": 6, "ranks": {"a": 1}, "hashes": {"a": "%s"}, "sources": %s}' % (_H1, sources)
    assert load_state(raw) == _state({"a": 1}, epoch=6, hashes={"a": _H1})


def test_load_state_drops_malformed_source_entries_only():
    raw = json.dumps({"epoch": 4, "ranks": {}, "hashes": {}, "sources": {
        "ok": _S1,
        "one-char": "immich:x",
        "max": "immich:" + "A" * 64,
        "too-long": "immich:" + "A" * 65,
        "empty-id": "immich:",
        "other-scheme": "polarsteps:1",
        "bare-id": "asset-2",
        "slash": "immich:a/b",
        "underscore": "immich:a_b",
        "newline": _S2 + "\n",
        "upper-scheme": "IMMICH:a",
        "int": 7,
        "none": None,
    }})
    assert load_state(raw) == _state(epoch=4, sources={
        "ok": _S1, "one-char": "immich:x", "max": "immich:" + "A" * 64})


def test_place_with_a_source_records_it():
    state = _state({"a": 0}, epoch=4, sources={"a": _S1})
    before = copy.deepcopy(state)
    photos, state2 = place(["a"], state, "b", 1, content_hash=_H2, source=_S2)
    assert state == before
    assert photos == ["a", "b"]
    assert state2 == _state({"a": 0, "b": 1}, epoch=4, hashes={"b": _H2}, sources={"a": _S1, "b": _S2})


def test_place_without_a_source_keeps_the_others_and_drops_a_stale_one_for_it():
    _, state = place(["a"], _state(sources={"a": _S1, "u": _S2}), "u", None)
    assert state["sources"] == {"a": _S1}


def test_remove_drops_the_source():
    photos, state = ["a", "b"], _state({"a": 0}, epoch=2, hashes={"a": _H1}, sources={"a": _S1, "b": _S2})
    before = (copy.deepcopy(photos), copy.deepcopy(state))
    photos2, state2 = remove(photos, state, "a")
    assert (photos, state) == before
    assert photos2 == ["b"]
    assert state2 == _state(epoch=2, sources={"b": _S2})


def test_replace_with_a_source_sets_it_and_carries_rank_and_hash():
    photos, state = ["a", "b"], _state({"a": 0}, epoch=5, hashes={"a": _H1}, sources={"b": _S2})
    before = (copy.deepcopy(photos), copy.deepcopy(state))
    photos2, state2 = replace(photos, state, "a", "new", source=_S1)
    assert (photos, state) == before
    assert photos2 == ["new", "b"]
    assert state2 == _state({"new": 0}, epoch=5, hashes={"new": _H1}, sources={"new": _S1, "b": _S2})


def test_replace_never_carries_the_old_source():
    photos, state = ["a", "b"], _state({"a": 0}, hashes={"a": _H1}, sources={"a": _S1, "b": _S2})
    photos2, state2 = replace(photos, state, "a", "new")
    assert photos2 == ["new", "b"]
    assert state2 == _state({"new": 0}, hashes={"new": _H1}, sources={"b": _S2})


def test_replace_with_a_new_source_does_not_keep_the_old_one():
    _, state = replace(["a"], _state(sources={"a": _S1}), "a", "new", source=_S2)
    assert state["sources"] == {"new": _S2}


def test_replace_without_a_source_drops_a_stale_one_for_the_new_uuid():
    _, state = replace(["a"], _state(sources={"new": _S2}), "a", "new")
    assert state["sources"] == {}


def test_clear_empties_the_sources():
    state = _state({"a": 0}, epoch=1, hashes={"a": _H1}, sources={"a": _S1})
    before = copy.deepcopy(state)
    assert clear(state) == _state(epoch=2)
    assert state == before


def test_source_of_ignores_stale_entries():
    state = _state(sources={"a": _S1, "gone": _S2})
    before = copy.deepcopy(state)
    assert source_of(state, ["a", "m"], "a") == _S1
    assert source_of(state, ["a", "m"], "gone") is None  # stale entry for a removed UUID
    assert source_of(state, ["a", "m"], "m") is None  # listed, no source
    assert source_of(_state(), [], "a") is None
    assert state == before


# ── fill_hashes (issue #33, D10 F5) ─────────────────────────────────────────

def test_fill_hashes_fills_only_missing_hashes_and_leaves_everything_else():
    photos = ["a", "b", "c"]
    state = _state({"a": 0, "b": 1}, epoch=7, hashes={"a": _H1, "gone": _H3}, sources={"b": _S1})
    hashes = {"a": _H2, "b": _H2, "c": _H3}
    before = (copy.deepcopy(photos), copy.deepcopy(state), copy.deepcopy(hashes))
    state2 = fill_hashes(photos, state, hashes)
    assert (photos, state, hashes) == before
    assert state2 == _state({"a": 0, "b": 1}, epoch=7, hashes={"a": _H1, "b": _H2, "c": _H3, "gone": _H3},
                            sources={"b": _S1})


def test_fill_hashes_ignores_unlisted_uuids_and_malformed_values():
    photos = ["a", "b", "c", "d", "e"]
    hashes = {"a": _H1.upper(), "b": _H1[:63], "c": None, "d": 7, "e": _H2, "unlisted": _H3}
    assert fill_hashes(photos, _state(), hashes) == _state(hashes={"e": _H2})


def test_fill_hashes_with_nothing_to_fill_returns_an_equal_state():
    state = _state({"a": 0}, epoch=2, hashes={"a": _H1}, sources={"a": _S1})
    assert fill_hashes(["a"], state, {}) == state
    assert fill_hashes(["a"], state, {"a": _H2}) == state


# ── rerank and uuid_with_hash (issue #565) ──────────────────────────────────

def _rerank(photos, state, uuid, rank):
    """``rerank``, checking its inputs come back unchanged."""
    before = (copy.deepcopy(photos), copy.deepcopy(state))
    result = rerank(photos, state, uuid, rank)
    assert (photos, state) == before
    return result


def test_rerank_moves_a_photo_forward_among_ranked_and_unranked_photos():
    photos = ["a", "b", "m", "c"]
    state = _state({"a": 0, "b": 1}, epoch=4)
    # "c" was placed before ranks existed: unranked, after a manual upload.
    photos2, state2 = _rerank(photos, state, "c", 1)
    assert photos2 == ["a", "b", "c", "m"]
    assert state2 == _state({"a": 0, "b": 1, "c": 1}, epoch=4)
    photos3, state3 = _rerank(photos, state, "c", 0)
    assert photos3 == ["a", "c", "b", "m"]
    assert state3["ranks"] == {"a": 0, "b": 1, "c": 0}


def test_rerank_moves_a_photo_backward_among_ranked_and_unranked_photos():
    photos = ["c", "a", "b", "m"]
    state = _state({"c": 0, "a": 1, "b": 2})
    photos2, state2 = _rerank(photos, state, "c", 3)
    assert photos2 == ["a", "b", "c", "m"]
    assert state2["ranks"] == {"a": 1, "b": 2, "c": 3}


def test_rerank_of_an_unranked_photo_ahead_of_ranked_ones():
    # An import from before #237: nothing ranked, wrong order.
    photos = ["p2", "p0", "m", "p1"]
    state = _state()
    for uuid, rank in (("p2", 2), ("p0", 0), ("p1", 1)):
        photos, state = _rerank(photos, state, uuid, rank)
    assert photos == ["p0", "p1", "p2", "m"]
    assert state["ranks"] == {"p0": 0, "p1": 1, "p2": 2}


def test_rerank_keeps_hash_source_and_epoch():
    photos = ["a", "b"]
    state = _state({"a": 0, "b": 1}, epoch=9, hashes={"a": _H1, "b": _H2}, sources={"a": _S1})
    photos2, state2 = _rerank(photos, state, "a", 5)
    assert photos2 == ["b", "a"]
    assert state2 == _state({"a": 5, "b": 1}, epoch=9, hashes={"a": _H1, "b": _H2}, sources={"a": _S1})


def test_rerank_of_an_unknown_uuid_is_a_no_op():
    photos = ["a", "b"]
    state = _state({"a": 0}, epoch=2, hashes={"a": _H1, "gone": _H2}, sources={"b": _S2})
    photos2, state2 = _rerank(photos, state, "gone", 0)
    assert (photos2, state2) == (photos, state)
    assert photos2 is not photos and state2 is not state
    assert state2["ranks"] is not state["ranks"] and state2["hashes"] is not state["hashes"]


def test_rerank_to_the_rank_it_has_returns_an_equal_list_and_state():
    photos, state = ["a", "b", "m"], _state({"a": 0, "b": 1}, hashes={"b": _H1})
    assert _rerank(photos, state, "b", 1) == (photos, state)


def test_uuid_with_hash_finds_the_first_listed_photo():
    state = _state(hashes={"a": _H1, "b": _H2, "c": _H2})
    before = copy.deepcopy(state)
    assert uuid_with_hash(state, ["a", "b", "c"], _H2) == "b"
    assert uuid_with_hash(state, ["c", "b"], _H2) == "c"
    assert uuid_with_hash(state, ["a"], _H3) is None
    assert state == before


def test_uuid_with_hash_ignores_stale_entries():
    state = _state(hashes={"a": _H1, "gone": _H2})
    assert uuid_with_hash(state, ["a", "b"], _H2) is None


@pytest.mark.parametrize("bad", [None, "", "junk", _H1.upper(), _H1[:63], _H1 + "\n"])
def test_uuid_with_hash_never_matches_a_missing_or_malformed_hash(bad):
    # Even a malformed entry already stored in the state does not match.
    assert uuid_with_hash(_state(hashes={"a": _H1, "m": bad}), ["a", "m", "u"], bad) is None
