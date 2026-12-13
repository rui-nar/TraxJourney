"""Combines all REST API sub-routers into a single FastAPI app."""
import os
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from scalar_fastapi import get_scalar_api_reference
from starlette.convertors import PathConvertor, register_url_convertor
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.brand import APP_NAME
from src.exceptions.errors import (
    AccountDeletionRefused,
    APIError,
    AuthenticationError,
    QuotaExceeded,
)
from src.jobs.prepared_geo_jobs import sweep_unprepared_geometry
from src.jobs.rail_data_jobs import (
    check_rail_data_age,
    enqueue_rail_data_refresh,
    rail_refresh_day,
)
from src.jobs.route_jobs import (
    sweep_degraded_segments,
    sweep_orphaned_jobs,
    sweep_stale_resolver_segments,
    warn_stuck_route_jobs,
    sweep_stuck_pending_segments,
)
from src.poster.poster_job_runner import sweep_orphaned_poster_jobs, sweep_poster_jobs
from src.people.avatar_move import move_companion_avatars
from src.project.project_repo import StaleWriteError
from src.video.job_runner import sweep_video_jobs

from api.activities import router as activities_router, activity_fields_router
from api.json_guard import RefuseUnstorableJson
from api.admin import router as admin_router
from api.auth import router as auth_router
from api.backup import router as backup_router
from api.billing import router as billing_router
from api.billing_app_store import router as billing_app_store_router
from api.billing_play import router as billing_play_router
from api.deps import jwt_secret
from api.encounters import router as encounters_router
from api.encryption import router as encryption_router
from api.geo import router as geo_router
from api.groups import router as groups_router
from api.immich import router as immich_router
from api.journal import router as journal_router
from api.members import router as members_router, invites_router
from api.memories import router as memories_router
from api.metrics import router as metrics_router
from api.middleware import install_middleware, route_template
from api.people import router as people_router
from api.photo_upgrade import (
    router as photo_upgrade_router,
    scans_router as photo_upgrade_scans_router,
    sweep_photo_upgrade_scans,
)
from api.polarsteps import router as polarsteps_router
from api.poster import poster_public_router, router as poster_router
from api.project_items import router as project_items_router
from api.project_shares import router as project_shares_router
from api.project_transfer import router as project_transfer_router
from api.projects import router as projects_router
from api.segments import router as segments_router
from api.share import router as share_router
from api.strava import router as strava_router
from api.video import router as video_router, video_public_router
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from models.db import checkpoint_wal, engine
from models.project_db import _check_schema_contract
from src.admin.bootstrap import seed_admin
from src.admin.funnel import freeze_job as freeze_funnel_weeks
from src.auth.credentials_crypto import credentials_keyring
from src.backup.backup_service import backup_db
from src.billing.entitlements import quota_body
from src.billing.trial_notices import sweep_trial_notices
from src.billing.usage import reconcile_all_usage
from src.utils.photo_fetches import sweep as sweep_photo_fetches
from src.utils.logging import configure_logging, env_level, get_logger, request_id_var
from src.web_pages import share_head, site
from src.web_pages.render import (
    render_home,
    render_polarsteps_alternative,
    render_polarsteps_import_guide,
)
from src.utils.metrics import (
    JOB_EVENT_MASK,
    STALE_WRITES,
    install_db_metrics,
    instrument_http,
    record_job_event,
)

# Wire app loggers (api.*, src.*) to a console handler as early as possible —
# this is the process entry point (uvicorn api.router:app), so configuring here
# means INFO+ logs surface from import time onward, not just inside the lifespan.
# LOG_LEVEL (issue #208) is the restart-persistent baseline; the admin dashboard
# can additionally apply a live, process-memory-only override on top of it.
configure_logging(level=env_level())

_log = get_logger(__name__)
_scheduler = AsyncIOScheduler()

# Which role this process plays (issue #173). Only the API process may run
# migrations and the scheduler: a worker container that also ran them would
# checkpoint the WAL twice a minute, take two daily backups, and race
# `alembic upgrade head` against the API container at boot.
#
# Today a worker never imports this module, so the guard is belt-and-braces —
# but the failure it prevents is silent and periodic, which is exactly the kind
# that survives a code review. Set TRAXJOURNEY_ROLE=worker in the worker image.
_ROLE = os.environ.get("TRAXJOURNEY_ROLE", "api").strip().lower()
_IS_API_PROCESS = _ROLE != "worker"

# Where the share links' raster tiles were cached until they were retired
# (#768). Nothing writes there any more; the API removes the folder at start.
_RETIRED_TILES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "tiles")


