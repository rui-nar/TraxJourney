"""The shipped compose file must realise the queue bounds code declares (#188).

An RQ worker takes one job at a time, so a queue's concurrency is the number of
worker processes listening on it — a fact that lives entirely in the deployment
file, while the bounds it has to satisfy are documented in ``src/jobs/queue.py``.
Nothing at runtime spans the two, which is how both workers ended up consuming
``poster`` at ``replicas: 2`` despite the queue being documented as "keep it to
one". These tests are that missing link.

They read ``docker-compose.yml.example`` rather than the real
``docker-compose.yml``, which is gitignored and per-host. The example is the
thing a new deployment is copied from, so it is the one that has to be right.
"""
from __future__ import annotations

import pathlib
import re

import pytest
import yaml

from src.jobs.queue import ALL_QUEUES, QUEUE_MAX_CONCURRENCY, QUEUE_PHOTOS, QUEUE_POSTER

_COMPOSE = pathlib.Path(__file__).resolve().parent.parent / "docker-compose.yml.example"
_API_SERVICE = "traxjourney"

# Volumes the worker must share with the API. The database is a SQLite file, so
# "sharing" it means sharing the mount; a worker with its own ./db writes to a
# different database and its results silently never appear.
_SHARED_MOUNTS = ("/app/db", "/app/config", "/app/data")


@pytest.fixture(scope="module")
def services() -> dict:
    return yaml.safe_load(_COMPOSE.read_text(encoding="utf-8"))["services"]


@pytest.fixture(scope="module")
def workers(services) -> dict:
    """Service name -> the queue list it consumes, in RQ's dequeue order."""
    found = {}
    for name, spec in services.items():
        command = spec.get("command") or []
        if command and str(command[0]).endswith("worker-entrypoint.sh"):
            found[name] = [str(arg) for arg in command[1:]]
    assert found, "no worker services found — did the entrypoint path change?"
    return found


def _instances(spec: dict) -> int:
    """Processes this service starts. Absent `deploy.replicas` means one."""
    return int(spec.get("deploy", {}).get("replicas", 1))


class TestQueueConcurrency:
    def test_every_queue_has_a_consumer(self, workers):
        """A queue nobody listens on accepts jobs that are never run."""
        consumed = {queue for queues in workers.values() for queue in queues}
        assert consumed == set(ALL_QUEUES)

    def test_no_worker_listens_on_an_unknown_queue(self, workers):
        """Guards a typo: RQ happily creates and blocks on a misspelt queue."""
        for name, queues in workers.items():
            unknown = set(queues) - set(ALL_QUEUES)
            assert not unknown, f"{name} consumes unknown queue(s): {sorted(unknown)}"

    def test_listener_counts_match_the_declared_bounds(self, services, workers):
        """The bug in #188: two replicas on every queue, including `poster`."""
        listeners = dict.fromkeys(ALL_QUEUES, 0)
        for name, queues in workers.items():
            for queue in queues:
                listeners[queue] += _instances(services[name])

        assert listeners == QUEUE_MAX_CONCURRENCY

    def test_only_one_process_can_render_a_poster(self, services, workers):
        """Stated separately from the map because the failure is an OOM.

        Two concurrent A0 renders are what takes a small host down, and the
        whole reason workers run outside the API container.
        """
        renderers = [n for n, queues in workers.items() if QUEUE_POSTER in queues]
        assert len(renderers) == 1, f"expected one poster service, got {renderers}"
        assert _instances(services[renderers[0]]) == 1

    def test_dedicated_queues_are_listed_first(self, workers):
        """RQ dequeues in the order given, so a sole consumer must prefer its
        own queues — otherwise a busy shared queue starves them indefinitely.
        worker-poster has two (`poster`, then `photos`): both come before any
        shared queue."""
        for name, queues in workers.items():
            sole = [q for q in queues
                    if sum(q in other for other in workers.values()) == 1]
            assert queues[:len(sole)] == sole, (
                f"{name} is the only consumer of {sole} but lists "
                f"{queues} — a shared queue comes before one of them")

    def test_photos_runs_on_the_poster_worker_after_poster(self, workers):
        """D9 of docs/plans/IMMICH_ALBUM_UPGRADE_PLAN.md: no sixth service;
        a poster is taken before a photo job."""
        consumers = [n for n, queues in workers.items() if QUEUE_PHOTOS in queues]
        assert len(consumers) == 1
        queues = workers[consumers[0]]
        assert QUEUE_POSTER in queues
        assert queues.index(QUEUE_POSTER) < queues.index(QUEUE_PHOTOS)


