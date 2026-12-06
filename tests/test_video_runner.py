"""Trip video job lifecycle: runner, interrupt path, sweeps (docs/plans/TRIP_VIDEO_PLAN.md, U6).

Every transition is a compare-and-set (Convention 6), and the consent
geometry of D2 is gone after every terminal path (Convention 2). The renderer
(U5) is faked through ``job_runner._renderer``.
"""
from __future__ import annotations

import json
import logging
import os
import stat
import time
from pathlib import Path

import polyline as polyline_lib
import pytest
from sqlmodel import Session, SQLModel, create_engine

import models.db as db_module
import src.jobs.worker as worker_mod
import src.video.job_runner as runner
from models.project_db import DBProject, DBVideoJob
from models.user import UserInfo
from src.video import paths
from src.video.options import TripBounds

SECRET_LINE = polyline_lib.encode([(48.123456, 2.654321), (48.2, 2.7)])


class _FakeMail:
    def __init__(self):
        self.sent = []

    async def send(self, message):
        self.sent.append(message)


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}",
                           connect_args={"check_same_thread": False, "timeout": 30})
    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(paths, "_DATA_DIR", tmp_path / "data")
    mail = _FakeMail()
    monkeypatch.setattr(runner, "get_email_service", lambda: mail)
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://app.example")
    with Session(engine) as sess:
        user = UserInfo(display_name="A", email="a@example.com")
        sess.add(user); sess.commit(); sess.refresh(user)
        proj = DBProject(user_info_id=user.id, name="My Trip")
        sess.add(proj); sess.commit(); sess.refresh(proj)
        uid, pid = user.id, proj.id

    def make_job(status="pending", geometry=True, **kw) -> int:
        with Session(engine) as sess:
            job = DBVideoJob(project_id=pid, user_info_id=uid, status=status,
                             request_json=json.dumps({"length_s": 30, "height": 720}),
                             download_token=f"tok-{time.time_ns()}", **kw)
            sess.add(job); sess.commit(); sess.refresh(job)
            job_id = job.id
        if geometry:
            paths.write_job_geometry(uid, job_id, {7: SECRET_LINE})
        return job_id

    def job(job_id) -> DBVideoJob:
        with Session(engine) as sess:
            return sess.get(DBVideoJob, job_id)

    return type("Env", (), dict(engine=engine, uid=uid, pid=pid, mail=mail,
                                make_job=staticmethod(make_job), job=staticmethod(job)))


def _fake_renderer(monkeypatch, *, raises=None, during=None):
    calls = []

    def render_video(*, job_id, user_info_id, project_id, request, out_path,
                     geometry, progress, trip_bounds=None):
        calls.append(dict(job_id=job_id, geometry=geometry, request=request,
                          trip_bounds=trip_bounds))
        progress(0.5, "frames")
        Path(out_path).write_bytes(b"\x00" * 2048)
        if during is not None:
            during(job_id)
        if raises is not None:
            raise raises
        return Path(out_path)

    monkeypatch.setattr(runner, "_renderer", lambda: render_video)
    return calls


def _geometry_exists(env, job_id) -> bool:
    return paths.geometry_path(env.uid, job_id).exists()


# ── run_video_job ────────────────────────────────────────────────────────────

def test_happy_path_renders_emails_and_deletes_the_geometry(env, monkeypatch):
    calls = _fake_renderer(monkeypatch)
    job_id = env.make_job()

    runner.run_video_job(job_id)

    job = env.job(job_id)
    assert job.status == "done"
    assert job.started_at is not None and job.progress == 1.0
    assert job.expires_at == pytest.approx(job.completed_at + 30 * 24 * 3600)
    assert Path(job.result_path) == paths.result_path(env.uid, job_id)
    assert Path(job.result_path).exists() and job.size_bytes == 2048
    assert calls[0]["geometry"] == {7: SECRET_LINE}
    assert not _geometry_exists(env, job_id)
    assert len(env.mail.sent) == 1
    assert f"https://app.example/video/{job.download_token}" in env.mail.sent[0].text_body
    assert SECRET_LINE not in env.mail.sent[0].text_body


