"""Stage-timing instrumentation (``renderer.py``) and the benchmark/frame-dump
CLI (``bench.py``) added for docs/plans/VIDEO_CAMERA_QUALITY_PLAN.md, D4/U1.

Reuses ``tests/test_video_renderer.py``'s fakes and DB fixture rather than
duplicating them (``fake_tile``, ``timeline30``, ``SMALL``, ``needs_ffmpeg``,
``db``).
"""
from __future__ import annotations

import logging
import pstats
import re
import time

import pytest
from PIL import Image

import src.poster.tile_stitcher as tile_stitcher
import src.video.bench as bench
import src.video.renderer as renderer
from src.video.renderer import FrameRenderer, encode, render_timeline
from tests.test_video_renderer import SMALL, db, fake_tile, needs_ffmpeg, timeline30  # noqa: F401


# ── stage timings (renderer.py) ─────────────────────────────────────────────

@needs_ffmpeg
def test_stage_totals_sum_to_the_measured_wall_time(tmp_path, caplog):
    """The render summary's five per-stage ms/frame figures, multiplied back
    up by the frame count, cover nearly all of the render's own ``elapsed_s``:
    at least 90%, and (bar rounding) never more than the 100% they're part
    of. This is what catches a stage that silently stops being timed.

    The check is against the renderer's own ``elapsed_s``, not a clock run
    around ``render_timeline``: the fixed per-render setup outside
    ``encode()``'s timing window (building the ``FrameRenderer``, starting
    ffmpeg) depends on the machine and on the size of the calling process's
    heap, and CI once spent 0.88 s there, failing a check whose stages
    covered 98% of ``elapsed_s`` (#535). docs/VIDEO.md documents that the
    stages add up to ``elapsed_s``. Every stage is timed inside that window,
    so the upper bound allows only the summary's 2-decimal rounding of the
    five ms/frame figures (times 900 frames) and of ``elapsed_s``; it also
    catches the window's start moving past a timed stage.

    The whole 30s/900-frame timeline is rendered, not a short clip of it:
    the time inside the window that no stage covers (closing ffmpeg and
    waiting for it to finish encoding) is paid once per render, so a short
    render lets it dominate ``elapsed_s`` and starve this check regardless
    of how complete the stage accounting actually is."""
    tl = timeline30()
    with caplog.at_level(logging.INFO, logger="src.video.renderer"):
        render_timeline(tl, SMALL, tmp_path / "video.mp4", title="Trip",
                        tile_fetcher=fake_tile, frame_range=range(0, 900))

    lines = [r.getMessage() for r in caplog.records if "video render summary" in r.getMessage()]
    assert len(lines) == 1
    line = lines[0]
    frames = int(re.search(r"frames=(\d+)", line).group(1))
    assert frames == 900
    elapsed_s = float(re.search(r"elapsed_s=([\d.]+)", line).group(1))
    stage_ms = {
        name: float(re.search(rf"\b{name}_ms=([\d.]+)", line).group(1))
        for name in ("fetch", "stitch", "basemap", "overlay", "write")
    }
    stage_total_s = sum(stage_ms.values()) / 1000 * frames
    assert stage_total_s >= 0.90 * elapsed_s
    assert stage_total_s <= elapsed_s + 0.03


@needs_ffmpeg
def test_setup_time_is_reported_outside_elapsed(tmp_path, caplog, monkeypatch):
    """``setup_s`` covers what ``elapsed_s`` doesn't (#539): building the
    FrameRenderer (here its band planning, slowed by 0.3 s) and starting
    ffmpeg (slowed by 0.2 s). Neither delay is in ``elapsed_s``: the two
    figures together never exceed the wall time measured around the render,
    which they would if ``elapsed_s`` counted either delay as well."""
    real_plan_bands, real_popen = renderer.plan_bands, renderer.subprocess.Popen

    def slow_plan_bands(*args, **kwargs):
        time.sleep(0.3)
        return real_plan_bands(*args, **kwargs)

    def slow_popen(*args, **kwargs):
        time.sleep(0.2)
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(renderer, "plan_bands", slow_plan_bands)
    monkeypatch.setattr(renderer.subprocess, "Popen", slow_popen)
    tl = timeline30()
    start = time.perf_counter()
    with caplog.at_level(logging.INFO, logger="src.video.renderer"):
        render_timeline(tl, SMALL, tmp_path / "video.mp4", title="Trip",
                        tile_fetcher=fake_tile, frame_range=range(0, 30))
    measured = time.perf_counter() - start

    lines = [r.getMessage() for r in caplog.records if "video render summary" in r.getMessage()]
    assert len(lines) == 1
    setup = float(re.search(r"setup_s=([\d.]+)", lines[0]).group(1))
    elapsed = float(re.search(r"elapsed_s=([\d.]+)", lines[0]).group(1))
    assert setup >= 0.5
    assert elapsed + setup <= measured + 0.01   # each rounded to 2 decimals


