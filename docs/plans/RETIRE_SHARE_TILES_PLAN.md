# Retire the share links' raster tiles — Plan for #768

## Problem

Every share link still has the server draw raster map tiles of its trip that
no app shows. The Flutter shared view switched to vector polylines in
`94159ca7` (2026-05-14), first shipped in v0.32.0; no client built since
requests `/api/share/{token}/tiles/{z}/{x}/{y}.png`. Yet the first full
`/geo` of each link, and every edit of a shared trip, pre-renders every tile
the track crosses from zoom 0 to 14 into `data/tiles/`. For a long trip that is
minutes of CPU and disk, for nobody.

Keeping those unused tiles correct has also cost the most delicate code in
the share path. #735 had to add generation stamps, a tile folder per
generation, a liveness check after every write, a worker that must not render,
cleanup on revoke, trip deletion and account deletion, a wipe at API start, and
a test fixture that stops pre-render threads between tests. Each of those is a
place where a deleted or encrypted trip's route could outlive its link.

Owner decision (2026-12-13): **remove now**. The tile route answers 410 Gone,
the pre-render, cache and their machinery go, `data/tiles` is deleted at start,
and mercantile is dropped. Apps older than v0.32.0 show a shared trip without
its track line; accepted.

## Current state

- `src/tile_renderer.py` (Pillow + mercantile) holds:
  - the per-token feature cache with single-flight builds (`get_or_build_features`);
  - the pre-render pool (2 threads, zoom 0–14);
  - the disk cache `data/tiles/{token}/{generation}/{z}/{x}/{y}.png`;
  - `refresh_tile_cache`, `invalidate_tile_cache` and `empty_tile_cache`.
- `api/share.py`:
  - `GET /{token}/tiles/{z}/{x}/{y}.png` (`shared_project_tile`, `_tile_etag`, `_etag_matches`);
  - `GET /{token}/geo` → `_link_features` → `get_or_build_features(..., alive=_link_alive)`, which is the only reason the pre-render starts;
  - `_resolve_link` returns a generation stamp; `_link_alive` is a fresh DB read used only by the tile cache;
  - the shared `/geo` features come from `_build_features(project)` = `api.geo._build_full_geo_features(project, encoded=False)`, the same builder as the owner's `GET /api/geo/project` with `encoded=0`.
- `api/geo.py`:
  - `project_cache_stamp`, `_STAMP_START`, `_local_stamp_epoch`, `_local_stamp_issued`, `_stamp_lock`, `_note_shared_success`, called from `_shared_generation` and `bust_geo_cache`. They serve only the share `/geo` and the tiles.
  - The owner's full-res route caches gzip bytes under `(project_id, encoded)` with `_geo_cache_get` / `_geo_cache_store` and a generation read before the load. That generation is shared through Redis when one is configured (#173), so a worker's `bust_geo_cache` is honoured by the API process.
- `api/project_shared.py`:
  - `queue_share_tiles_refresh(background_tasks, project_id)` evicts this process's share lookups (`invalidate_share_cache`, #712 Decision 7a), then enqueues `_refresh_share_tiles` → `_refresh_share_tiles_once`.
  - In a worker (`_in_worker`), that job only evicts the worker's own lookups; in the API it also rebuilds features and calls `refresh_tile_cache`. `_SLOW_SHARE_REFRESH_SECONDS` warns on slow runs.
  - Call sites:
    - `api/activities.py` (12 sites);
    - `api/segments.py` (5);
    - `api/project_items.py` (3);
    - `api/project_transfer.py` (2);
    - `api/strava.py` (1).
- Cleanup sites:
  - revoke: `api/project_shares.py` `_evict_revoked`;
  - trip deletion: `api/projects.py` (loop calling `invalidate_tile_cache`);
  - account deletion: `src/auth/account_deletion.py` `_evict_share_links`, which also evicts share lookups and busts the geo cache;
  - API start: `api/router.py` `empty_tile_cache()`.
- `api/middleware.py:35` lists the tile route as a DEBUG-logged route.
- Flutter: `MapPanel.trackTileUrlTemplate` (`flutter_client/lib/src/projects/map_panel.dart`) is declared and read but set by nobody.
- Tests:
  - only about tiles:
    - `test_tile_renderer_logging.py`
    - `test_tile_cache_concurrency.py`
    - `test_tile_cache_paths.py`
    - `test_share_tile_coalescing.py`
    - `test_share_tiles_deleted_in_flight.py`
    - `test_share_tiles_generation.py`
    - `test_share_refresh_slow_warning.py`
    - the `_drain_tile_prerender` autouse fixture in `tests/conftest.py`
  - patch the renderer but test other things:
    - `test_share_refresh_writers.py`
    - `test_share_preview.py`
    - `test_import_replace.py`
    - `test_share_geo_simplified.py`
    - `test_geo_segment_route_status.py`
