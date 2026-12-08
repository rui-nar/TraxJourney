"""Trip video overlay drawing quality (docs/plans/VIDEO_CAMERA_QUALITY_PLAN.md, U4):
the route is anti-aliased by supersampling, the mode icons come from 512 px
sources, and the overlay needs nothing at runtime but Pillow.

The overview timing runs only with ``VIDEO_BENCH=1``::

    VIDEO_BENCH=1 pytest tests/test_video_overlay.py -k overview -s
"""
from __future__ import annotations

import ast
import itertools
import math
import os
import sys
import time
from datetime import date
from pathlib import Path

import pytest
from PIL import Image

from src.models.project import Project, ProjectItem
from src.video import overlay as overlay_module
from src.video.camera import (
    TILE_SIZE,
    Shot,
    camera_path,
    frame_count,
    lonlat_to_world,
    overview,
    world_to_lonlat,
)
from src.video.legs import build_legs
from src.video.options import VideoOptions, timeline_for_options
from src.video.overlay import ICON_DIR, MODE_COLORS, Overlay
from src.video.renderer import FrameRenderer
from src.video.timeline import FrameState, Timeline, build_timeline
from tests.test_video_per_day import _activity as _per_day_activity
from tests.test_video_per_day import _project as _per_day_project
from tests.test_video_per_day import _thirty_days
from tests.test_video_renderer import _activity, _benchmark_trip, fake_tile, timeline30

SMALL = (320, 180)


# ── edge straightness ────────────────────────────────────────────────────────

def _segment_overlay(angle_deg: float):
    """An overlay of one straight ride at *angle_deg* below the horizontal on
    screen, the end-card state (the whole route travelled) and a shot that
    frames it across 150 px at 320×180."""
    lat0, lon0 = 0.0, 10.0
    x0, y0 = lonlat_to_world(lon0, lat0)
    run = 0.001                                   # world units along x
    x1, y1 = x0 + run, y0 + run * math.tan(math.radians(angle_deg))
    lon1, lat1 = world_to_lonlat(x1, y1)
    points = [(lat0 + (lat1 - lat0) * k, lon0 + (lon1 - lon0) * k)
              for k in range(2)]
    project = Project(name="Line", activities=[
        _activity(1, "Ride", date(2026, 5, 1), points, 5_000.0, 1200)],
        items=[ProjectItem(item_type="activity", activity_id=1)])
    tl = build_timeline(build_legs(project), 30.0)
    zoom = math.log2(150 / (run * TILE_SIZE))
    shot = Shot(*world_to_lonlat((x0 + x1) / 2, (y0 + y1) / 2), zoom, False)
    return Overlay(tl, SMALL, "Line"), shot, tl.sample(tl.total_s)


def _coverage(angle_deg: float):
    """The route's coverage per pixel, read back from drawing it over black
    and over white: out = a·colour + (1 − a)·background."""
    ov, shot, state = _segment_overlay(angle_deg)
    black = Image.new("RGB", SMALL, (0, 0, 0))
    white = Image.new("RGB", SMALL, (255, 255, 255))
    ov._draw_route(black, shot, state)
    ov._draw_route(white, shot, state)
    b, w = black.getchannel("G").load(), white.getchannel("G").load()
    return [[1 - (w[x, y] - b[x, y]) / 255 for x in range(SMALL[0])] for y in range(SMALL[1])]