@needs_ffmpeg
def test_ffmpeg_peak_is_its_own_not_the_renderers(tmp_path, caplog):
    """The summary's ``peak_rss_ffmpeg_mb`` is ffmpeg's own peak (read from
    its ``/proc/<pid>/status`` VmHWM), not the renderer's ``RUSAGE_CHILDREN``
    figure (which, on Linux, is at least the renderer's own RSS at fork
    time). For this small 320x180 render ffmpeg needs far less memory than
    the Python renderer, so the two figures must differ, and ffmpeg's must
    be the smaller one."""
    tl = timeline30()
    frames = FrameRenderer(tl, SMALL, "Trip", tile_fetcher=fake_tile)
    # Two warm-up passes first, so the renderer's own RSS is already at (or
    # very near) its peak before the measured pass's ffmpeg is even forked.
    # RUSAGE_CHILDREN, the pre-fix reading, is *at least* the renderer's own
    # RSS at fork time: with a renderer that still had most of its growing
    # ahead of it, that reading would come out comfortably below the
    # renderer's later, bigger, own peak, passing this test even unfixed.
    # Flattening the renderer's growth first — so its RSS is essentially the
    # same at fork time as at its own final peak — is what actually exposes
    # the bug: RUSAGE_CHILDREN then reports (almost) exactly the renderer's
    # own peak, not ffmpeg's.
    encode(frames, tmp_path / "warmup1.mp4", frame_range=range(0, 90))
    encode(frames, tmp_path / "warmup2.mp4", frame_range=range(0, 90))
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="src.video.renderer"):
        encode(frames, tmp_path / "video.mp4", frame_range=range(0, 90))
    lines = [r.getMessage() for r in caplog.records if "video render summary" in r.getMessage()]
    assert len(lines) == 1
    line = lines[0]
    renderer_mb = float(re.search(r"peak_rss_renderer_mb=([\d.]+)", line).group(1))
    ffmpeg_mb = float(re.search(r"peak_rss_ffmpeg_mb=([\d.]+)", line).group(1))
    assert ffmpeg_mb > 0
    assert ffmpeg_mb != renderer_mb
    assert ffmpeg_mb < renderer_mb


def test_encoder_args_default_matches_ffmpeg_args():
    """Neither *crf* nor *tune* passed (or *tune* explicitly "none") is
    exactly today's command line — no behaviour change by default."""
    assert renderer._encoder_args() is renderer._FFMPEG_ARGS
    assert renderer._encoder_args(tune="none") == renderer._FFMPEG_ARGS


def test_encoder_args_override_reaches_the_command_line():
    args = renderer._encoder_args(crf=18, tune="animation")
    assert args != renderer._FFMPEG_ARGS
    assert args[args.index("-crf") + 1] == "18"
    assert args[args.index("-tune") + 1] == "animation"


# ── bench.py ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("camera", ["variable", "overview", "fixed", "fixed_strict"])
def test_bench_renders_in_the_requested_camera_mode(db, tmp_path, monkeypatch, camera):
    """Every camera mode is wired into the renderer (U3): ``--camera``
    reaches the FrameRenderer the bench encodes."""
    captured = {}

    def fake_encode(frames, out_path, **kwargs):
        captured["camera"] = frames.camera
        out_path.write_bytes(b"")
        return out_path

    monkeypatch.setattr(bench, "encode", fake_encode)
    rc = bench.main(["--project", "Ride trip", "--owner", str(db["owner"]),
                     "--length", "10", "--height", "180", "--camera", camera,
                     "--out", str(tmp_path / "out")])
    assert rc == 0
    assert captured == {"camera": camera}