def test_the_stored_camera_reaches_the_renderer(env, monkeypatch):
    """The job's request, camera included, is what the renderer gets
    (docs/plans/VIDEO_CAMERA_QUALITY_PLAN.md D1); a row written before the field
    existed reaches it without one, which ``render_video`` reads as
    ``"variable"`` (tests/test_video_camera_render.py)."""
    calls = _fake_renderer(monkeypatch)
    old = env.make_job()
    new = env.make_job()
    with Session(env.engine) as sess:
        job = sess.get(DBVideoJob, new)
        job.request_json = json.dumps({"length_s": 30, "height": 720, "width": 1280,
                                       "camera": "overview"})
        sess.add(job); sess.commit()

    runner.run_video_job(old)
    runner.run_video_job(new)

    assert "camera" not in calls[0]["request"]
    assert calls[1]["request"]["camera"] == "overview"


@pytest.mark.parametrize("exc, reason", [
    (ValueError(f"bad line {SECRET_LINE}"), runner.REASON_RENDER_FAILED),
    (MemoryError(), runner.REASON_OUT_OF_MEMORY),
])
def test_a_failed_render_stores_a_fixed_reason_never_the_exception_text(
        env, monkeypatch, caplog, exc, reason):
    _fake_renderer(monkeypatch, raises=exc)
    job_id = env.make_job()

    with caplog.at_level(logging.DEBUG):
        runner.run_video_job(job_id)

    job = env.job(job_id)
    assert job.status == "failed"
    assert job.error_message == reason
    assert "bad line" not in job.error_message
    assert SECRET_LINE not in caplog.text
    assert "bad line" not in caplog.text  # logged by type and traceback only
    assert not _geometry_exists(env, job_id)
    assert not paths.result_path(env.uid, job_id).exists()  # partial MP4 removed
    assert len(env.mail.sent) == 1 and "could not be made" in env.mail.sent[0].subject
    assert SECRET_LINE not in env.mail.sent[0].text_body


def test_a_missing_renderer_fails_the_job_cleanly(env, monkeypatch):
    def _missing():
        raise ImportError("no module named src.video.renderer")
    monkeypatch.setattr(runner, "_renderer", _missing)
    job_id = env.make_job()

    runner.run_video_job(job_id)

    assert env.job(job_id).status == "failed"
    assert env.job(job_id).error_message == runner.REASON_RENDER_FAILED
    assert not _geometry_exists(env, job_id)


def test_a_job_failed_by_a_sweep_stays_failed_when_the_runner_picks_it_up(env, monkeypatch):
    calls = _fake_renderer(monkeypatch)
    job_id = env.make_job()
    runner.mark_video_job_interrupted(job_id, runner.REASON_NEVER_STARTED)
    assert len(env.mail.sent) == 1

    runner.run_video_job(job_id)

    job = env.job(job_id)
    assert job.status == "failed"
    assert job.error_message == runner.REASON_NEVER_STARTED
    assert calls == []
    assert not paths.result_path(env.uid, job_id).exists()
    assert not paths.video_dir(env.uid, job_id).exists()
    assert len(env.mail.sent) == 1  # no second email


def test_a_job_failed_while_rendering_discards_the_render_and_sends_nothing_more(
        env, monkeypatch):
    def sweep_meanwhile(job_id):
        runner.mark_video_job_interrupted(job_id, runner.REASON_TIMED_OUT)

    _fake_renderer(monkeypatch, during=sweep_meanwhile)
    job_id = env.make_job()

    runner.run_video_job(job_id)

    job = env.job(job_id)
    assert job.status == "failed" and job.error_message == runner.REASON_TIMED_OUT
    assert job.result_path is None
    assert not paths.result_path(env.uid, job_id).exists()
    assert not _geometry_exists(env, job_id)
    assert [m.subject for m in env.mail.sent] == ["Your video of My Trip could not be made"]


def test_progress_is_not_written_once_the_row_left_running(env, monkeypatch):
    def fail_then_progress(job_id):
        runner.mark_video_job_interrupted(job_id, runner.REASON_TIMED_OUT)

    seen = {}

    def render_video(*, job_id, progress, out_path, **_):
        fail_then_progress(job_id)
        progress(0.9, "encoding")
        seen["stage"] = env.job(job_id).stage
        return Path(out_path)

    monkeypatch.setattr(runner, "_renderer", lambda: render_video)
    job_id = env.make_job()
    runner.run_video_job(job_id)
    assert seen["stage"] != "encoding"
    assert env.job(job_id).status == "failed"


# ── mark_video_job_interrupted and the worker mapping ────────────────────────