def _remove_retired_tile_cache() -> None:
    """Delete the retired share tile cache, best-effort (#768, Decision 6).

    One ``isdir`` once it is gone; kept for a server restored from an older
    backup. A failure is logged by exception type only, since an OSError's
    text carries a tile path, share token and all, and never stops the start.
    """
    try:
        if os.path.isdir(_RETIRED_TILES_DIR):
            shutil.rmtree(_RETIRED_TILES_DIR)
    except Exception as exc:  # noqa: BLE001 — a dead cache; the start goes on
        _log.warning("could not remove the retired tile cache: %s", type(exc).__name__)

# Single source of truth for the running version: the git tag baked in at build
# time (Dockerfile ARG/ENV APP_VERSION, set from the tag by CI). Defaults to
# "dev" locally. Used for both the OpenAPI `version` and the /api/version probe.
_APP_VERSION = os.environ.get("APP_VERSION", "dev")

# The oldest client build the server still talks to, served on /api/version.
# A client below it stops (Android: "Update required" screen; web: a reload bar
# it cannot dismiss). "0.0.0" is off. Raise it only for a contract change that
# older builds would break on — see docs/RELEASING.md.
_MIN_CLIENT_VERSION = os.environ.get("MIN_CLIENT_VERSION", "0.0.0")