def test_refuses_an_unknown_camera_mode(capsys):
    with pytest.raises(SystemExit) as info:
        bench.main(["--project", "x", "--owner", "1", "--camera", "zoom"])
    assert info.value.code == 2
    assert "zoom" in capsys.readouterr().err


def test_refuses_a_trip_the_owner_cant_see(db, tmp_path, capsys):
    """``--owner`` names the requester: a trip owned by someone else 404s the
    same way ``get_project`` already does for any other caller."""
    rc = bench.main(["--project", "Ride trip", "--owner", str(db["friend"]),
                     "--length", "10", "--height", "180", "--out", str(tmp_path / "out")])
    assert rc == 1
    assert "no trip" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_bench_plumbs_crf_and_tune_to_encode(db, tmp_path, monkeypatch):
    captured = {}

    def fake_encode(frames, out_path, **kwargs):
        captured.update(kwargs)
        out_path.write_bytes(b"")
        return out_path

    monkeypatch.setattr(bench, "encode", fake_encode)
    rc = bench.main(["--project", "Ride trip", "--owner", str(db["owner"]),
                     "--length", "10", "--height", "180", "--crf", "18",
                     "--tune", "animation", "--out", str(tmp_path / "out")])
    assert rc == 0
    assert captured == {"crf": 18, "tune": "animation"}


def test_bench_defaults_pass_no_encoder_overrides(db, tmp_path, monkeypatch):
    captured = {}

    def fake_encode(frames, out_path, **kwargs):
        captured.update(kwargs)
        out_path.write_bytes(b"")
        return out_path

    monkeypatch.setattr(bench, "encode", fake_encode)
    rc = bench.main(["--project", "Ride trip", "--owner", str(db["owner"]),
                     "--length", "10", "--height", "180", "--out", str(tmp_path / "out")])
    assert rc == 0
    assert captured == {}


@needs_ffmpeg
def test_dump_frames_writes_two_pngs_per_frame_of_the_right_size(db, tmp_path, monkeypatch):
    monkeypatch.setattr(tile_stitcher, "_default_tile_fetcher", lambda: fake_tile)
    out_dir = tmp_path / "out"
    rc = bench.main(["--project", "Ride trip", "--owner", str(db["owner"]),
                     "--length", "10", "--height", "180",
                     "--dump-frames", "0,10", "--out", str(out_dir)])
    assert rc == 0
    for n in (0, 10):
        pre = Image.open(out_dir / f"frame_{n:06d}_pre.png")
        post = Image.open(out_dir / f"frame_{n:06d}_post.png")
        assert pre.size == (320, 180)
        assert post.size == (320, 180)


def test_profile_writes_stats_naming_an_overlay_function(db, tmp_path, monkeypatch):
    """``--profile FILE`` (U3/D10) dumps stats ``pstats.Stats`` can load, that
    cover the overlay drawing (``src/video/overlay.py``), run here through
    ``--preview`` so the test needs no ffmpeg."""
    monkeypatch.setattr(tile_stitcher, "_default_tile_fetcher", lambda: fake_tile)
    profile_path = tmp_path / "bench.prof"
    rc = bench.main(["--project", "Ride trip", "--owner", str(db["owner"]),
                     "--length", "10", "--height", "180", "--preview",
                     "--profile", str(profile_path), "--out", str(tmp_path / "out")])
    assert rc == 0
    stats = pstats.Stats(str(profile_path))
    assert any("overlay.py" in filename for filename, _lineno, _func in stats.stats)


def test_without_profile_flag_no_profiler_is_created(db, tmp_path, monkeypatch):
    monkeypatch.setattr(tile_stitcher, "_default_tile_fetcher", lambda: fake_tile)
    created = []
    real_profile = bench.cProfile.Profile

    def spy(*args, **kwargs):
        created.append(True)
        return real_profile(*args, **kwargs)

    monkeypatch.setattr(bench.cProfile, "Profile", spy)
    rc = bench.main(["--project", "Ride trip", "--owner", str(db["owner"]),
                     "--length", "10", "--height", "180", "--preview",
                     "--out", str(tmp_path / "out")])
    assert rc == 0
    assert created == []


# ── lengths, pacing and selection (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md) ──