def test_interrupted_fails_a_running_job_deletes_geometry_and_emails_once(env):
    job_id = env.make_job(status="running", started_at=time.time())

    runner.mark_video_job_interrupted(job_id, "killed")
    runner.mark_video_job_interrupted(job_id, "killed again")

    job = env.job(job_id)
    assert job.status == "failed" and job.error_message == "killed"
    assert not _geometry_exists(env, job_id)
    assert len(env.mail.sent) == 1


def test_interrupted_is_a_no_op_on_a_done_job(env):
    job_id = env.make_job(status="done", geometry=False)
    runner.mark_video_job_interrupted(job_id, "killed")
    assert env.job(job_id).status == "done"
    assert env.mail.sent == []


class _FakeRQJob:
    def __init__(self, args):
        self.args = args
        self.id = "rq-1"


def test_a_killed_video_work_horse_fails_its_job(env):
    job_id = env.make_job(status="running", started_at=time.time())

    worker_mod._work_horse_killed_handler(
        _FakeRQJob((runner.run_video_job, job_id)), 123, 9, None)

    job = env.job(job_id)
    assert job.status == "failed"
    assert "likely out of memory" in job.error_message
    assert not _geometry_exists(env, job_id)


# ── worker-startup sweep ─────────────────────────────────────────────────────

def test_worker_startup_sweep_fails_running_rows_and_leaves_pending_ones(env):
    running = env.make_job(status="running", started_at=time.time())
    pending = env.make_job(status="pending")

    assert runner.sweep_stale_running_video_jobs() == 1

    assert env.job(running).status == "failed"
    assert env.job(running).error_message == runner.REASON_WORKER_RESTARTED
    assert not _geometry_exists(env, running)
    assert env.job(pending).status == "pending"
    assert _geometry_exists(env, pending)


class _FakeWorker:
    order = []

    def __init__(self, queues, connection=None, work_horse_killed_handler=None):
        self.queues = queues

    def work(self, with_scheduler):
        _FakeWorker.order.append(("work", tuple(self.queues)))


@pytest.mark.parametrize("queues, swept", [(["video"], True), (["resolve", "poster"], False),
                                           ([], True)])
def test_the_worker_sweeps_only_when_it_consumes_video_and_before_working(
        monkeypatch, queues, swept):
    _FakeWorker.order = []
    monkeypatch.setenv("REDIS_URL", "redis://example:6379/0")
    monkeypatch.setattr(worker_mod, "_connect_with_retry", lambda: object())
    monkeypatch.setattr("rq.Worker", _FakeWorker)
    monkeypatch.setattr(runner, "sweep_stale_running_video_jobs",
                        lambda: _FakeWorker.order.append(("sweep",)))

    assert worker_mod.main(queues) == 0

    names = [step[0] for step in _FakeWorker.order]
    assert names == (["sweep", "work"] if swept else ["work"])


# ── hourly sweep ─────────────────────────────────────────────────────────────

def test_hourly_sweep_fails_stale_jobs_by_age_and_leaves_younger_ones(env):
    now = time.time()
    old_running = env.make_job(status="running", started_at=now - runner.JOB_TIMEOUT_S - 301)
    young_running = env.make_job(status="running", started_at=now - runner.JOB_TIMEOUT_S - 60)
    old_pending = env.make_job(status="pending", created_at=now - 24 * 3600 - 60)
    young_pending = env.make_job(status="pending", created_at=now - 23 * 3600)

    result = runner.sweep_video_jobs(now=now)

    assert result["failed"] == 2
    assert env.job(old_running).status == "failed"
    assert env.job(old_running).error_message == runner.REASON_TIMED_OUT
    assert env.job(old_pending).status == "failed"
    assert env.job(old_pending).error_message == runner.REASON_NEVER_STARTED
    assert env.job(young_running).status == "running"
    assert env.job(young_pending).status == "pending"
    assert not _geometry_exists(env, old_running)
    assert not _geometry_exists(env, old_pending)


def test_hourly_sweep_never_deletes_geometry_of_a_pending_or_running_job(env):
    """However old the file, and however long past the job timeout."""
    now = time.time()
    pending = env.make_job(status="pending", created_at=now - 23 * 3600)
    running = env.make_job(status="running", started_at=now - 10 * 60)
    for job_id in (pending, running):
        old = now - 10 * runner.JOB_TIMEOUT_S
        os.utime(paths.geometry_path(env.uid, job_id), (old, old))

    runner.sweep_video_jobs(now=now)

    assert _geometry_exists(env, pending)
    assert _geometry_exists(env, running)