# Logged at import — this module IS the process entry point, so the line lands at
# the top of every log, before migrations or any request. Without it there is no
# way to tell from a log file which build produced it (issue #179).
_log.info("%s API starting — version %s", APP_NAME, _APP_VERSION)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Before anything else, and before the database is touched: an instance with
    # no JWT_SECRET signs sessions with a key anyone can read, and the old
    # failure mode was silence (issue #156). Fail at boot rather than on the
    # first login, so a bad deploy is obvious immediately.
    jwt_secret()
    if site.indexable() and not site.marketing_enabled():
        _log.warning(
            "SITE_INDEXABLE is set without MARKETING_SITE: only the legal pages "
            "are indexable and no sitemap is served")
    # Same for the key the connected-service credentials are stored under:
    # without it no Strava, Polarsteps or Immich connection can be read or saved.
    credentials_keyring()
    # And for the HEIC decode limit: a value nobody chose would otherwise fail
    # every HEIC upload, each as the user's fault (U9 step 1a of
    # docs/plans/IMMICH_ALBUM_UPGRADE_PLAN.md).
    from src.utils.photo_store import (
        HEIF_DECODE_MEMORY_ENV, HEIF_DECODE_MEMORY_MIB_DEFAULT, HeifDecodeConfigError,
        heif_decode_memory_mib)

    try:
        heif_decode_memory_mib()
    except HeifDecodeConfigError as exc:
        raise HeifDecodeConfigError(
            f"{exc}: set {HEIF_DECODE_MEMORY_ENV}={HEIF_DECODE_MEMORY_MIB_DEFAULT}, "
            "or unset it for that default") from None
    if not _IS_API_PROCESS:
        # A worker shares this codebase but must not own schema or schedules.
        _log.info("TRAXJOURNEY_ROLE=%s — skipping migrations, admin seed and scheduler", _ROLE)
        yield
        return
    cfg = AlembicConfig(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    alembic_command.upgrade(cfg, "head")
    _check_schema_contract()
    seed_admin()
    # Anything left non-terminal is orphaned by definition: nothing was
    # executing it a moment ago, because nothing was running at all (issue
    # #173). This is what replaces the Flutter client's stale-pending recovery —
    # a server-side crash is now recovered by the server, whether or not anyone
    # reopens the project.
    sweep_orphaned_jobs()
    # A poster work-horse OOM-kill is normally caught the instant it happens
    # (src.jobs.worker's work_horse_killed_handler) — this is the backstop for
    # the rarer case where the whole worker container went down with it, so
    # nothing was left alive to run that handler (issue #14 follow-up).
    sweep_orphaned_poster_jobs()
    # Avatars a companion uploaded before issue #470 sit in that companion's
    # folder; move them once into the trip owner's, with their storage usage.
    # Idempotent, so it simply runs at every start.
    move_companion_avatars()
    # The share links' raster tiles are retired (#768): remove what an older
    # version left on disk. The API only. Logs and carries on on failure.
    _remove_retired_tile_cache()
    _scheduler.add_job(backup_db, "cron", hour=2, minute=0, id="daily_backup", replace_existing=True)
    _scheduler.add_job(checkpoint_wal, "interval", seconds=60, id="wal_checkpoint", replace_existing=True)
    # Correct any drift between the per-user storage counters used for quota
    # checks and what is actually on disk (issue #121). No-op unless billing is
    # enabled, so a self-hosted instance never pays for the walk.
    _scheduler.add_job(reconcile_all_usage, "cron", hour=3, minute=30,
                       id="usage_reconcile", replace_existing=True)
    # The two e-mails about a trial, three days before it ends and when it has
    # ended (#718). No-op unless billing and trials are on. Hourly, on a minute
    # no other job uses.
    _scheduler.add_job(sweep_trial_notices, "cron", minute=5,
                       id="trial_notices", replace_existing=True)
    # A degraded (straight-line) resolve is often transient Overpass mirror
    # flakiness, not permanent — retry it on a schedule instead of leaving it
    # stuck until the user notices and taps to retry manually (issue #207).
    # Hourly, not more often: resolve is concurrency-bounded to be polite to a
    # free public API, and this competes with real user-triggered resolves for
    # that same budget.
    _scheduler.add_job(sweep_degraded_segments, "interval", hours=1,
                       id="degraded_segment_retry", replace_existing=True)
    # The other half of the same problem: a resolve that *succeeded* and was
    # wrong is invisible to the sweep above, so a resolver fix never reaches the
    # geometry it already drew (issue #364). Segments stamped by an older
    # resolver generation are re-resolved here, hard-capped per run because a
    # RESOLVER_VERSION bump makes every rail segment a candidate at once.
    #
    # Cron on a fixed minute rather than "interval", so it does not sit
    # permanently in step with the degraded sweep: an interval trigger counts
    # from when it was added, and these two are added microseconds apart, so
    # both would fire together every hour and compete for the single Overpass
    # slot (src.jobs.upstream_slots) on every single run rather than by chance.
    _scheduler.add_job(sweep_stale_resolver_segments, "cron", minute=20,
                       id="stale_resolver_retry", replace_existing=True)
    # sweep_orphaned_jobs only runs at startup: a worker killed mid-resolve
    # while the API stays up leaves its segment "pending", polled by every open
    # session, until the next restart. Read-only — this only logs the stall.
    _scheduler.add_job(warn_stuck_route_jobs, "interval", hours=1,
                       id="stuck_route_job_warning", replace_existing=True)
    # Prepared geometry for activities that predate issue #369: everything
    # written since derives its blob beside the polyline, so this only ever
    # drains a backlog and then no-ops. Five minutes rather than hourly because
    # it is purely local CPU in bounded slices with nothing upstream to
    # compete for, and the sooner it drains the sooner legacy trips stop paying
    # the cost on their first open.
    _scheduler.add_job(sweep_unprepared_geometry, "interval", minutes=5,
                       id="prepared_geometry_backfill", replace_existing=True)
    # Video jobs are failed by age, never at API startup: the video worker may
    # still be rendering or about to run what a restart would call orphaned
    # (docs/plans/TRIP_VIDEO_PLAN.md, Convention 6). Hourly: fail jobs past their
    # time limit, expire 30-day-old MP4s, delete consent geometry left behind
    # by a terminal job. On its own minute, away from the other hourly jobs.
    _scheduler.add_job(sweep_video_jobs, "cron", minute=40,
                       id="video_sweep", replace_existing=True)
    # Finished poster jobs (row and files) are deleted 30 days after they
    # complete. Hourly, on a minute no other job uses.
    _scheduler.add_job(sweep_poster_jobs, "cron", minute=50,
                       id="poster_sweep", replace_existing=True)
    # The admin funnel (#715): freeze every closed sign-up week into
    # funnel_cohort, so its numbers stop moving. Hourly, on a minute no other
    # job uses.
    _scheduler.add_job(freeze_funnel_weeks, "cron", minute=45,
                       id="funnel_freeze", replace_existing=True)
    # Immich photo-upgrade scans (issue #33, D8/D9): fail scans and stop
    # applies whose job died unseen or never started, and delete scans after
    # 30 days. Hourly, on a minute no other job uses.
    _scheduler.add_job(sweep_photo_upgrade_scans, "cron", minute=25,
                       id="photo_upgrade_sweep", replace_existing=True)
    # Background photo fetch records (#716): queued ones a dead process left
    # behind, and left-out ones past their thirty days. Daily, at a time no
    # other job uses.
    _scheduler.add_job(sweep_photo_fetches, "cron", hour=3, minute=45,
                       id="photo_fetch_sweep", replace_existing=True)
    # How old the installed local rail data is (issue #345): a gauge and a daily
    # WARNING while it is over 40 days or unreadable. Daily, an hour after the
    # monthly refresh (04:10), and once at start-up too, so the gauge exists
    # from the first scrape after a deploy rather than up to a day later.
    _scheduler.add_job(check_rail_data_age, "cron", hour=5, minute=15,
                       next_run_time=datetime.now(timezone.utc),
                       id="rail_data_age", replace_existing=True)
    # The monthly rail data refresh (issue #345): queues the install of the
    # newest published release for a worker, a few days after CI builds it on
    # the 2nd. Off unless RAIL_SOURCE=local; never runs in this process.
    _scheduler.add_job(enqueue_rail_data_refresh, "cron", day=rail_refresh_day(),
                       hour=4, minute=10, id="rail_data_refresh",
                       replace_existing=True)
    # And the segments no job owes at all: a resolve that marked its job done
    # without writing a verdict (a project renamed mid-resolve, before #681), or a job row
    # that was never created after the segment was flipped to pending. Neither
    # is reachable by sweep_orphaned_jobs, which asks whether a *job* is owed
    # and only at startup; this asks whether a *segment* is waiting for
    # something that is never coming. Safe against a live API because it skips
    # anything holding a non-terminal job row — which also means a job lost
    # with its row still pending or running waits for the startup sweep, not
    # this one (see STUCK_PENDING_AFTER_S). On its own minute for the same
    # reason as above.
    _scheduler.add_job(sweep_stuck_pending_segments, "cron", minute=30,
                       id="stuck_pending_retry", replace_existing=True)
    # One listener covers every job — current and future — with run counts,
    # duration and a last-success timestamp (issue #125).
    _scheduler.add_listener(record_job_event, JOB_EVENT_MASK)
    _scheduler.start()
    _log.info("Backup scheduler started — daily at 02:00 UTC")
    yield
    _scheduler.shutdown(wait=False)


app = FastAPI(
    title=f"{APP_NAME} API",
    description=(
        f"REST API consumed by the {APP_NAME} Flutter client (web, Android, iOS).\n\n"
        "Authentication uses JWT bearer tokens obtained via `/api/auth/token` "
        "(email + password), `/api/auth/register`, or `/api/auth/google`.\n\n"
        "Interactive docs: [`/docs`](/docs) (Swagger) · [`/scalar`](/scalar) (Scalar)"
    ),
    version=_APP_VERSION,
    lifespan=lifespan,
)

app.add_middleware(GZipMiddleware, minimum_size=1000)

# No JSON body may hold a value no trip may hold (issue #462): see api/json_guard.py.
app.add_middleware(RefuseUnstorableJson)

# Request rate / latency / error rate (issue #125). The scrape endpoint itself
# is ours (api/metrics.py) so it can require a token.
instrument_http(app)

# Query volume/latency, pool saturation (issue #35's early warning) and SQLite
# file + WAL growth (silent failure mode of wal_autocheckpoint=0).
install_db_metrics(engine)

# Allow Flutter dev clients (and web) to call the API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # tighten in production
    allow_methods=["*"],
    allow_headers=["*"],
)