def _extend_ride_trip(end="2026-05-31"):
    """Give the one-day "Ride trip" a ``trip_end``, so the days after its
    ride are rest days a selection may name rather than days outside it."""
    from sqlmodel import Session, select

    import models.db as db_module
    from models.project_db import DBProject
    with Session(db_module.engine) as sess:
        proj = sess.exec(select(DBProject).where(DBProject.name == "Ride trip")).one()
        proj.trip_end = end
        sess.add(proj); sess.commit()


def _bench_timeline(db, tmp_path, monkeypatch, *flags):
    """Run the bench with *flags*; the timeline and tile budget it encoded."""
    captured = {}
    real_plan_bands = renderer.plan_bands

    def spy_plan_bands(shots, size, max_tiles):
        captured["max_tiles"] = max_tiles
        return real_plan_bands(shots, size, max_tiles)

    def fake_encode(frames, out_path, **kwargs):
        captured["timeline"] = frames.timeline
        out_path.write_bytes(b"")
        return out_path

    monkeypatch.setattr(renderer, "plan_bands", spy_plan_bands)
    monkeypatch.setattr(bench, "encode", fake_encode)
    rc = bench.main(["--project", "Ride trip", "--owner", str(db["owner"]),
                     "--height", "180", "--out", str(tmp_path / "out"), *flags])
    return rc, captured


def test_bench_renders_a_real_time_selection_with_its_length_tile_budget(
        db, tmp_path, monkeypatch):
    """The ride's day and 16 rest days at 10 s a day: 175.5 s, through the
    API's timeline builder and the length's tile budget (D10, D13)."""
    from datetime import date, timedelta

    from src.video.camera import max_tiles_for
    _extend_ride_trip()
    days = ",".join((date(2026, 5, 1) + timedelta(k)).isoformat() for k in range(17))
    rc, captured = _bench_timeline(db, tmp_path, monkeypatch,
                                   "--seconds-per-day", "10", "--days", days)
    assert rc == 0
    assert captured["timeline"].total_s == 175.5
    assert captured["max_tiles"] == max_tiles_for(175.5)


def test_bench_renders_a_10_s_video(db, tmp_path, monkeypatch):
    rc, captured = _bench_timeline(db, tmp_path, monkeypatch, "--length", "10")
    assert rc == 0
    assert captured["timeline"].total_s == 10.0 and captured["max_tiles"] == 3000


def test_bench_reports_a_selection_with_nothing_to_animate(db, tmp_path, monkeypatch, capsys):
    _extend_ride_trip()
    rc, _ = _bench_timeline(db, tmp_path, monkeypatch, "--days", "2026-05-02")
    assert rc == 1
    assert "nothing to animate" in capsys.readouterr().err


def test_bench_reports_a_real_time_video_over_the_maximum(db, tmp_path, monkeypatch, capsys):
    from datetime import date, timedelta
    _extend_ride_trip()
    days = ",".join((date(2026, 5, 1) + timedelta(k)).isoformat() for k in range(18))
    rc, _ = _bench_timeline(db, tmp_path, monkeypatch, "--seconds-per-day", "10",
                            "--days", days)                   # 185.5 s
    assert rc == 1
    assert "over 180 s" in capsys.readouterr().err


def test_bench_reports_days_outside_the_trip(db, tmp_path, monkeypatch, capsys):
    rc, captured = _bench_timeline(db, tmp_path, monkeypatch, "--seconds-per-day", "1",
                                   "--days", "2026-04-30,2026-05-01")
    assert rc == 1 and "timeline" not in captured
    assert "not in the trip: 2026-04-30" in capsys.readouterr().err


@pytest.mark.parametrize("flags", [["--seconds-per-day", "1.25"], ["--days", "2026-05-xx"],
                                   ["--seconds-per-day", "0"]])
def test_bench_refuses_bad_options(flags, capsys):
    with pytest.raises(SystemExit) as info:
        bench.main(["--project", "x", "--owner", "1", *flags])
    assert info.value.code == 2