def test_hourly_sweep_deletes_geometry_left_by_a_terminal_or_missing_job(env):
    done = env.make_job(status="done")
    failed = env.make_job(status="failed")
    orphan = paths.write_job_geometry(env.uid, 999_999, {1: SECRET_LINE})

    result = runner.sweep_video_jobs()

    assert result["geometry_deleted"] == 3
    assert not _geometry_exists(env, done)
    assert not _geometry_exists(env, failed)
    assert not orphan.exists()


def test_hourly_sweep_expires_old_videos_and_deletes_the_file(env):
    now = time.time()
    expired = env.make_job(status="done", geometry=False, expires_at=now - 1)
    kept = env.make_job(status="done", geometry=False, expires_at=now + 3600)
    for job_id in (expired, kept):
        out = paths.result_path(env.uid, job_id)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")

    assert runner.sweep_video_jobs(now=now)["expired"] == 1

    assert env.job(expired).status == "expired"
    assert not paths.result_path(env.uid, expired).exists()
    assert env.job(kept).status == "done"
    assert paths.result_path(env.uid, kept).exists()
    assert env.mail.sent == []


# ── paths ────────────────────────────────────────────────────────────────────

def test_geometry_round_trips_and_delete_is_idempotent(env):
    path = paths.write_job_geometry(env.uid, 5, {3: SECRET_LINE})
    assert path.parent == paths.video_dir(env.uid, 5)
    assert paths.read_job_geometry(env.uid, 5) == {3: SECRET_LINE}
    paths.delete_job_geometry(5)
    paths.delete_job_geometry(5)
    assert paths.read_job_geometry(env.uid, 5) is None


# ── previews (docs/plans/VIDEO_PREVIEW_PLAN.md D2, D5, D7) ─────────────────────────

def _fake_preview_renderer(monkeypatch, *, raises=None, during=None):
    """The preview renderer, faked; the video renderer must not be called."""
    calls = []

    def render_preview(*, job_id, user_info_id, project_id, request, out_path,
                       geometry, progress, trip_bounds=None):
        calls.append(dict(job_id=job_id, geometry=geometry, request=request,
                          out_path=Path(out_path), trip_bounds=trip_bounds))
        progress(0.5, "rendering")
        Path(out_path).write_bytes(b"RIFF" + b"\x00" * 60)
        if during is not None:
            during(job_id)
        if raises is not None:
            raise raises
        return Path(out_path)

    def render_video(**_):
        raise AssertionError("a preview must not run the video renderer")

    monkeypatch.setattr(runner, "_preview_renderer", lambda: render_preview)
    monkeypatch.setattr(runner, "_renderer", lambda: render_video)
    return calls


def _preview(env, status="pending", geometry=True, **kw) -> int:
    return env.make_job(status=status, geometry=geometry, kind="preview", **kw)


def test_a_preview_renders_a_webp_kept_an_hour_with_no_email(env, monkeypatch):
    calls = _fake_preview_renderer(monkeypatch)
    job_id = _preview(env)

    runner.run_video_preview_job(job_id)

    job = env.job(job_id)
    assert job.status == "done" and job.progress == 1.0
    assert Path(job.result_path) == runner.preview_result_path(env.uid, job_id)
    assert Path(job.result_path).parent == paths.video_dir(env.uid, job_id)
    assert Path(job.result_path).suffix == ".webp" and Path(job.result_path).exists()
    assert job.expires_at == pytest.approx(job.completed_at + 3600)
    assert calls[0]["geometry"] == {7: SECRET_LINE}
    assert not _geometry_exists(env, job_id)
    assert env.mail.sent == []


@pytest.mark.parametrize("exc, reason", [
    (ValueError(f"bad line {SECRET_LINE}"), runner.REASON_RENDER_FAILED),
    (MemoryError(), runner.REASON_OUT_OF_MEMORY),
])
def test_a_failed_preview_stores_a_fixed_reason_and_sends_no_email(
        env, monkeypatch, caplog, exc, reason):
    _fake_preview_renderer(monkeypatch, raises=exc)
    job_id = _preview(env)

    with caplog.at_level(logging.DEBUG):
        runner.run_video_preview_job(job_id)

    job = env.job(job_id)
    assert job.status == "failed" and job.error_message == reason
    assert job.started_at is not None and job.completed_at is not None
    assert SECRET_LINE not in caplog.text and "bad line" not in caplog.text
    assert not _geometry_exists(env, job_id)
    assert not paths.video_dir(env.uid, job_id).exists()
    assert env.mail.sent == []


