"""RQ worker entry point — ``python -m src.jobs.worker`` (issue #173).

Run one process per unit of concurrency you want. For the ``resolve`` queue that
count *is* the Overpass politeness bound, so raising it is a deliberate decision
about load on a free public API, not a throughput knob.

The worker deliberately does not run migrations, the APScheduler jobs, or the
admin seed — see ``TRAXJOURNEY_ROLE`` in ``api/router.py`` for why.
"""
from __future__ import annotations

import importlib
import os
import sys
import time

from src.jobs.queue import ALL_QUEUES, QUEUE_PHOTOS, QUEUE_VIDEO
from src.jobs.redis_client import get_redis, redis_url, reset_redis
from src.utils.logging import configure_logging, env_level, get_logger
from src.utils.metrics_multiproc import forget_process

_log = get_logger(__name__)

# Backoff between reconnect attempts once REDIS_URL is set but the broker isn't
# answering. Capped, not unbounded — a worker idling at a 60s ping is cheap to
# leave running.
#
# Previously a single failed probe made the worker exit(1) immediately, and
# `restart: unless-stopped` relaunched it a few seconds later. That is fine for
# a broker that is actually down, but when Redis is merely *slow* — starved by
# whatever else is loading the host — every relaunch itself burns CPU/memory,
# deepening the exact contention that made Redis slow in the first place. Two
# workers doing that in lockstep turned one overloaded host into a ~15s crash
# loop that outlasted the job that triggered it (issue #209). Retrying in place
# costs nothing extra and gives the underlying pressure a chance to clear.
_RECONNECT_INTERVALS_S = [2, 5, 10, 30, 60]


# Jobs whose killed work-horse must fail their durable job row, keyed by the
# dotted path of the function the job ran. Each value is the dotted path of that
# job type's ``mark_job_interrupted(job_id, reason)`` and the reason shown to the
# user. Paths rather than objects, so the worker imports a job module only when
# one of its jobs dies. A new job type adds one line here.
_INTERRUPT_HANDLERS: dict[str, tuple[str, str]] = {
    "src.poster.poster_job_runner.run_poster_job": (
        "src.poster.poster_job_runner.mark_job_interrupted",
        "The poster generation process was terminated unexpectedly "
        "(likely out of memory) — try a smaller region or fewer "
        "photos, or try again."),
    "src.video.job_runner.run_video_job": (
        "src.video.job_runner.mark_video_job_interrupted",
        "The render was stopped unexpectedly (likely out of memory) — try a "
        "shorter video or a lower resolution."),
    # A preview runs on ``default`` (docs/plans/VIDEO_PREVIEW_PLAN.md D5); the same
    # handler fails it, and sends no email for it (D7).
    "src.video.job_runner.run_video_preview_job": (
        "src.video.job_runner.mark_video_job_interrupted",
        "The preview was stopped unexpectedly (likely out of memory) — "
        "try again."),
    # The scan chain of the Immich photo upgrade, on ``photos``
    # (docs/plans/IMMICH_ALBUM_UPGRADE_PLAN.md D9): any of its jobs fails the scan.
    "src.photo_upgrade.scan_job.run_scan_prepare": (
        "src.photo_upgrade.scan_job.mark_scan_interrupted",
        "The check of your album was interrupted. Please start it again."),
    "src.photo_upgrade.scan_job.run_scan_fingerprint": (
        "src.photo_upgrade.scan_job.mark_scan_interrupted",
        "The check of your album was interrupted. Please start it again."),
    "src.photo_upgrade.scan_job.run_scan_match": (
        "src.photo_upgrade.scan_job.mark_scan_interrupted",
        "The check of your album was interrupted. Please start it again."),
    # Its apply chain: the batch's rows left applying are recovered and the
    # apply stops as "interrupted", a code the app words itself.
    "src.photo_upgrade.apply_job.run_apply_batch": (
        "src.photo_upgrade.apply_job.mark_apply_interrupted",
        "interrupted"),
}


def _import_dotted(path: str):
    module_name, _, attr = path.rpartition(".")
    return getattr(importlib.import_module(module_name), attr)