# request_id/user_id correlation + one access-log line per request (issue #205).
install_middleware(app)


# Decision 6 of docs/plans/CRAWLABLE_HOME_PLAN.md (issue #710): every response
# says noindex, except the marketing and legal pages of a server that opted in.
# The only place the header is set. robots.txt forbids nothing: a crawler kept
# from fetching a URL never reads its noindex.
#
# A plain ASGI middleware, not ``@app.middleware("http")``: that wraps the rest
# of the stack in call_next's child task, and registered after
# install_middleware it would sit outside the access-log middleware, whose
# request_id/user_id contextvars would then never reach the catch-all 500
# handler (I1-1). It has no call_next, so its position cannot matter.
class RobotsHeaderMiddleware:
    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]

        async def send_with_header(message):
            if message["type"] == "http.response.start" and not (
                site.indexable() and path in site.indexable_paths()
            ):
                headers = MutableHeaders(scope=message)
                headers["X-Robots-Tag"] = "noindex, nofollow"
            await send(message)

        await self.app(scope, receive, send_with_header)


app.add_middleware(RobotsHeaderMiddleware)

app.include_router(activities_router)
app.include_router(activity_fields_router)
app.include_router(admin_router)
app.include_router(auth_router)
app.include_router(backup_router)
app.include_router(billing_router)
app.include_router(billing_app_store_router)
app.include_router(billing_play_router)
app.include_router(encounters_router)
app.include_router(encryption_router)
app.include_router(geo_router)
app.include_router(groups_router)
app.include_router(immich_router)
app.include_router(journal_router)
app.include_router(members_router)
app.include_router(invites_router)
app.include_router(memories_router)
app.include_router(metrics_router)
app.include_router(people_router)
app.include_router(photo_upgrade_router)
app.include_router(photo_upgrade_scans_router)
app.include_router(polarsteps_router)
app.include_router(poster_router)
app.include_router(poster_public_router)
app.include_router(project_items_router)
app.include_router(project_shares_router)
app.include_router(project_transfer_router)
app.include_router(projects_router)
app.include_router(segments_router)
app.include_router(share_router)
app.include_router(strava_router)
app.include_router(video_router)
app.include_router(video_public_router)