class TestMemoryLimits:
    """A runaway job must hit a per-container ceiling, not the whole host's
    (issue #209): with no swap on the VPS, an unbounded container was free to
    consume all available RAM, which produced a multi-hour system-wide lockup
    instead of a clean OOM-kill `restart: unless-stopped` could recover from.
    """

    _LIMITED_SERVICES = ("traxjourney", "worker", "worker-poster", "worker-video", "redis")

    # What one full stack's limits may add up to: 4224 MiB, which is already
    # more than the documented 4 GB host has for one stack, before the OS and
    # val's stack. docker-compose.yml.example's sizing note and
    # docs/DEPLOYMENT_VPS.md's "Open items" keep that as an open capacity
    # question whose fix is host RAM, not a guessed cut. Raising it is a
    # deliberate edit, made with those two documents (#642).
    _ONE_STACK_BUDGET_MIB = 768 + 1024 + 1280 + 896 + 256

    # Docker's own size syntax (go-units RAMInBytes): a number, an optional
    # k/m/g/t/p, an optional i, an optional b, every unit binary. "896M" is
    # 896 MiB, never 896 * 10**6 bytes.
    _SIZE = re.compile(r"^(\d+(?:\.\d+)?) ?([kmgtp])?i?b?$", re.IGNORECASE)
    _SHIFT = {None: 0, "k": 10, "m": 20, "g": 30, "t": 40, "p": 50}

    @classmethod
    def _parse_size(cls, raw) -> int:
        found = cls._SIZE.match(str(raw).strip())
        assert found, f"{raw!r} is not a Docker memory size"
        number, unit = found.groups()
        return int(float(number) * (1 << cls._SHIFT[unit and unit.lower()]))

    @classmethod
    def _memory_limit_bytes(cls, spec: dict) -> int:
        return cls._parse_size(spec["deploy"]["resources"]["limits"]["memory"])

    @pytest.mark.parametrize("raw, expected", [
        ("896M", 896 * 1024 ** 2),
        ("896m", 896 * 1024 ** 2),
        ("896MiB", 896 * 1024 ** 2),
        ("1g", 1024 ** 3),
        ("1GB", 1024 ** 3),
        ("512k", 512 * 1024),
        ("1024", 1024),
        ("1.5g", 3 * 1024 ** 3 // 2),
    ])
    def test_sizes_are_read_as_docker_reads_them(self, raw, expected):
        """Binary, as Docker reads compose sizes: the decimal reading made the
        4224 MiB of limits look like 3.93 GiB (#642)."""
        assert self._parse_size(raw) == expected

    def test_every_worker_and_the_api_declare_a_memory_limit(self, services):
        for name in self._LIMITED_SERVICES:
            assert "deploy" in services[name], f"{name} has no memory limit set"
            limit = self._memory_limit_bytes(services[name])
            assert limit > 0, f"{name} has a non-positive memory limit"

    def test_every_memory_limited_service_is_in_the_budget(self, services):
        """The budget sums _LIMITED_SERVICES, so a new service with its own
        limit has to be added there, or the one-stack total silently leaves it
        out (#642, R1-2)."""
        limited = {
            name for name, spec in services.items()
            if (spec.get("deploy") or {}).get("resources", {})
            .get("limits", {}).get("memory") is not None}
        assert limited == set(self._LIMITED_SERVICES)

    def test_limits_stay_within_the_documented_one_stack_budget(self, services):
        """Guards against the total creeping past the documented one-stack
        budget. That budget already exceeds the whole 4 GB host, for one
        stack; docs/DEPLOYMENT_VPS.md keeps that as an open capacity
        question. An earlier version of this test
        claimed the limits fit under 4 GiB, which held only because it read
        "896M" as decimal megabytes (#642)."""
        total = sum(
            self._memory_limit_bytes(services[name])
            for name in self._LIMITED_SERVICES)
        budget = self._ONE_STACK_BUDGET_MIB * 1024 ** 2
        assert total <= budget, (
            f"declared memory limits sum to {total // 1024 ** 2} MiB, above the "
            f"documented one-stack budget of {self._ONE_STACK_BUDGET_MIB} MiB; "
            f"raise it only together with docker-compose.yml.example's sizing "
            f"notes and docs/DEPLOYMENT_VPS.md's capacity item")


class TestHeifDecodeMemory:
    """The photos consumer decodes HEIC originals under its own, larger limit
    (U4, U9 of docs/plans/IMMICH_ALBUM_UPGRADE_PLAN.md). It is set in that
    service's `environment:`, not in .env, which the API shares."""

    def test_the_photos_worker_sets_its_own_limit(self, services, workers):
        name = next(n for n, queues in workers.items() if QUEUE_PHOTOS in queues)
        assert str(services[name]["environment"]["HEIF_DECODE_MEMORY_MIB"]) == "896"

    def test_the_api_keeps_the_default(self, services):
        assert "HEIF_DECODE_MEMORY_MIB" not in (services[_API_SERVICE].get("environment") or {})


class TestWorkersTrackTheApi:
    def test_workers_run_the_same_image_tag_as_the_api(self, services, workers):
        """They share one image and only the API migrates. A worker on an older
        tag runs stale job code against a schema it does not know about."""
        api_image = services[_API_SERVICE]["image"]
        for name in workers:
            assert services[name]["image"] == api_image

    def test_workers_mount_the_same_host_paths_as_the_api(self, services, workers):
        def mounts(spec):
            return {v.split(":")[1] for v in spec["volumes"] if ":" in v}

        api_mounts = mounts(services[_API_SERVICE])
        for name in workers:
            for target in _SHARED_MOUNTS:
                if target in api_mounts:
                    assert target in mounts(services[name]), (
                        f"{name} does not share {target} with the API")

    def test_workers_declare_the_worker_role(self, services, workers):
        """TRAXJOURNEY_ROLE=worker is what stops a worker running migrations, the
        admin seed and the scheduler (api/router.py). The entrypoint exports it
        too; this keeps the compose file honest about what the service is."""
        for name in workers:
            assert services[name].get("environment", {}).get("TRAXJOURNEY_ROLE") == "worker"