def _work_horse_killed_handler(job, retpid, ret_val, rusage) -> None:
    """RQ callback for a work-horse that died without raising a catchable
    exception — a SIGKILL (almost always the OOM killer) is the common case
    for the memory-heavy ``poster`` queue. Called synchronously by the still-
    alive parent worker process the moment the death is detected, which is
    what makes this the fast path: a poster render is otherwise left
    "running" forever until the next API restart's orphan sweep (see
    ``src.poster.poster_job_runner.sweep_orphaned_poster_jobs``), and the
    user who was promised an email hears nothing in the meantime.

    ``job.args`` is ``(func, *args)`` — every queued job goes through
    ``src.jobs.queue._run_with_level_refresh(func, *args)``, so *func* is the
    real callable regardless of which queue it came from, and ``job.args[1]``
    is its job id. Only functions in ``_INTERRUPT_HANDLERS`` are handled: a
    route job's own resolve failure is already recoverable losslessly by the
    next resolve trigger, and the default queue's jobs (share tiles, stats)
    aren't user-facing durable work.
    Never raises — a broken handler must not take the worker process down.
    """
    try:
        func = job.args[0] if job.args else None
        path = f"{getattr(func, '__module__', '')}.{getattr(func, '__qualname__', '')}"
        handler = _INTERRUPT_HANDLERS.get(path)
        if handler is None:
            return
        mark_path, reason = handler
        _import_dotted(mark_path)(job.args[1], reason)
    except Exception:
        _log.exception("work_horse_killed_handler failed for job %s", getattr(job, "id", "?"))


class _ForgetsWorkHorses:
    """Mixin for ``rq.Worker``: forget each work-horse's metrics once it exits.

    RQ forks a work-horse per job, and each one writes its own files to
    ``PROMETHEUS_MULTIPROC_DIR`` (issue #437). ``horse_pid`` is read before
    monitoring because RQ resets it to 0 once the horse has exited.

    The arguments are passed through untouched: RQ 3 added ``execution`` to
    this hook, and an override with RQ 2's ``(job, queue)`` made the worker
    raise TypeError on its first job.
    """

    def monitor_work_horse(self, *args, **kwargs):
        horse = self.horse_pid
        try:
            super().monitor_work_horse(*args, **kwargs)
        finally:
            forget_process(horse)


def _connect_with_retry(sleep=time.sleep):
    """Block until Redis answers, retrying with backoff instead of giving up."""
    attempt = 0
    while True:
        client = get_redis()
        if client is not None:
            return client
        delay = _RECONNECT_INTERVALS_S[min(attempt, len(_RECONNECT_INTERVALS_S) - 1)]
        _log.warning("Redis unreachable (%s) — retrying in %ss", redis_url(), delay)
        sleep(delay)
        reset_redis()
        attempt += 1


def main(argv: list[str] | None = None) -> int:
    """Consume the named queues (default: all) until killed."""
    # LOG_LEVEL (issue #208) is the restart-persistent baseline. A live admin
    # override applies on top of it per-job (see src.jobs.queue.enqueue).
    configure_logging(level=env_level())
    os.environ.setdefault("TRAXJOURNEY_ROLE", "worker")

    queues = argv if argv else list(ALL_QUEUES)

    # A HEIC decode limit nobody chose must stop the worker now, not fail every
    # HEIC photo later (docs/plans/IMMICH_ALBUM_UPGRADE_PLAN.md, U9 step 1a).
    # Imported here, like the sweeps below: it pulls in Pillow and pillow-heif.
    from src.utils.photo_store import (
        HEIF_DECODE_MEMORY_ENV, HEIF_DECODE_MEMORY_MIB_DEFAULT, HeifDecodeConfigError,
        heif_decode_memory_mib)

    try:
        heif_decode_memory_mib()
    except HeifDecodeConfigError as exc:
        _log.error("cannot start a worker: %s: set %s=%d (worker-poster uses 896), "
                   "or unset it for that default", exc, HEIF_DECODE_MEMORY_ENV,
                   HEIF_DECODE_MEMORY_MIB_DEFAULT)
        return 1

    if not redis_url():
        _log.error(
            "cannot start a worker: REDIS_URL is not set. Without a broker "
            "there is no queue to consume — the API process runs background "
            "work itself.")
        return 1

    client = _connect_with_retry()

    if QUEUE_VIDEO in queues:
        # This worker is the video queue's only consumer, so nothing is
        # rendering right now: a "running" video row belongs to a work-horse
        # that died with the previous worker (docs/plans/TRIP_VIDEO_PLAN.md,
        # Convention 6). The sweep acts on full videos only: previews run on
        # ``default``, whose other consumer may be rendering one
        # (docs/plans/VIDEO_PREVIEW_PLAN.md D5). Imported here so other workers
        # never load it.
        from src.video.job_runner import sweep_stale_running_video_jobs

        sweep_stale_running_video_jobs()

    if QUEUE_PHOTOS in queues:
        # Likewise the photos queue's only consumer: a "scanning" scan, or a
        # "running" apply, belongs to a job that died with the previous worker.
        from src.photo_upgrade.apply_job import sweep_running_applies
        from src.photo_upgrade.scan_job import sweep_scanning_scans

        sweep_scanning_scans()
        sweep_running_applies()

    from rq import Worker

    _log.info("worker starting on queues: %s", ", ".join(queues))
    worker_class = type("Worker", (_ForgetsWorkHorses, Worker), {})
    worker_class(
        queues, connection=client,
        work_horse_killed_handler=_work_horse_killed_handler,
    ).work(with_scheduler=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