@app.exception_handler(StaleWriteError)
async def _stale_write_handler(_request, exc: StaleWriteError):
    """Map an optimistic-lock conflict to 409 so clients can refetch and retry."""
    STALE_WRITES.inc()  # write contention signal — spikes when writers collide
    return JSONResponse(
        status_code=409,
        content={"detail": str(exc), "request_id": request_id_var.get()},
    )


@app.exception_handler(QuotaExceeded)
async def _quota_handler(_request, exc: QuotaExceeded):
    """Map a plan limit to 402 Payment Required, with the numbers to render it.

    402 rather than 403: the request is well-formed and the caller is allowed to
    do this in principle — they need a bigger plan, and the client turns this
    into an upgrade prompt rather than an error toast.
    """
    content = {**quota_body(exc), "request_id": request_id_var.get()}
    return JSONResponse(status_code=402, content=content)


@app.exception_handler(AccountDeletionRefused)
async def _deletion_refused_handler(_request, exc: AccountDeletionRefused):
    """An account deletion stopped before removing anything (issue #429).

    One handler for both deletion routes (self-service and admin), so they
    cannot disagree on the status or the wording the app shows.
    """
    _log.warning("Account deletion refused (%s): %s", exc.code, exc)
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": str(exc),
            "code": exc.code,
            "request_id": request_id_var.get(),
        },
    )


@app.exception_handler(AuthenticationError)
async def _auth_error_handler(_request, exc: AuthenticationError):
    """Map an upstream (Strava) auth failure to 401 so the client can re-authenticate.

    The messages carried by AuthenticationError are already user-facing and
    actionable (e.g. "re-authenticate via Add track → From Strava…").
    """
    return JSONResponse(
        status_code=401,
        content={"detail": str(exc), "request_id": request_id_var.get()},
    )


@app.exception_handler(APIError)
async def _upstream_api_error_handler(_request, exc: APIError):
    """Map an upstream third-party API failure (e.g. Strava) to 502, not a bare 500.

    The raw upstream response is logged for diagnostics but not leaked to the
    client; the client sees a stable, actionable message instead.
    """
    _log.warning("Upstream API error: %s", exc)
    return JSONResponse(
        status_code=502,
        content={
            "detail": "The Strava integration is currently unavailable. Please try again later.",
            "request_id": request_id_var.get(),
        },
    )


@app.exception_handler(StarletteHTTPException)
async def _http_exception_handler(_request, exc: StarletteHTTPException):
    """Replace FastAPI's default HTTPException handler with one that logs and
    stamps request_id — the ~200 call sites across the app that raise
    HTTPException directly (auth failures, 404s, validation-style 4xx, ...)
    get correlation and a log line for free instead of each needing its own.

    Logged at WARNING, not ``.exception()``: this is expected control flow (a
    route deliberately raising 401/403/404/...), not a bug — the catch-all
    below is for the unexpected kind.
    """
    _log.warning(
        "%s %s -> %d: %s", _request.method, route_template(_request), exc.status_code, exc.detail
    )
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "request_id": request_id_var.get()},
        headers=exc.headers,
    )


@app.exception_handler(Exception)
async def _unhandled_exception_handler(_request, exc: Exception):
    """Last-resort handler for anything no typed handler above claims.

    Without this, an uncaught exception fell through to FastAPI's own bare
    500 with no server-side record beyond whatever uvicorn's crash log
    happened to catch (issue #205). Registering a handler for the bare
    ``Exception`` type is safe alongside the typed handlers above — FastAPI
    dispatches by the most specific exception class, so StaleWriteError,
    QuotaExceeded, AuthenticationError, APIError and HTTPException still hit
    their own handlers first.

    Starlette special-cases a bare-``Exception``/500 handler onto
    ``ServerErrorMiddleware``, which sits *outside* our own access-log
    middleware (api/middleware.py) — that middleware's own
    ``response.headers["X-Request-Id"] = ...`` line never runs for this path,
    so the header is set here directly instead.
    """
    _log.exception("Unhandled exception on %s %s", _request.method, route_template(_request))
    request_id = request_id_var.get()
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error", "request_id": request_id},
        headers={"X-Request-Id": request_id},
    )