def test_the_timeline_cli_takes_the_same_options_and_prints_rest_days(db, capsys):
    """``python -m src.video`` shares the bench's option flags; a rest day of
    a real-time video is printed as such, not as the leg it holds on."""
    from src.video.__main__ import main
    from src.video.options import real_time_length
    _extend_ride_trip()
    rc = main(["--project", "Ride trip", "--owner", str(db["owner"]),
               "--seconds-per-day", "5", "--days", "2026-05-01,2026-05-02"])
    assert rc == 0
    out = capsys.readouterr().out
    assert out.startswith(f"{real_time_length(2, 5.0):g} s video:")
    assert "2026-05-02  rest day   5.00 s" in out


# ── overview framing (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md) ─────────────

def test_bench_frames_the_whole_trip_and_fades_the_rest(db, tmp_path, monkeypatch):
    """``--framing``/``--context`` reach the timeline the bench encodes; the
    one-day trip has no rest to fade."""
    rc, captured = _bench_timeline(db, tmp_path, monkeypatch, "--camera", "overview",
                                   "--days", "2026-05-01", "--framing", "trip",
                                   "--context", "faded")
    assert rc == 0
    assert captured["timeline"].frame_box is not None
    assert captured["timeline"].context == ()
    rc, captured = _bench_timeline(db, tmp_path, monkeypatch, "--camera", "overview",
                                   "--days", "2026-05-01")
    assert rc == 0 and captured["timeline"].frame_box is None


@pytest.mark.parametrize("flags", [
    ["--framing", "trip", "--days", "2026-05-01"],                        # variable camera
    ["--camera", "fixed", "--context", "faded", "--days", "2026-05-01"],
    ["--camera", "overview", "--framing", "trip"],                        # no days
    ["--camera", "overview", "--framing", "whole", "--days", "2026-05-01"],
])
def test_bench_refuses_overview_options_outside_an_overview_selection(flags):
    with pytest.raises(SystemExit) as info:
        bench.main(["--project", "x", "--owner", "1", *flags])
    assert info.value.code == 2


def test_the_timeline_cli_prints_the_whole_trip_box_with_trip_bounds(db, capsys):
    from src.video.__main__ import main
    rc = main(["--project", "Ride trip", "--owner", str(db["owner"]), "--length", "10",
               "--days", "2026-05-01", "--framing", "trip",
               "--trip-bounds", "10.5,40.25,20.75,45.5"])
    assert rc == 0
    line = capsys.readouterr().out.splitlines()[-1]
    assert line.startswith("overview frames the whole trip:")
    assert "E 20.75" in line and "S 40.25" in line


@pytest.mark.parametrize("bounds", ["1,2,3", "20,40,10,45", "0,95,1,96", "a,b,c,d"])
def test_the_timeline_cli_refuses_a_bad_trip_bounds(bounds):
    from src.video.__main__ import main
    with pytest.raises(SystemExit) as info:
        main(["--project", "x", "--owner", "1", "--days", "2026-05-01", "--framing", "trip",
              "--trip-bounds", bounds])
    assert info.value.code == 2


# ── --format (docs/plans/MOBILE_VIDEO_FORMAT_PLAN.md D1, D8) ─────────────────

@pytest.mark.parametrize("flags, size", [
    ([], (320, 180)),
    (["--format", "wide"], (320, 180)),
    (["--format", "mobile"], (180, 320)),
])
def test_bench_format_sets_the_frame_size(db, tmp_path, monkeypatch, flags, size):
    captured = {}

    def fake_encode(frames, out_path, **kwargs):
        captured["size"] = frames.size
        out_path.write_bytes(b"")
        return out_path

    monkeypatch.setattr(bench, "encode", fake_encode)
    rc = bench.main(["--project", "Ride trip", "--owner", str(db["owner"]),
                     "--length", "10", "--height", "180", "--out", str(tmp_path / "out"), *flags])
    assert rc == 0
    assert captured == {"size": size}


def test_bench_frame_size_for_the_two_tiers():
    assert bench._frame_size(720) == (1280, 720)
    assert bench._frame_size(1080, "wide") == (1920, 1080)
    assert bench._frame_size(720, "mobile") == (720, 1280)
    assert bench._frame_size(1080, "mobile") == (1080, 1920)


def test_bench_refuses_an_unknown_format(capsys):
    with pytest.raises(SystemExit) as info:
        bench.main(["--project", "x", "--owner", "1", "--format", "square"])
    assert info.value.code == 2
    assert "square" in capsys.readouterr().err