def test_a_preview_failed_while_rendering_discards_it_and_sends_nothing(env, monkeypatch):
    def sweep_meanwhile(job_id):
        runner.mark_video_job_interrupted(job_id, runner.REASON_TIMED_OUT)

    _fake_preview_renderer(monkeypatch, during=sweep_meanwhile)
    job_id = _preview(env)

    runner.run_video_preview_job(job_id)

    job = env.job(job_id)
    assert job.status == "failed" and job.result_path is None
    assert not paths.video_dir(env.uid, job_id).exists()
    assert env.mail.sent == []


def test_an_interrupted_preview_is_failed_with_no_email(env):
    job_id = _preview(env, status="running", started_at=time.time())

    runner.mark_video_job_interrupted(job_id, "killed")

    job = env.job(job_id)
    assert job.status == "failed" and job.error_message == "killed"
    assert not _geometry_exists(env, job_id)
    assert env.mail.sent == []


def test_a_killed_preview_work_horse_fails_its_job_with_no_email(env):
    job_id = _preview(env, status="running", started_at=time.time())

    worker_mod._work_horse_killed_handler(
        _FakeRQJob((runner.run_video_preview_job, job_id)), 123, 9, None)

    job = env.job(job_id)
    assert job.status == "failed"
    assert "preview" in job.error_message and "likely out of memory" in job.error_message
    assert not _geometry_exists(env, job_id)
    assert env.mail.sent == []


def test_worker_startup_sweep_leaves_a_running_preview_alone(env):
    video = env.make_job(status="running", started_at=time.time())
    preview = _preview(env, status="running", started_at=time.time())

    assert runner.sweep_stale_running_video_jobs() == 1

    assert env.job(video).status == "failed"
    assert env.job(preview).status == "running"
    assert _geometry_exists(env, preview)
    assert len(env.mail.sent) == 1  # the video's


def test_hourly_sweep_fails_previews_by_their_own_age_with_no_email(env):
    now = time.time()
    old_running = _preview(env, status="running", started_at=now - 300 - 5 * 60 - 1)
    young_running = _preview(env, status="running", started_at=now - 300 - 5 * 60 + 60)
    old_pending = _preview(env, status="pending", created_at=now - 3600 - 1)
    young_pending = _preview(env, status="pending", created_at=now - 3600 + 60)
    # Full videos of the same ages keep the video limits.
    video_running = env.make_job(status="running", started_at=now - 300 - 5 * 60 - 1)
    video_pending = env.make_job(status="pending", created_at=now - 3600 - 1)

    result = runner.sweep_video_jobs(now=now)

    assert result["failed"] == 2
    assert env.job(old_running).status == "failed"
    assert env.job(old_running).error_message == runner.REASON_TIMED_OUT
    assert env.job(old_pending).status == "failed"
    assert env.job(old_pending).error_message == runner.REASON_NEVER_STARTED
    assert not _geometry_exists(env, old_running)
    assert not _geometry_exists(env, old_pending)
    for job_id in (young_running, young_pending):
        assert env.job(job_id).status in ("running", "pending")
        assert _geometry_exists(env, job_id)
    assert env.job(video_running).status == "running"
    assert env.job(video_pending).status == "pending"
    assert env.mail.sent == []


def test_hourly_sweep_expires_a_preview_an_hour_after_it_was_done(env, monkeypatch):
    _fake_preview_renderer(monkeypatch)
    job_id = _preview(env)
    runner.run_video_preview_job(job_id)
    job = env.job(job_id)
    assert Path(job.result_path).exists()

    assert runner.sweep_video_jobs(now=job.completed_at + 3599)["expired"] == 0
    assert runner.sweep_video_jobs(now=job.completed_at + 3601)["expired"] == 1

    assert env.job(job_id).status == "expired"
    assert not paths.video_dir(env.uid, job_id).exists()
    assert env.mail.sent == []


def test_the_video_runner_still_emails_for_a_video(env, monkeypatch):
    """The preview branches key on the row's kind: a video keeps its emails
    on success, failure, interruption and the hourly sweep."""
    _fake_renderer(monkeypatch)
    ok = env.make_job()
    runner.run_video_job(ok)
    _fake_renderer(monkeypatch, raises=ValueError("boom"))
    bad = env.make_job()
    runner.run_video_job(bad)
    killed = env.make_job(status="running", started_at=time.time())
    runner.mark_video_job_interrupted(killed, "killed")
    stale = env.make_job(status="running", started_at=time.time() - runner.STALE_RUNNING_S - 1)
    runner.sweep_video_jobs()

    subjects = [m.subject for m in env.mail.sent]
    assert subjects.count("Your video of My Trip is ready") == 1
    assert subjects.count("Your video of My Trip could not be made") == 3
    assert env.job(stale).status == "failed"