@app.get("/scalar", include_in_schema=False)
async def scalar_docs() -> HTMLResponse:
    """Scalar API reference UI."""
    return get_scalar_api_reference(
        openapi_url="/openapi.json",
        title=f"{APP_NAME} API",
    )


@app.get("/api/version", include_in_schema=False)
async def app_version():
    """Version this image was built from (the git tag baked in at build time).

    The web client compares its own baked APP_VERSION against this and prompts a
    reload when they differ, so a returning user never stays stuck on a stale
    cached bundle. Defaults to "dev" locally (matching the client default) so the
    check never fires outside a real deployment.

    ``min_client_version`` is the oldest client build still supported; a client
    below it blocks itself until updated.
    """
    return {"version": _APP_VERSION, "min_client_version": _MIN_CLIENT_VERSION}


# ── Android App Links ─────────────────────────────────────────────────────────
# Must be registered before the SPA fallback below, which would otherwise answer
# it with index.html and quietly fail link verification.
ANDROID_PACKAGE_NAME = "com.traxjourney.app"


def _android_cert_fingerprints() -> list[str]:
    """SHA-256 fingerprints of the release signing certificate, from the env.

    Comma-separated so a key rotation can list old and new at once. Set from the
    keystore that CI signs with — `scripts/new-android-keystore.ps1` prints it.
    """
    raw = os.getenv("ANDROID_CERT_FINGERPRINTS", "")
    return [fp.strip().upper() for fp in raw.split(",") if fp.strip()]


@app.get("/.well-known/assetlinks.json", include_in_schema=False)
async def android_assetlinks():
    """Digital Asset Links statement that lets the Android app claim our URLs.

    Android fetches this over https when the app is installed and, if it lists
    the app's package and signing fingerprint, stops offering a browser chooser
    for traxjourney.com/share|join|verify-email links — they open in the app.

    404s when no fingerprint is configured: publishing an empty statement is
    worse than publishing none, since Android caches the failed verification.
    """
    fingerprints = _android_cert_fingerprints()
    if not fingerprints:
        return JSONResponse(status_code=404, content={"detail": "Not configured"})
    return JSONResponse(
        content=[
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": ANDROID_PACKAGE_NAME,
                    "sha256_cert_fingerprints": fingerprints,
                },
            }
        ],
        media_type="application/json",
    )


IOS_BUNDLE_ID = "com.traxjourney.app"


@app.get("/.well-known/apple-app-site-association", include_in_schema=False)
async def apple_app_site_association():
    """Universal Links file that lets the iOS app claim our URLs.

    Same four path prefixes as the Android intent filters. Apple fetches it
    directly and does not follow redirects, so it is served in place with a
    JSON content type (the file has no extension). 404s when APPLE_TEAM_ID is
    unset, as assetlinks does: the app ID cannot be built without it.
    """
    team_id = os.getenv("APPLE_TEAM_ID", "").strip()
    if not team_id:
        return JSONResponse(status_code=404, content={"detail": "Not configured"})
    return JSONResponse(
        content={
            "applinks": {
                "details": [
                    {
                        "appIDs": [f"{team_id}.{IOS_BUNDLE_ID}"],
                        "components": [
                            {"/": "/share/*"},
                            {"/": "/join/*"},
                            {"/": "/verify-email/*"},
                            {"/": "/reset-password/*"},
                        ],
                    }
                ]
            }
        },
        media_type="application/json",
    )


# ── Privacy policy and terms of service (issue #421) ─────────────────────────
# Served by the API itself, not copied into the Flutter web build: Google's
# OAuth verification and the Play Console fetch these URLs without running JS,
# so they must be real HTML at stable paths; the web build only exists in the
# published image (never under pytest, never on an API-only deployment); and
# every client already knows this server's origin, so one route serves the
# web app, Android and iOS alike. Registered before the SPA catch-all, which
# would otherwise answer /privacy with index.html. A self-hosted server
# replaces the pages by mounting its own legal/ over /app/legal.
_legal_dir = os.path.join(os.path.dirname(__file__), "..", "legal")


def _legal_page(filename: str) -> FileResponse:
    resp = FileResponse(
        os.path.join(_legal_dir, filename), media_type="text/html; charset=utf-8"
    )
    resp.headers["Cache-Control"] = _NO_CACHE
    return resp