def _edge_rms(angle_deg: float) -> float:
    """RMS distance (px) of the stroke's left edge from a straight line. In
    each row of the middle of the segment, the edge's sub-pixel position is
    the row's stroke centre minus the coverage left of it (the interior is
    fully covered); a least-squares line is fitted through those positions."""
    rows = []
    for y, row in enumerate(_coverage(angle_deg)):
        solid = [x for x, a in enumerate(row) if a > 0.5]
        if solid:
            rows.append((y, row, (solid[0] + solid[-1]) // 2))
    rows = rows[len(rows) // 5: -len(rows) // 5]   # clear of the round caps
    ys = [float(y) for y, _, _ in rows]
    es = [xc - sum(row[:xc]) for _, row, xc in rows]
    n = len(ys)
    my, me = sum(ys) / n, sum(es) / n
    slope = sum((y - my) * (e - me) for y, e in zip(ys, es)) / sum((y - my) ** 2 for y in ys)
    return math.sqrt(sum((e - me - slope * (y - my)) ** 2 for y, e in zip(ys, es)) / n)


def test_a_diagonal_route_edge_is_straight():
    """A 45° segment's edge, sampled row by row from the coverage mask, lies
    on a straight line. An exact pixel diagonal is the one slope a hard
    staircase already follows row by row, so the segment is a few degrees off
    it (at 43°), as a real route's always are.

    Measured in the Linux image: before #518 (a hard mask, box-blurred) the
    RMS residual was 0.246 px, which fails; supersampled at ROUTE_SS = 3 it
    is 0.076 px.
    """
    assert _edge_rms(43.0) < 0.12


def test_filtering_only_the_cells_the_route_crosses_changes_no_pixel(monkeypatch):
    """The route is filtered down and pasted cell by cell, only where it may
    be: the frames match filtering the whole route box, zoomed in (where the
    box is most of the frame) and over the whole trip."""
    size = (640, 360)
    tl = build_timeline(build_legs(_benchmark_trip()), 60.0)
    shots = camera_path(tl, 30, size)
    x, y, z = overview(tl, size)
    still = Shot(*world_to_lonlat(x, y), z, False)
    ov = Overlay(tl, size, "Trip")
    base = Image.new("RGB", size, (90, 110, 90))
    cases = [(shots[n], tl.sample(n / 30)) for n in range(40, len(shots), 97)]
    cases += [(still, tl.sample(tl.total_s * k / 7)) for k in range(8)]

    def frames():
        out = []
        for shot, state in cases:
            frame = base.copy()
            ov._draw_route(frame, shot, state)
            out.append(frame.tobytes())
        return out

    by_cell = frames()
    monkeypatch.setattr(overlay_module, "_ROUTE_CELL", 10 ** 6)
    whole_box = frames()
    assert by_cell == whole_box
    assert any(frame != base.tobytes() for frame in by_cell)


# ── icons and dependencies ───────────────────────────────────────────────────

def test_icons_are_loaded_from_512_px_sources():
    for mode in MODE_COLORS:
        with Image.open(ICON_DIR / f"{mode}.png") as img:
            assert img.size == (512, 512)
            assert img.mode == "RGBA"
    overlay_module._icon_source.cache_clear()
    assert overlay_module._icon_source("ride").size == (512, 512)
    icon = overlay_module._icon("ride", 37, MODE_COLORS["ride"])
    assert icon.size == (37, 37)
    # Tinted: the glyph is its alpha, every pixel the requested colour.
    assert [icon.getchannel(k).getextrema() for k in "RGB"] == [
        (c, c) for c in MODE_COLORS["ride"]]
    assert icon.getchannel("A").getextrema() == (0, 255)


def test_an_unknown_mode_falls_back_to_the_other_icon():
    a = overlay_module._icon("sledge", 24, (1, 2, 3))
    b = overlay_module._icon("other", 24, (1, 2, 3))
    assert a.tobytes() == b.tobytes()


def test_the_overlay_imports_nothing_at_runtime_but_pillow():
    tree = ast.parse(Path(overlay_module.__file__).read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            roots.add(node.module.split(".")[0])
    third_party = roots - set(sys.stdlib_module_names) - {"__future__", "src"}
    assert third_party == {"PIL"}


# ── overview HUD layout (docs/reviews/VIDEO_CAMERA_QUALITY_PLAN.md F1-3) ─────

USUAL_CORNERS = {"date": "tl", "speed": "bl", "counters": "br"}


def _ride_trip(corners, name="Ride"):
    """One ride through *corners* (lon, lat) near the equator, 40 points per
    side, as a timeline."""
    points = []
    for (lon0, lat0), (lon1, lat1) in zip(corners, corners[1:]):
        points += [(lat0 + (lat1 - lat0) * k / 40, lon0 + (lon1 - lon0) * k / 40)
                   for k in range(40)]
    points.append((corners[-1][1], corners[-1][0]))
    project = Project(name=name, activities=[
        _activity(1, "Ride", date(2026, 5, 1), points, 200_000.0, 20_000)],
        items=[ProjectItem(item_type="activity", activity_id=1)])
    return build_timeline(build_legs(project), 30.0)


def _to_frame(ov: Overlay):
    shot = ov.overview_shot()
    scale = TILE_SIZE * 2 ** shot.zoom
    cx, cy = lonlat_to_world(shot.lon, shot.lat)

    def project(lon, lat):
        x, y = lonlat_to_world(lon, lat)
        return ov.size[0] / 2 + (x - cx) * scale, ov.size[1] / 2 + (y - cy) * scale
    return project


def _hidden(ov: Overlay):
    """Route points and clip-frame marker positions inside a panel rectangle
    of *ov*'s layout, at the overview shot."""
    project = _to_frame(ov)
    points = [project(lon, lat) for leg in ov.timeline.legs for lon, lat in leg.points()]
    points += [project(s.lon, s.lat) for s in ov._clip_states()]
    rects = ov.hud_rects().values()
    return [(x, y) for x, y in points
            if any(r[0] <= x < r[2] and r[1] <= y < r[3] for r in rects)]


# Paris to Lyon at 250×180: the Paris ride starts under the date panel. At
# 16:9 this trip reaches no corner, so it's framed narrower here. The second
# trip ends in the south-east corner at a real video size: west, north, then
# south-east, so the other three corners are clear.
_CLEAR_CASES = {
    "paris_lyon": (timeline30, (250, 180)),
    "ends_south_east": (lambda: _ride_trip([(-0.8, 0.0), (0.0, 0.45), (0.8, -0.45)]),
                        (1280, 720)),
}


@pytest.mark.parametrize("case", sorted(_CLEAR_CASES))
def test_overview_keeps_the_route_and_marker_clear_of_the_panels(case):
    tl_fn, size = _CLEAR_CASES[case]
    tl = tl_fn()
    usual = Overlay(tl, size, "Trip")
    # The trip does reach a panel in its usual corner: without the overview
    # layout this test fails.
    assert usual.hud_corners == USUAL_CORNERS
    assert _hidden(usual)

    ov = Overlay(tl, size, "Trip", camera="overview")
    assert ov.hud_corners != USUAL_CORNERS
    assert not ov.route_over_hud
    assert _hidden(ov) == []


@pytest.mark.parametrize("camera", ["variable", "fixed", "fixed_strict"])
def test_the_other_modes_keep_the_usual_corners(camera):
    """Where overview moves the panels, the other modes don't."""
    tl, size = timeline30(), (250, 180)
    assert FrameRenderer(tl, size, "Trip", tile_fetcher=fake_tile,
                         camera="overview").overlay.hud_corners != USUAL_CORNERS
    ov = FrameRenderer(tl, size, "Trip", tile_fetcher=fake_tile, camera=camera).overlay
    assert ov.hud_corners == USUAL_CORNERS
    assert not ov.route_over_hud


def test_a_route_in_all_four_corners_is_drawn_over_the_panels():
    """A Z through all four corners: no layout is clear, so the travelled
    route is drawn over the panels, in its own colour, not under their
    translucent fill."""
    size = (1280, 720)
    tl = _ride_trip([(-0.8, 0.45), (0.8, 0.45), (-0.8, -0.45), (0.8, -0.45)])
    ov = Overlay(tl, size, "Z", camera="overview")
    assert ov.route_over_hud
    shot = ov.overview_shot()
    state = ov._clip_states()[-1]                  # the whole route travelled
    project = _to_frame(ov)
    end = project(state.lon, state.lat)
    # Points along the route (not its uncapped ends) away from the marker.
    under = [(round(x), round(y)) for lon, lat in list(tl.legs[0].points())[1:-1]
             for x, y in [project(lon, lat)]
             if math.dist((x, y), end) > ov.marker_d * 2
             and any(r[0] + 2 <= x < r[2] - 2 and r[1] + 2 <= y < r[3] - 2
                     for r in ov.hud_rects().values())]
    assert under

    base = Image.new("RGB", size, (90, 110, 90))
    over = ov.draw(base.copy(), shot, state)
    assert all(over.getpixel(p) == MODE_COLORS["ride"] for p in under)
    ov.route_over_hud = False                      # the usual order: panels on top
    below = ov.draw(base.copy(), shot, state)
    assert all(below.getpixel(p) != MODE_COLORS["ride"] for p in under)


def test_the_overview_layout_is_deterministic_and_fixed_for_the_video():
    tl, size = timeline30(), (250, 180)
    a = Overlay(tl, size, "Trip", camera="overview")
    b = Overlay(tl, size, "Trip", camera="overview")
    assert a.hud_corners == b.hud_corners
    assert a.hud_rects() == b.hud_rects()
    # Every clip frame's panels lie inside the video's panel rectangles.
    black = Image.new("RGB", size, (0, 0, 0))
    states = a._clip_states()
    for state in states[::max(1, len(states) // 25)]:
        hud = black.copy()
        a._draw_hud(hud, state)
        assert hud.getbbox() is not None
        for r in a.hud_rects().values():
            hud.paste((0, 0, 0), r)
        assert hud.getbbox() is None


# ── real-time rest days and 10 s videos (VIDEO_LENGTH_OPTIONS_PLAN U4) ───────

def test_a_rest_day_has_no_speed_badge_and_shows_its_date():
    tl = timeline_for_options(_thirty_days(), VideoOptions(pacing="per_day", seconds_per_day=1.0))
    ov = Overlay(tl, SMALL, "Trip")
    rest = tl.sample(tl.title_s + 2.5)      # 3 May, between the rides of days 2 and 5
    ride = tl.sample(tl.title_s + 0.5)
    assert rest.idle and not ride.idle
    rows = ov._hud_rows(rest)
    assert rows["speed"] == []
    assert [text for _, text, _ in rows["date"]] == ["Day 3 · 3 May 2026"]
    assert ov._hud_rows(ride)["speed"]
    # Drawn: the speed panel's corner (bottom left) stays empty on the rest day.
    w, h = SMALL
    for state, badge in ((rest, False), (ride, True)):
        hud = Image.new("RGB", SMALL, (0, 0, 0))
        ov._draw_hud(hud, state)
        assert ov.hud_corners["speed"] == "bl"
        assert (hud.crop((0, h // 2, w // 2, h)).getbbox() is not None) == badge
        assert hud.crop((0, 0, w // 2, h // 2)).getbbox() is not None      # the date


def _ten_seconds(pacing: str):
    """A 10 s video at 8 fps: the benchmark trip in fit pacing, or two rides
    three days apart in real-time at 0.5 s a day (stretched to the minimum),
    with two rest days."""
    if pacing == "fit":
        return build_timeline(build_legs(_benchmark_trip()), 10.0, fps=8)
    project = _per_day_project(_per_day_activity(1, date(2026, 5, 1)),
                               _per_day_activity(2, date(2026, 5, 4)))
    return timeline_for_options(project, VideoOptions(pacing="per_day", seconds_per_day=0.5),
                                fps=8)


@pytest.mark.parametrize("camera", ["variable", "overview", "fixed", "fixed_strict"])
@pytest.mark.parametrize("pacing", ["fit", "per_day"])
def test_a_ten_second_video_renders_every_frame(camera, pacing):
    tl = _ten_seconds(pacing)
    assert tl.total_s == 10.0
    assert any(tl.sample(n / tl.fps).idle for n in range(80)) == (pacing == "per_day")
    frames = FrameRenderer(tl, SMALL, "Trip", tile_fetcher=fake_tile, camera=camera)
    try:
        sizes = [frames.frame(n).size for n in range(frame_count(tl, tl.fps))]
    finally:
        frames.close()
    assert sizes == [SMALL] * 80


def test_the_cards_of_a_ten_second_video_are_opaque_long_enough_to_read():
    """The 1.0 s title is fully opaque for its first 0.5 s, then fades out
    by the first clip; the 1.5 s end card fades in over 0.5 s and holds the
    last second."""
    tl = build_timeline(build_legs(_benchmark_trip()), 10.0)
    assert (tl.title_s, tl.end_s) == (1.0, 1.5)
    ov = Overlay(tl, SMALL, "Trip")
    cards = [ov._card_alpha(tl.sample(n / 30)) for n in range(300)]
    opaque = [n for n, (card, a) in enumerate(cards) if card is ov.title_card and a >= 1.0]
    assert opaque == list(range(16))                     # 0 … 0.5 s
    assert cards[29][0] is ov.title_card and 0 < cards[29][1] < 0.1
    assert cards[30][0] is None                          # the first clip frame
    opaque = [n for n, (card, a) in enumerate(cards) if card is ov.end_card and a >= 1.0]
    assert opaque == list(range(270, 300))               # 9.0 … 10 s


# ── overview timing ──────────────────────────────────────────────────────────

@pytest.mark.skipif(not os.environ.get("VIDEO_BENCH"), reason="manual benchmark: VIDEO_BENCH=1")
def test_overlay_timing_at_the_overview_1080p():
    """``Overlay.draw`` on its own at 1080p, over a still overview shot of the
    benchmark trip — the worst case for the route box (~85% of the frame) —
    at 120 states spread over the video. Reports ms per frame."""
    size = (1920, 1080)
    tl = build_timeline(build_legs(_benchmark_trip()), 60.0)
    x, y, z = overview(tl, size)
    shot = Shot(*world_to_lonlat(x, y), z, False)
    ov = Overlay(tl, size, "Two weeks in France & Italy")
    base = Image.new("RGB", size, (90, 110, 90))
    states = [tl.sample(tl.total_s * k / 120) for k in range(120)]
    ov.draw(base.copy(), shot, states[60])          # warm the caches
    elapsed = 0.0
    for state in states:
        frame = base.copy()
        start = time.perf_counter()
        ov.draw(frame, shot, state)
        elapsed += time.perf_counter() - start
    print(f"\nBENCH overlay at overview 1080p: {elapsed / len(states) * 1000:.1f} ms/frame")


# ── the faded rest of the trip (VIDEO_OVERVIEW_FRAMING_PLAN U2, D4) ──────────

BASE_RGB = (90, 110, 90)


def _world_box(*legs):
    xs, ys = zip(*(lonlat_to_world(lon, lat) for leg in legs for lon, lat in leg.points()))
    return min(xs), min(ys), max(xs), max(ys)


def _context_legs(ov: Overlay, strokes):
    """One leg per stroke of frame pixels ((x0, y0), (x1, y1)) at *ov*'s
    overview shot."""
    shot = ov.overview_shot()
    scale = TILE_SIZE * 2 ** shot.zoom
    cx, cy = lonlat_to_world(shot.lon, shot.lat)

    def lonlat(p):
        return world_to_lonlat(cx + (p[0] - ov.size[0] / 2) / scale,
                               cy + (p[1] - ov.size[1] / 2) / scale)
    return tuple(_ride_trip([lonlat(a), lonlat(b)]).legs[0] for a, b in strokes)


def test_without_a_context_the_overlay_has_no_faded_layer(monkeypatch):
    tl = _ride_trip([(-0.8, 0.0), (0.8, 0.3)])
    ov = Overlay(tl, (320, 180), "Trip", camera="overview")
    assert ov.context is None

    def refuse(*args):
        raise AssertionError("no context, no layer")
    monkeypatch.setattr(Overlay, "_build_context", refuse)
    base = Image.new("RGB", (320, 180), BASE_RGB)
    for state in (tl.sample(0.0), ov._clip_states()[-1], tl.sample(tl.total_s)):
        ov.draw(base.copy(), ov.overview_shot(), state)


def _todays_draw(ov: Overlay, frame, shot, state):
    """``Overlay.draw`` as it was before the faded layer: the same calls, none
    for a context."""
    if state.kind == "clip" and ov.route_over_hud:
        ov._draw_hud(frame, state)
        ov._draw_route(frame, shot, state)
        ov._draw_marker(frame, shot, state)
    elif state.kind == "clip":
        ov._draw_route(frame, shot, state)
        ov._draw_marker(frame, shot, state)
        ov._draw_hud(frame, state)
    else:
        ov._draw_route(frame, shot, state)
    card, a = ov._card_alpha(state)
    if card is not None:
        ov._paste_card(frame, card, a)
    return frame


@pytest.mark.parametrize("tl_fn,size", [(timeline30, (250, 180)),
                                        (lambda: _ride_trip([(-0.8, 0.0), (0.0, 0.45), (0.8, -0.45)]),
                                         (1280, 720))])
def test_with_an_empty_context_frames_are_byte_identical_to_todays(tl_fn, size):
    tl = tl_fn()
    assert tl.context == ()
    ov = Overlay(tl, size, "Trip", camera="overview")
    shot = ov.overview_shot()
    clips = ov._clip_states()
    states = [tl.sample(0.0), tl.sample(tl.title_s * 0.9), clips[0], clips[len(clips) // 2],
              clips[-1], tl.sample(tl.clips_end_s + 0.1), tl.sample(tl.total_s)]
    assert {s.kind for s in states} == {"title", "clip", "end"}
    base = Image.new("RGB", size, BASE_RGB)
    for state in states:
        assert (ov.draw(base.copy(), shot, state).tobytes()
                == _todays_draw(ov, base.copy(), shot, state).tobytes())


def test_the_faded_trip_is_lighter_than_the_basemap_and_fainter_than_the_route():
    size = (1280, 720)
    selection = [(-0.8, 0.3), (0.8, 0.3)]
    tl = _ride_trip(selection)
    context = _context_legs(Overlay(tl, size, "Trip", camera="overview"),
                            [((100, 600), (1180, 600))])
    tl.context = context
    ov = Overlay(tl, size, "Trip", camera="overview")
    shot = ov.overview_shot()
    state = ov._clip_states()[0]                         # the route barely begun
    frame = ov.draw(Image.new("RGB", size, BASE_RGB), shot, state)

    project = _to_frame(ov)
    sx, sy = project(0.0, 0.3)
    faint = frame.getpixel((round(sx), int(sy)))          # the selection, untravelled
    faded = frame.getpixel((640, 600))
    assert all(b < f < s for b, f, s in zip(BASE_RGB, faded, faint))
    # Alpha 64 (two thirds of the faint line's 96) over the basemap, white.
    assert overlay_module._CONTEXT_ALPHA == 64
    for b, f in zip(BASE_RGB, faded):
        assert abs(f - (b + (255 - b) * 64 / 255)) <= 2


def test_the_faded_layer_is_built_once_over_a_videos_frames(monkeypatch):
    size = (320, 180)
    tl = _ride_trip([(-0.8, 0.0), (0.8, 0.3)])
    ov0 = Overlay(tl, size, "Trip", camera="overview")
    tl.context = _context_legs(ov0, [((20, 150), (300, 150))])
    ov = Overlay(tl, size, "Trip", camera="overview")
    builds = []
    original = Overlay._build_context
    monkeypatch.setattr(Overlay, "_build_context",
                        lambda self, shot: builds.append(shot) or original(self, shot))
    shot = ov.overview_shot()
    base = Image.new("RGB", size, BASE_RGB)
    states = [tl.sample(tl.total_s * k / 40) for k in range(41)]
    assert {s.kind for s in states} >= {"title", "clip", "end"}
    for state in states:
        ov.draw(base.copy(), shot, state)
    assert len(builds) == 1


def test_the_hud_never_covers_the_selection_to_spare_the_faded_trip():
    size = (1280, 720)
    tl = _ride_trip([(-0.8, 0.0), (0.0, 0.45), (0.8, -0.45)])
    baseline = Overlay(tl, size, "Trip", camera="overview")
    assert not baseline.route_over_hud and baseline.hud_corners != USUAL_CORNERS
    w, h = size
    # A faded stroke through every corner the selection leaves clear.
    strokes = [((0, 20), (400, 20)), ((0, 40), (400, 40)), ((0, 60), (400, 60)),
               ((w - 400, 20), (w, 20)), ((w - 400, 40), (w, 40)),
               ((w - 400, 60), (w, 60)), ((0, h - 60), (400, h - 60)),
               ((0, h - 40), (400, h - 40)), ((0, h - 20), (400, h - 20))]
    tl.context = _context_legs(baseline, strokes)
    ov = Overlay(tl, size, "Trip", camera="overview")
    assert ov.hud_corners != USUAL_CORNERS
    assert not ov.route_over_hud
    assert _hidden(ov) == []


def test_the_hud_avoids_the_faded_trip_when_a_corner_is_free_of_both():
    size = (1280, 720)
    tl = _ride_trip([(-0.8, -0.02), (0.8, 0.02)])
    baseline = Overlay(tl, size, "Trip", camera="overview")
    assert baseline.hud_corners == USUAL_CORNERS          # every corner is clear
    h = size[1]
    tl.context = _context_legs(baseline, [((0, h - y), (400, h - y)) for y in (20, 35, 50, 65)])
    ov = Overlay(tl, size, "Trip", camera="overview")
    assert set(ov.hud_corners.values()) == {"tl", "tr", "br"}
    assert not ov.route_over_hud
    assert _hidden(ov) == []


@pytest.mark.parametrize("size,d", [((1920, 1080), 40), ((1280, 720), 27), ((320, 180), 7),
                                    ((1080, 1920), 40), ((720, 1280), 27), ((180, 320), 7)])
def test_the_marker_is_3_75_percent_of_the_frame_short_side(size, d):
    """Half the 7.5 % it was before 2026-12-04 (owner), of the short side: the disc's diameter,
    and a sprite (halo included) no wider than 1.45 times it."""
    ov = Overlay(_ride_trip([(0.0, 0.0), (0.5, 0.5)]), size, "Trip")
    assert ov.marker_d == d
    sprite = overlay_module._marker("ride", ov.marker_d)
    assert sprite.width == sprite.height <= round(d * 1.45) + 1


# ── portrait frames (docs/plans/MOBILE_VIDEO_FORMAT_PLAN.md, U2: D3, D4) ─────

_TWINS = [((720, 1280), (1280, 720)), ((1080, 1920), (1920, 1080))]
_PORTRAIT = [p for p, _ in _TWINS]


def _widest_state(ov: Overlay) -> FrameState:
    """A clip frame with the widest realistic HUD: a three-digit day, the
    widest month name, a four-digit speed, every mode's counter at five
    digits."""
    stack = ov.hud
    month = max(range(12), key=lambda i: overlay_module._text_width(f"28 {overlay_module._MONTHS[i]}", stack))
    return FrameState(
        kind="clip", t=1.0, clip_index=0, sub_index=0, leg_index=0, lon=0.0, lat=0.0,
        heading=0.0, mode="ride", speed_kmh=1234.0,
        km_by_mode={m: 12345.0 for m in MODE_COLORS}, date=date(2026, month + 1, 28), day=365)


def _all_modes(size):
    ov = Overlay(_ride_trip([(0.0, 0.0), (0.5, 0.5)]), size, "Trip")
    ov.modes = list(MODE_COLORS)
    return ov


def _panel_rects(ov: Overlay, corners):
    rows = ov._hud_rows(_widest_state(ov))
    return {role: ov._panel_rect(corners[role], *ov._panel_size(rows[role])[:2])
            for role in rows}


def _overlaps(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


@pytest.mark.parametrize("portrait,wide", _TWINS)
def test_a_portrait_frame_draws_at_the_size_of_its_wide_twin(portrait, wide):
    p = Overlay(_ride_trip([(0.0, 0.0), (0.5, 0.5)]), portrait, "Trip")
    w = Overlay(_ride_trip([(0.0, 0.0), (0.5, 0.5)]), wide, "Trip")
    for name in ("faint_w", "line_w", "casing_w", "marker_d", "margin", "hud_px"):
        assert getattr(p, name) == getattr(w, name), name
    assert p.hud.size_px == w.hud.size_px
    assert p.hud_small.size_px == w.hud_small.size_px


@pytest.mark.parametrize("size", [s for pair in _TWINS for s in pair])
@pytest.mark.parametrize("layout", ["default"] + [
    "".join(p) for p in itertools.permutations(("tl", "bl", "br", "tr"), 3)])
def test_the_widest_hud_keeps_inside_the_content_rectangle_and_apart(size, layout):
    ov = _all_modes(size)
    corners = (overlay_module._DEFAULT_HUD if layout == "default"
               else [layout[i:i + 2] for i in (0, 2, 4)])
    rects = _panel_rects(ov, dict(zip(overlay_module._HUD_ROLES, corners)))
    left, top, right, bottom = ov.content_rect()
    for role, r in rects.items():
        assert left <= r[0] and r[2] <= right and top <= r[1] and r[3] <= bottom, role
    for a, b in itertools.combinations(rects, 2):
        assert not _overlaps(rects[a], rects[b]), (a, b)


@pytest.mark.parametrize("size", _PORTRAIT)
def test_portrait_panels_avoid_the_feed_safe_area(size):
    w, h = size
    ov = _all_modes(size)
    for corners in itertools.permutations(("tl", "bl", "br", "tr"), 3):
        rects = _panel_rects(ov, dict(zip(overlay_module._HUD_ROLES, corners)))
        for role, r in rects.items():
            assert r[1] >= 0.10 * h and r[3] <= 0.80 * h, (corners, role)
            if corners[overlay_module._HUD_ROLES.index(role)] == "br":
                assert r[2] <= 0.88 * w, (corners, role)


@pytest.mark.parametrize("size", [(1280, 720), (1920, 1080), (320, 180)])
def test_a_wide_frame_has_no_safe_area(size):
    w, h = size
    ov = Overlay(_ride_trip([(0.0, 0.0), (0.5, 0.5)]), size, "Trip")
    m = ov.margin
    assert ov.content_rect() == (m, m, w - m, h - m)
    assert ov._panel_rect("tl", 50, 20) == (m, m, m + 50, m + 20)
    assert ov._panel_rect("br", 50, 20) == (w - m - 50, h - m - 20, w - m, h - m)


@pytest.mark.parametrize("size", [(180, 320), (320, 180)])
def test_preview_size_cards_keep_long_text_inside_the_frame(size, monkeypatch):
    long_title = "A very long trip title of exactly sixty characters, no less!"[:60]
    monkeypatch.setattr(overlay_module, "_date_range", lambda tl: long_title)
    monkeypatch.setattr(Timeline, "km_totals", property(
        lambda self: {m: 12345678.0 for m in MODE_COLORS}))
    w, h = size
    ov = Overlay(_ride_trip([(0.0, 0.0), (0.5, 0.5)]), size, long_title)
    ov.modes = list(MODE_COLORS)
    for card in (ov._title_card(long_title), ov._end_card(long_title)):
        left, top, right, bottom = card.rgb.getbbox()
        assert left >= (w - 0.85 * w) / 2 - 1 and right <= (w + 0.85 * w) / 2 + 1
        c_left, c_top, c_right, c_bottom = ov.content_rect()
        assert top >= c_top - 1 and bottom <= c_bottom + 1


def test_ellipsize_shortens_text_that_cannot_fit_and_keeps_text_that_does():
    stack = overlay_module._stack("bold", 8)
    long_text = "A very long trip title of exactly sixty characters, no less!"
    limit = overlay_module._text_width(long_text, stack) / 3
    fitted_stack, text = overlay_module._fit_text(long_text, "bold", 8, limit)
    assert fitted_stack.size_px == 8
    assert text.endswith("…") and len(text) < len(long_text)
    assert overlay_module._text_width(text, stack) <= limit
    assert overlay_module._fit_text("Short", "bold", 8, 1000)[1] == "Short"


@pytest.mark.parametrize("size", [s for pair in _TWINS for s in pair])
def test_the_widest_cards_keep_inside_the_content_rectangle(size, monkeypatch):
    long_title = "A very long trip title of exactly sixty characters, no less!"[:60]
    assert len(long_title) == 60
    monkeypatch.setattr(overlay_module, "_date_range", lambda tl: long_title)
    monkeypatch.setattr(Timeline, "km_totals", property(
        lambda self: {m: 12345678.0 for m in MODE_COLORS}))
    w, h = size
    ov = Overlay(_ride_trip([(0.0, 0.0), (0.5, 0.5)]), size, long_title)
    ov.modes = list(MODE_COLORS)
    for card in (ov._title_card(long_title), ov._end_card(long_title)):
        left, top, right, bottom = card.rgb.getbbox()
        assert left >= (w - 0.85 * w) / 2 - 1 and right <= (w + 0.85 * w) / 2 + 1
        c_left, c_top, c_right, c_bottom = ov.content_rect()
        assert top >= c_top - 1 and bottom <= c_bottom + 1


def test_ellipsize_logs_once_when_a_long_text_needs_many_passes(caplog):
    stack = overlay_module._stack("bold", 8)
    long_text = "x" * 500
    with caplog.at_level("WARNING", logger=overlay_module.__name__):
        out = overlay_module._ellipsize(long_text, stack, 180 * 0.85)
    assert out.endswith("…") and len(out) < len(long_text)
    records = [r for r in caplog.records if r.name == overlay_module.__name__]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "500" in message and str(len(out)) in message and " ms" in message


def test_ellipsize_logs_nothing_for_text_that_fits(caplog):
    stack = overlay_module._stack("bold", 8)
    with caplog.at_level("WARNING", logger=overlay_module.__name__):
        assert overlay_module._ellipsize("Short", stack, 1000) == "Short"
    assert not [r for r in caplog.records if r.name == overlay_module.__name__]


def test_end_card_shortens_a_row_too_long_even_at_the_floor_size(monkeypatch):
    # A mode outside MODE_LABELS falls back to its title-cased name.
    mode = "a_very_long_mode_name_that_cannot_fit_a_narrow_preview_row_at_any_size"
    monkeypatch.setattr(Timeline, "km_totals", property(lambda self: {mode: 12345678.0}))
    seen = []
    real = overlay_module._ellipsize
    monkeypatch.setattr(overlay_module, "_ellipsize",
                        lambda text, stack, width: seen.append(real(text, stack, width))
                        or seen[-1])
    size = (180, 320)
    w, h = size
    ov = Overlay(_ride_trip([(0.0, 0.0), (0.5, 0.5)]), size, "Trip")
    ov.modes = [mode]
    card = ov._end_card("Trip")
    assert any(s.endswith("…") and mode.title() not in s for s in seen)
    left, top, right, bottom = card.rgb.getbbox()
    assert left >= (w - 0.85 * w) / 2 - 1 and right <= (w + 0.85 * w) / 2 + 1


# ── the end card's mark and map credit (docs/plans/BRAND_MARK_PLAN.md, #713) ──

def _end_card_texts(monkeypatch, brand_mark: bool):
    seen = []
    real = overlay_module._fit_text
    monkeypatch.setattr(overlay_module, "_fit_text",
                        lambda text, *a: seen.append(text) or real(text, *a))
    Overlay(_ride_trip([(0.0, 0.0), (0.5, 0.5)]), SMALL, "Trip", brand_mark=brand_mark)
    return seen


def test_the_end_card_prints_the_mark_then_the_map_credit(monkeypatch):
    from src.brand import BRAND_MARK
    from src.poster.tile_stitcher import MAP_CREDIT
    assert _end_card_texts(monkeypatch, True)[-2:] == [BRAND_MARK, MAP_CREDIT]


def test_without_the_mark_the_end_card_prints_the_map_credit_only(monkeypatch):
    from src.brand import BRAND_MARK
    from src.poster.tile_stitcher import MAP_CREDIT
    texts = _end_card_texts(monkeypatch, False)
    assert texts[-1] == MAP_CREDIT and BRAND_MARK not in texts


def test_the_overlay_draws_the_mark_by_default():
    assert Overlay(_ride_trip([(0.0, 0.0), (0.5, 0.5)]), SMALL, "Trip").brand_mark is True


@pytest.mark.parametrize("size", [(1280, 720), (720, 1280), (320, 180), (180, 320)])
def test_the_mark_makes_the_end_cards_footer_taller(size):
    tl = _ride_trip([(0.0, 0.0), (0.5, 0.5)])
    heights = {}
    for mark in (True, False):
        _, top, _, bottom = Overlay(tl, size, "Trip", brand_mark=mark).end_card.rgb.getbbox()
        heights[mark] = bottom - top
    assert heights[True] > heights[False]


@pytest.mark.parametrize("brand_mark", [True, False])
@pytest.mark.parametrize("size", [s for pair in _TWINS for s in pair] + [(320, 180), (180, 320)])
def test_the_widest_end_card_keeps_its_footer_inside_the_content_rectangle(
        size, brand_mark, monkeypatch):
    long_title = "A very long trip title of exactly sixty characters, no less!"[:60]
    monkeypatch.setattr(Timeline, "km_totals", property(
        lambda self: {m: 12345678.0 for m in MODE_COLORS}))
    w, h = size
    ov = Overlay(_ride_trip([(0.0, 0.0), (0.5, 0.5)]), size, long_title, brand_mark=brand_mark)
    ov.modes = list(MODE_COLORS)
    left, top, right, bottom = ov._end_card(long_title).rgb.getbbox()
    assert left >= (w - 0.85 * w) / 2 - 1 and right <= (w + 0.85 * w) / 2 + 1
    c_left, c_top, c_right, c_bottom = ov.content_rect()
    assert top >= c_top - 1 and bottom <= c_bottom + 1


def test_the_product_name_is_never_a_literal_in_the_overlay():
    """The mark's text lives in src/brand.py only (the plan's conventions)."""
    assert "TraxJourney" not in Path(overlay_module.__file__).read_text(encoding="utf-8")


def test_the_frame_renderer_hands_the_choice_to_the_overlay():
    tl = _ride_trip([(0.0, 0.0), (0.5, 0.5)])
    for mark in (True, False):
        frames = FrameRenderer(tl, SMALL, "Trip", tile_fetcher=fake_tile, brand_mark=mark)
        assert frames.overlay.brand_mark is mark