- Docs mention the tiles:
  - `README.md:222`
  - `PROJECT_STRUCTURE.md:29`, `:66`
  - `docs/DEPLOYMENT_VPS.md:349`
  - `docker-compose.yml.example:122`, `:136`
  - `docs/LAUNCH_QA.md:143` (step S8)
- `mercantile` (`pyproject.toml`) is imported only by the renderer and two tile tests.

## Decisions

1. **The tile route stays, answering 410 Gone with no body work.** It does not
   resolve the token, read the DB or touch the disk. A 404 would read as "this
   link is dead" and a removed route as "never existed"; 410 says the resource
   is retired. Ruled out: removing the route (old apps then get a generic 404
   per tile and the API log fills with unmatched-route noise). The handler is
   `async` and does nothing else, so a burst of old-app tile requests costs no
   thread pool slot.

2. **The share `/geo` serves the owner's full-resolution cache entry.** It uses
   key `(project_id, False)`, with `_geo_cache_get` / `_geo_cache_store`, the
   generation read before the load, and gzip bytes with
   `Content-Encoding: gzip`, exactly as `api.geo.project_geo` does with
   `encoded=0`. The features are the ones the route returns today, built by
   the same `_build_full_geo_features(project, encoded=False)` from a fresh read
   by row id. The owner's route and every share link of the trip then share one
   entry, and every writer already busts it (`bust_geo_cache`), across processes
   through Redis.
   - Ruled out: keeping a per-token feature cache in a new module. It is a
     second cache of the same bytes, with its own invalidation to keep right,
     and the stamps exist only for it.
   - Guard (R1-2): the share `/geo` counts its builds in flight per
     `(project_id, False)`. A build that starts while another runs for the same
     key logs one WARNING with the trip id and the count, never the token; a
     build over 5 s logs its duration. That tells us whether a burst of viewers
     after an edit ever rebuilds the same map in parallel.
   - Cost accepted: the owner route has no single-flight, so two cold requests
     for one trip may build twice, as the owner's own map already can.