# ── trip bounds (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md D7) ─────────────────

TRIP_BOUNDS = TripBounds(west=1.25, south=40.5, east=3.75, north=42.25)


def _bounds_exists(env, job_id) -> bool:
    return paths.bounds_path(env.uid, job_id).exists()


def _with_bounds(env, job_id) -> int:
    paths.write_job_bounds(env.uid, job_id, TRIP_BOUNDS)
    return job_id


def test_bounds_round_trip_0600_and_delete_is_idempotent(env):
    path = paths.write_job_bounds(env.uid, 5, TRIP_BOUNDS)
    assert path.parent == paths.video_dir(env.uid, 5)
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert paths.read_job_bounds(env.uid, 5) == TRIP_BOUNDS
    paths.delete_job_geometry(5)
    paths.delete_job_geometry(5)
    assert paths.read_job_bounds(env.uid, 5) is None
    assert paths.read_job_bounds(env.uid, 6) is None


def test_the_bounds_reach_the_renderer_and_are_deleted_with_the_geometry(env, monkeypatch):
    calls = _fake_renderer(monkeypatch)
    with_bounds = _with_bounds(env, env.make_job())
    without = env.make_job()

    runner.run_video_job(with_bounds)
    runner.run_video_job(without)

    assert env.job(with_bounds).status == "done"
    assert calls[0]["trip_bounds"] == TRIP_BOUNDS
    assert calls[1]["trip_bounds"] is None
    assert not _bounds_exists(env, with_bounds) and not _geometry_exists(env, with_bounds)


def test_a_preview_gets_its_bounds_and_deletes_them(env, monkeypatch):
    calls = _fake_preview_renderer(monkeypatch)
    job_id = _with_bounds(env, _preview(env))

    runner.run_video_preview_job(job_id)

    assert env.job(job_id).status == "done"
    assert calls[0]["trip_bounds"] == TRIP_BOUNDS
    assert not _bounds_exists(env, job_id)


def test_every_terminal_path_deletes_the_bounds(env, monkeypatch):
    _fake_renderer(monkeypatch, raises=ValueError("boom"))
    failed = _with_bounds(env, env.make_job())
    runner.run_video_job(failed)

    swept_first = _with_bounds(env, env.make_job())
    runner.mark_video_job_interrupted(swept_first, runner.REASON_NEVER_STARTED)
    runner.run_video_job(swept_first)          # its row is failed: not started

    interrupted = _with_bounds(env, env.make_job(status="running", started_at=time.time()))
    runner.mark_video_job_interrupted(interrupted, "killed")

    unqueued = _with_bounds(env, env.make_job())
    runner.fail_unqueued_video_job(unqueued)

    killed = _with_bounds(env, env.make_job(status="running", started_at=time.time()))
    worker_mod._work_horse_killed_handler(
        _FakeRQJob((runner.run_video_job, killed)), 123, 9, None)

    for job_id in (failed, swept_first, interrupted, unqueued, killed):
        assert env.job(job_id).status == "failed"
        assert not _bounds_exists(env, job_id), job_id


def test_hourly_sweep_deletes_stray_bounds_and_keeps_a_live_jobs(env):
    now = time.time()
    done = _with_bounds(env, env.make_job(status="done", geometry=False))
    orphan = paths.write_job_bounds(env.uid, 999_999, TRIP_BOUNDS)
    pending = _with_bounds(env, env.make_job(status="pending", created_at=now - 23 * 3600))
    running = _with_bounds(env, env.make_job(status="running", started_at=now - 60))
    stale = _with_bounds(env, env.make_job(status="running",
                                           started_at=now - runner.STALE_RUNNING_S - 1))

    result = runner.sweep_video_jobs(now=now)

    assert result["geometry_deleted"] == 2                 # done's and the orphan's bounds
    assert not _bounds_exists(env, done) and not orphan.exists()
    assert not _bounds_exists(env, stale)                  # failed by the sweep's step 1
    assert _bounds_exists(env, pending) and _bounds_exists(env, running)
    assert _geometry_exists(env, pending) and _geometry_exists(env, running)