# HEAD as well as GET: link checkers (and some consent-screen validators) probe
# a URL with HEAD before fetching it, and a 405 reads as a broken link.
@app.api_route("/privacy", methods=["GET", "HEAD"], include_in_schema=False)
async def privacy_policy():
    return _legal_page("privacy.html")


@app.api_route("/terms", methods=["GET", "HEAD"], include_in_schema=False)
async def terms_of_service():
    return _legal_page("terms.html")


# Public so the Play Console's account-deletion URL works without the app.
@app.api_route("/delete-account", methods=["GET", "HEAD"], include_in_schema=False)
async def delete_account_page():
    return _legal_page("delete-account.html")


# ── Flutter web SPA — must be registered last so /api/... routes take priority ─
_web_dir = os.path.join(os.path.dirname(__file__), "..", "web_client")

_NO_CACHE = "no-cache"
_LONG_CACHE = "public, max-age=86400"


def _cache_control_for(full_path: str) -> str:
    """Cache-Control policy for a Flutter-web asset path.

    Flutter does NOT content-hash its entry-point filenames (``main.dart.js``,
    ``flutter.js``, ``flutter_bootstrap.js``, deferred ``*.part.js``, the service
    worker, ``index.html``, ``manifest.json``, ``version.json``). If any of those
    is allowed to sit in the browser cache, a returning user keeps running the
    *old* build after a deploy — including a stale ``main.dart.js`` that may carry
    a wrong baked API URL — until the cache expires. So every entry point is
    served ``no-cache`` (the browser must revalidate each load; a 304 keeps it
    cheap), guaranteeing the latest build is picked up immediately.

    Only the large, rarely-changing static trees (``assets/`` bundle data,
    ``canvaskit/`` runtime, tied to the Flutter SDK version, and the engine's
    ``fallback-fonts/``, whose paths carry their font version) get a day of
    caching.
    """
    if full_path.startswith(("assets/", "canvaskit/", "fallback-fonts/")):
        return _LONG_CACHE
    return _NO_CACHE


def _web_file(web_dir: str, full_path: str):
    """Locate ``full_path`` inside the web build.

    Returns ``(file, relative_path)`` when it names a regular file inside
    ``web_dir``, ``(None, None)`` when it names nothing there (a client-side
    route), and raises a 404 when it resolves outside ``web_dir``.

    Both sides are resolved with ``realpath``, so ``..`` segments, an absolute
    path (``/x`` or ``C:/x``), backslashes on Windows and symlinks are all
    judged by where they actually land. A symlink inside the build that points
    outside it is refused rather than followed. The root is resolved on every
    call, not cached, so a ``web_client`` that is itself a symlink swapped by a
    deploy is followed to the build it currently names.
    """
    web_root = os.path.realpath(web_dir)
    try:
        resolved = os.path.realpath(os.path.join(web_root, full_path))
        # commonpath raises ValueError for paths on different Windows drives,
        # realpath for an embedded NUL; neither can name a file in the build.
        inside = os.path.commonpath([web_root, resolved]) == web_root
    except ValueError:
        inside = False
    if not inside:
        # Not the SPA shell: no browser sends a path that climbs out of the
        # site, so this is not a client route and gets the plain 404.
        raise StarletteHTTPException(status_code=404)
    if not os.path.isfile(resolved):
        return None, None
    return resolved, os.path.relpath(resolved, web_root).replace(os.sep, "/")


class _SpaPathConvertor(PathConvertor):
    """A path that is never /api or /api/... .

    An unknown /api/... path is a missing endpoint, never a client route.
    Answering it with index.html and a 200 lets an out-of-date client take the
    page for a real response — e.g. save it as a project backup after an export
    route was renamed. Keeping /api out of the catch-all's pattern (rather than
    raising a 404 inside it) also keeps it from partially matching API paths:
    a POST to /api/projects would otherwise get a 405 from this GET route
    instead of the slash redirect to /api/projects/, so the API would answer
    differently depending on whether a web build is present.
    """

    regex = r"(?!api(?:/|$)).*"


register_url_convertor("spa_path", _SpaPathConvertor())

def _shell_response() -> FileResponse:
    """The Flutter web shell, never cached."""
    resp = FileResponse(os.path.join(_web_dir, "index.html"))
    resp.headers["Cache-Control"] = _NO_CACHE
    return resp