3. **Generation stamps go.** That means `project_cache_stamp`, `_STAMP_START`,
   the local stamp epoch and `_note_shared_success` with its two call sites. With
   Decision 2 nothing reads a stamp. The geo cache's own generation counter
   (#173) is untouched.

4. **The refresh hook becomes eviction only, and is renamed.**
   `queue_share_tiles_refresh` → `evict_share_links(project_id)`. It is a plain
   synchronous call that evicts this process's share lookups for the trip's
   tokens: the #712 Decision 7a part, unchanged. The enqueued job, its
   coalescing key, `_refresh_share_tiles*`, `_in_worker` and
   `_SLOW_SHARE_REFRESH_SECONDS` go.
   - Why no job: the job's only remaining effect was an eviction in whichever
     process ran it. In a worker that process never serves share links; without
     a broker it is the API, which the synchronous call already covered.
   - The `background_tasks` argument goes with the job. Callers whose only use
     of `background_tasks` was this call keep their own parameter as it is:
     route signatures are not changed by this plan.
   - Ruled out: keeping the name. It would say "tiles" in 23 places that no
     longer touch any.

5. **Cleanup sites drop their tile step and keep the rest.**
   - Revoke keeps its share-lookup eviction.
   - Trip deletion keeps its share-cache eviction.
   - Account deletion's `_evict_share_links` keeps its eviction and geo bust.
   - The share `/preview.png` path is not touched.

6. **`data/tiles` is removed at API start, best-effort.** The startup call to
   `empty_tile_cache()` in `api/router.py` becomes a removal of the whole
   `data/tiles` directory. It runs synchronously in the lifespan, where
   `empty_tile_cache()` runs today (it starts no thread), logs a failure by
   exception type only, and never stops the start. (R1-4)
   step stays: it costs one `exists()` once the folder is gone, and it is what
   cleans a server restored from an older backup.

7. **The Flutter dead parameter goes.** `MapPanel.trackTileUrlTemplate` and its
   `TileLayer` branch are removed; nothing sets it.

8. **`mercantile` is removed from the dependencies** (`pyproject.toml`,
   `uv.lock`). Pillow stays: other code uses it.

## Review envelope

REVIEW.md defaults apply. The change removes a background thread pool and a
disk cache. It adds no trust boundary, external service, concurrency or
client. The share `/geo` moves onto an existing cache whose cross-process
behaviour (#173) is part of the defaults' E1.

## Boundaries crossed

- **API contract:**
  - `GET /api/share/{token}/tiles/{z}/{x}/{y}.png` answers 410 for every request; today it answers 200, 304, 400 or 404. Only apps older than v0.32.0 call it. They show the shared trip without its track line (owner-accepted, E5).
  - `GET /api/share/{token}/geo` keeps its JSON body, a FeatureCollection with the same features, but is sent gzip-encoded with `Content-Encoding: gzip`, as the owner's `/api/geo/project` already is. Every client (browser, `dart:io` and `package:http`) decodes it transparently.
  - The non-standard top-level `_bbox` key the tile renderer added to each feature in place is no longer present. No client reads it: the Flutter shared view and the notifier have no reference.
- **Schema:** none.
- **Stored data:** `data/tiles/` is deleted at start (Decision 6). It is a cache, rebuilt by nothing.
- **Export formats:** none.

## Conventions

- Delete, don't deprecate. A removed function is removed with its tests, not
  kept "for compatibility": nothing outside this repo imports it.
- No comment or docstring left behind that describes the tiles as current.
  History stays in `docs/plans` and `docs/reviews`, which are not edited.
- The ledgers and plans of #735 and #712 are records; they are not edited.

## Open decisions

None blocking. The startup removal of `data/tiles` (Decision 6) could be
dropped in a later release once every self-hosted server has run it. That is
not needed for this plan.

## Execution units

### Wave 1

#### U1 — Server: retire the tiles and the stamps; share `/geo` on the owner cache

- **Goal:** No server code renders, stores, refreshes or serves raster share tiles. The tile route answers 410. The share `/geo` serves the owner's full-res cache entry.
- **Scope:**
  - delete: `src/tile_renderer.py`;
  - change:
    - `api/share.py`
    - `api/geo.py`
    - `api/project_shared.py`
    - `api/project_shares.py`
    - `api/projects.py`
    - `api/router.py`
    - `api/middleware.py`
    - `src/auth/account_deletion.py`
  - the `queue_share_tiles_refresh` call sites, renamed to `evict_share_links(project_id)`:
    - `api/activities.py`
    - `api/segments.py`
    - `api/project_items.py`
    - `api/project_transfer.py`
    - `api/strava.py`
  - tests, delete:
    - `tests/test_tile_renderer_logging.py`
    - `tests/test_tile_cache_concurrency.py`
    - `tests/test_tile_cache_paths.py`
    - `tests/test_share_tile_coalescing.py`
    - `tests/test_share_tiles_deleted_in_flight.py`
    - `tests/test_share_tiles_generation.py`
    - `tests/test_share_refresh_slow_warning.py`
  - tests, change:
    - `tests/conftest.py` (remove `_drain_tile_prerender`, and `_restore_traxjourney_role` if nothing else needs it)
    - `tests/test_share_refresh_writers.py`
    - `tests/test_share_preview.py`
    - `tests/test_import_replace.py`
    - `tests/test_share_geo_simplified.py`
    - `tests/test_geo_segment_route_status.py`
    - `tests/test_jobs_never_call_strava.py` (its scan expects `_refresh_share_tiles` among the queued jobs; take it out of the expected set)
    - `tests/test_activity_encrypted_edit.py`, `tests/test_activity_encrypted_split.py`, `tests/test_activity_shared_rows.py` (they patch `queue_share_tiles_refresh` by name; R1-1)
    - any other test that imports a removed name (found with `--collect-only`)
  - create: `tests/test_share_tiles_retired.py`.
- **Context:**
  - read this plan's Decisions 1–6;
  - the example for the share `/geo` is `api/geo.py` `project_geo` (cache get → generation before the load → build → store → gzip `Response`);
  - the example for the startup removal is the current `empty_tile_cache` call in `api/router.py` and its best-effort logging;
  - `docs/plans/SHARE_TILES_REFRESH_PLAN.md` explains what each removed piece was for.
- **Do:**
  1. Replace `shared_project_tile` with an `async` handler that returns `Response(status_code=410)` and nothing else (no token lookup). Keep its path and summary ("Retired: raster track tile").
  2. Rewrite `shared_project_geo`:
     - resolve the link with the 60 s lookup (`_get_meta_project_and_type`, as `_resolve_link` does now, minus the stamp);
     - record the visit as now;
     - then serve as `project_geo` does with `encoded=False`: cache key `(project_id, False)`, `_geo_generation` read before a fresh `_repo.get_project(sess, project_id, include_elevation=False)`, `_build_features(project)`, `_gzip_geo`, `_geo_cache_store`, `Content-Encoding: gzip`.
     - A trip gone between lookup and load is a 404.
     - Guard (Decision 2, R1-2): a module-level count of builds in flight per `(project_id, False)`, under a lock, incremented before the load and decremented in `finally`. When it is above 1 at increment, log one WARNING with the trip id and the count (never the token). Log the build duration as a WARNING when it exceeds 5 s.
     - Remove `_resolve_link`, `_link_alive` and `_link_features`, and every tile import.
  3. In `api/geo.py`, remove `project_cache_stamp`, `_STAMP_START`, `_local_stamp_epoch`, `_local_stamp_issued`, `_stamp_lock` and `_note_shared_success`, and the two calls of the latter.
  4. In `api/project_shared.py`:
     - replace `queue_share_tiles_refresh` with `evict_share_links(project_id)`: the token read and the `invalidate_share_cache` loop, nothing enqueued;
     - remove `_refresh_share_tiles`, `_refresh_share_tiles_once`, `_in_worker` and `_SLOW_SHARE_REFRESH_SECONDS`;
     - keep `_run_coalesced`, which stats still uses;
     - update every call site; a caller passing `background_tasks` now passes only the project id.
  5. Revoke, trip deletion and account deletion: drop the tile step, keep the rest (Decision 5).
  6. `api/router.py`: replace `empty_tile_cache()` with a best-effort removal of the `data/tiles` directory (same root the renderer used: `<repo>/data/tiles`). Synchronously, in the lifespan where `empty_tile_cache()` is called today; same logging style (Decision 6, R1-4).
  7. `api/middleware.py`: drop the tile route from the DEBUG list only if the list is about high-volume routes and 410s are now negligible; otherwise keep it. Record the choice in the report.
  8. Delete `src/tile_renderer.py` and the tile-only tests. Fix the mixed tests: remove the renderer stubs, and turn assertions that a refresh was queued into assertions that the share lookup was evicted. In `test_activity_encrypted_edit.py` and `test_activity_encrypted_split.py`, the #735 property (encrypting a track takes it off the share link) is carried by their existing `("geo", trip)` assertions: under Decision 2 the share `/geo` is served from the geo cache that `bust_geo_cache` drops. Those assertions stay unchanged. The `("tiles", trip)` assertions become assertions that `evict_share_links` was called for the trip. Do not add a share `/geo` plaintext check inside these fixtures, which stub `bust_geo_cache`; an end-to-end check, if added, goes in `tests/test_share_tiles_retired.py` with `bust_geo_cache` left real and the share `/geo` warmed before the edit (R1-1, R2-1).
  9. `tests/test_share_tiles_retired.py` covers:
     - (a) the tile route answers 410 for a live token, a revoked one and garbage, with no DB access (patch `get_session` to fail);
     - (b) the share `/geo` returns the same feature list as the owner's `/api/geo/project?encoded=0`;
     - (c) after a writer edits the trip, as one call of `bust_geo_cache` does, the share `/geo` returns the new geometry;
     - (d) a bust from "another process" (patched `_shared_generation` advancing) makes the share `/geo` rebuild;
     - (e) a revoked link and a deleted trip are 404 on `/geo`;
     - (f) API start removes an existing `data/tiles` tree, and a failure to remove it does not stop the start;
     - (h) two concurrent cold builds for one trip log the overlap WARNING with the trip id and no token (R1-2);
     - (g) no module under `api/` or `src/` imports `tile_renderer` or `mercantile` (source scan).
- **Acceptance:**
  - `pytest --collect-only -q` on the whole suite: no import error;
  - the four R1-1 test files pass;
  - `pytest tests/test_share_tiles_retired.py tests/test_share_refresh_writers.py tests/test_share_preview.py tests/test_share_geo_simplified.py tests/test_geo_segment_route_status.py tests/test_import_replace.py tests/test_project_shares_api.py tests/test_account_deletion.py` passes;
  - `grep -rn "tile_renderer\|project_cache_stamp\|queue_share_tiles_refresh\|_refresh_share_tiles\|_link_alive" api src tests` returns nothing.
- **Out of scope:**
  - the Flutter client;
  - docs;
  - `pyproject.toml` / `uv.lock`;
  - the low-res and simplified share routes, beyond removing renderer stubs from their tests;
  - `src/share_preview.py`;
  - adding single-flight to the owner geo route.
- **Latitude:** `local design`.
- **Escalate if:**
  - a file outside Scope must change (X3);
  - a writer turns out to change shared geometry without calling `bust_geo_cache`. That would make Decision 2 serve stale geometry; report it, don't add the bust;
  - the share `/geo` features differ from the owner's `encoded=0` features in anything but `_bbox`.
- **Depends on:** —

#### U2 — Flutter: remove `MapPanel.trackTileUrlTemplate`

- **Goal:** The map panel no longer has a raster track tile layer parameter.
- **Scope:** `flutter_client/lib/src/projects/map_panel.dart`; any Flutter test that passes the parameter.
- **Context:** Decision 7. Follow how the panel's other optional layers are composed (the `children` list where the `TileLayer` branch sits).
- **Do:** Remove the field, the constructor parameter, the read sites and the `TileLayer` it builds. Remove any argument passing it.
- **Acceptance:**
  - `flutter analyze` is clean;
  - `flutter test test/` passes;
  - `grep -rn trackTileUrlTemplate flutter_client` returns nothing.
- **Out of scope:** any other map layer; the shared view.
- **Latitude:** `none`.
- **Escalate if:** something does set the parameter; a file outside Scope must change (X3).
- **Depends on:** —

### Wave 2

#### U3 — Dependencies and docs

- **Goal:** `mercantile` is gone from the dependencies, and no current doc describes share tiles as live.
- **Scope:**
  - `pyproject.toml`
  - `uv.lock`
  - `README.md`
  - `PROJECT_STRUCTURE.md`
  - `docs/DEPLOYMENT_VPS.md`
  - `docker-compose.yml.example`
  - `docs/LAUNCH_QA.md`
- **Context:** Decisions 6 and 8. Follow how `docs/plans/UV_MIGRATION_PLAN.md`'s delivery changed dependencies: edit `pyproject.toml`, then `uv lock`. Never hand-edit `uv.lock`.
- **Do:**
  1. Remove `mercantile` from `pyproject.toml`, run `uv lock`, and check the diff removes only mercantile (and anything only it pulled in).
  2. Docs:
     - `README.md` and `PROJECT_STRUCTURE.md`: drop the tile cache and renderer;
     - `docs/DEPLOYMENT_VPS.md` and `docker-compose.yml.example`: drop the `data/tiles` mention, or say it is removed at start;
     - `docs/LAUNCH_QA.md` S8: check that the tile URL answers 410 and that `/geo` is 404 after a trip deletion.
- **Acceptance:**
  - `uv lock --check` passes (equivalently, `uv sync --locked` succeeds);
  - `grep -rn mercantile pyproject.toml uv.lock` returns nothing;
  - the full pytest suite passes (`--ignore` list as in `.github/workflows/test.yml`);
  - `grep -rln "tiles" README.md PROJECT_STRUCTURE.md docs/DEPLOYMENT_VPS.md docker-compose.yml.example docs/LAUNCH_QA.md` shows only mentions of basemap tiles or of the retirement.
- **Out of scope:** `docs/plans/*`, `docs/reviews/*`, `CHANGELOG`-like files, Dockerfile.
- **Latitude:** `none`.
- **Escalate if:** `uv lock` changes any other package's version; a file outside Scope must change (X3).
- **Depends on:** U1.

## Definition of done

- `GET /api/share/{token}/tiles/{z}/{x}/{y}.png` answers 410 for every request, without touching the DB or the disk.
- The share `/geo` returns the same features as the owner's full-res geo, from the same cache entry, and reflects an edit as soon as the owner's map does.
- Nothing under `api/` or `src/` imports `tile_renderer` or `mercantile`; `src/tile_renderer.py` does not exist; no thread pool named `tile-prerender` is created.
- After an API start, `data/tiles` does not exist.
- Revoke, trip deletion and account deletion still evict the share lookups (their existing tests pass).
- `flutter analyze` is clean, and `MapPanel` has no `trackTileUrlTemplate`.
- `mercantile` is absent from `pyproject.toml` and `uv.lock`.
- The full pytest suite and `flutter test` pass; CI is green.
- #768 is closed by the PR.