# ── Crawler-facing site (issue #710), registered before the catch-all ─────────
@app.api_route("/robots.txt", methods=["GET", "HEAD"], include_in_schema=False)
async def robots_txt():
    return PlainTextResponse(
        site.robots_txt(), media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": _NO_CACHE})


@app.api_route("/sitemap.xml", methods=["GET", "HEAD"], include_in_schema=False)
async def sitemap_xml():
    if not site.sitemap_served():
        raise StarletteHTTPException(status_code=404)
    return Response(
        site.sitemap_xml(), media_type="application/xml",
        headers={"Cache-Control": _NO_CACHE})


def _shell_or_404():
    """What a server that does not opt in has always answered: the web shell,
    or 404 without a web build."""
    if os.path.isdir(_web_dir):
        return _shell_response()
    raise StarletteHTTPException(status_code=404)


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
async def home_page():
    if site.marketing_enabled():
        return HTMLResponse(render_home(), headers=site.page_headers())
    return _shell_or_404()


# The Polarsteps pages (issue #711): marketing pages like `/`.
@app.api_route("/polarsteps-alternative", methods=["GET", "HEAD"], include_in_schema=False)
async def polarsteps_alternative_page():
    if site.marketing_enabled():
        return HTMLResponse(render_polarsteps_alternative(), headers=site.page_headers())
    return _shell_or_404()


@app.api_route("/import-from-polarsteps", methods=["GET", "HEAD"], include_in_schema=False)
async def polarsteps_import_guide_page():
    if site.marketing_enabled():
        return HTMLResponse(render_polarsteps_import_guide(), headers=site.page_headers())
    return _shell_or_404()


# The pages' optional screenshots. `path` so that the route owns the whole
# prefix: a name with a slash is a 404 here, never the SPA shell. The name is
# looked up in a fixed list, never joined into a path.
@app.api_route("/site-media/{name:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def site_media(name: str):
    path = site.media_path(name)
    if path is None:
        raise StarletteHTTPException(status_code=404)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": _NO_CACHE})


#: (path, modification time, text) of the shell last read for the share page.
_shell_text_cache = None
_warned_shell_anchors = False


def _shell_text() -> str:
    """index.html's text, read again only when the file's mtime changes."""
    global _shell_text_cache
    path = os.path.join(_web_dir, "index.html")
    mtime = os.stat(path).st_mtime_ns
    cached = _shell_text_cache
    if cached is not None and cached[0] == path and cached[1] == mtime:
        return cached[2]
    with open(path, encoding="utf-8") as f:
        text = f.read()
    _shell_text_cache = (path, mtime, text)
    return text


if os.path.isdir(_web_dir):
    # ── /share/<token> with link-preview tags (issue #712), before the catch-all
    @app.api_route("/share/{token}", methods=["GET", "HEAD"], include_in_schema=False)
    def share_page(token: str, memory: str | None = None):
        """The shell with the trip's og:/twitter: tags and title in its head.

        An unknown token, a shell without its anchors, or any failure while
        building the tags gives the unchanged shell: the page never fails
        because of its preview. Records no visit; the token is never logged.
        """
        global _warned_shell_anchors
        from api.share import _get_meta_project_and_type

        try:
            project, token_type, _pid, _owner = _get_meta_project_and_type(token)
        except StarletteHTTPException as exc:
            if exc.status_code != 404:
                _log.warning("share page: lookup failed (status %s)", exc.status_code)
            return _shell_response()
        except Exception as exc:
            _log.warning("share page: lookup failed (%s)", type(exc).__name__)
            return _shell_response()
        try:
            shell = _shell_text()
            head = share_head.build_tags(
                project, token, token_type, memory, site.public_origin())
            page = share_head.inject(shell, head)
        except Exception as exc:
            # The exception's type only: its text could carry the token.
            _log.warning("share page: building the preview tags failed (%s)",
                         type(exc).__name__)
            return _shell_response()
        if page == shell:
            if not _warned_shell_anchors:
                _warned_shell_anchors = True
                _log.warning("share page: index.html has no <title> or </head>; "
                             "serving it without preview tags")
            return _shell_response()
        return HTMLResponse(page, headers={"Cache-Control": _NO_CACHE})

    @app.get("/{full_path:spa_path}", include_in_schema=False)
    async def spa_fallback(full_path: str):
        """Serve the Flutter web build; fall back to index.html for SPA routing."""
        candidate, relative = _web_file(_web_dir, full_path)
        if candidate is not None:
            resp = FileResponse(candidate)
            # Keyed on where the file really is, so assets/../main.dart.js
            # keeps main.dart.js's no-cache policy.
            resp.headers["Cache-Control"] = _cache_control_for(relative)
            return resp
        return _shell_response()
