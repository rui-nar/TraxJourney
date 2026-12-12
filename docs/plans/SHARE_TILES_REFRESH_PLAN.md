# Share map data follows the trip — Plan for #735

## Problem

A share link serves two things built from the trip's routes that can stay
behind the trip:

- the raster tiles under `data/tiles/<token>/`, and
- the full geometry of `GET /api/share/{token}/geo`, held per token in the
  API process (`src/tile_renderer.py`, `_feature_cache`).

Both are refreshed only when a writer calls `queue_share_tiles_refresh`. Five
writers change a trip's routes without calling it: the Strava enrichment task,
the activity re-fetch job and the encrypted-field write in `api/activities.py`,
the route-resolve job in `api/segments.py`, and `strava_sync` in
`api/strava.py`. After one of them, the link keeps the old routes until some
other edit refreshes them. For a track the owner has just encrypted, that
means the route in clear stays readable through the link.

Three further gaps were found while reading the code for this plan:

- **With a Redis broker the refresh runs in a worker.** It clears the worker's
  copy of the geometry, never the API's, so `/geo` keeps the old routes until
  the link is revoked or the API restarts — after *any* edit, not only the
  five above. The API can also write tiles back to disk from that old copy.
- **Tiles outlive the trip.** Deleting a trip or an account leaves its tile
  folder, and the tile route serves a file from disk before it looks the
  token up, so the tiles of a deleted trip are still served.
- **Tiles are sent with `Cache-Control: public, max-age=86400`** on an address
  that never changes, so any shared cache keeps them a day after a fix.

How we know: plan review of #712 (ledger `docs/reviews/SHARE_PREVIEWS_PLAN.md`,
R3-4), issue #735, and the code read on 2026-12-12. Nothing was reproduced on
a running server.

The owner states that no trip is encrypted on the production server today
(2026-12-12), so no route in clear is known to be exposed there.

## Current state

- `src/tile_renderer.py`: `_feature_cache` (token → features, no expiry);
  tiles at `data/tiles/<token>/<z>/<x>/<y>.png`; `get_or_build_features`
  builds once per token and schedules a pre-render to zoom 14;
  `refresh_tile_cache` removes the token's folder, drops its features and
  renders again; `invalidate_tile_cache` removes both (revoke).
- `api/share.py`: `/geo` (`:467-478`) builds features from the trip object
  that `_get_project_and_type` caches for 60 s; the tile route (`:592-626`)
  answers from disk first, without resolving the token.
- `api/project_shared.py:277-295`, `queue_share_tiles_refresh`: evicts the
  60 s share lookups in the calling process, then queues
  `_refresh_share_tiles` (a worker when a broker is configured, otherwise a
  background task or inline).
- `api/geo.py:200-245`: `bust_geo_cache` bumps a per-trip generation counter,
  shared through Redis when there is one; `project_cache_generation` reads
  it. Every one of the five writers already calls `bust_geo_cache`.
- `api/share.py:481-492`, `_load_shared_project`: the simplified-geometry
  route already reads the trip fresh and keys its cache by that generation,
  for the reason this plan needs (#321).
- No first-party client has drawn the raster tiles since `94159ca7`
  (2026-05-14); builds older than that still request them.

## Decisions

1. **The geometry kept for a link is stamped with the trip's generation.**
   `_feature_cache` holds `(stamp, features)`. A read passes the current
   stamp, read before the trip is loaded; an entry with another stamp is
   rebuilt. The stamp is a string from a new `project_cache_stamp(project_id)`
   in `api/geo.py`: the generation, prefixed by where it was read — the
   shared counter in Redis or this process's own. The two counters do not
   count the same things (a worker's busts reach only Redis), so the same
   number from the other counter must not match (R2-1). A stamp read from a
   process's own counter also carries a value that process chose when it
   started: its numbers mean nothing to another process, or to the same one
   after Redis has come back and gone again (envelope answer, round 3).
   "Generation" below means this stamp. Every route change already
   bumps that counter in every process, so `/geo` follows the trip without
   each writer having to remember a second call, and whatever process did the
   write. *Rules out* clearing the API's copy from `queue_share_tiles_refresh`:
   it would still miss a write made in a worker (route resolve), and would
   depend on every future writer calling it.

2. **Features are built from the trip read fresh**, by row id, not from the
   60 s cached trip object: a build from a stale object would be stamped with
   the new generation and kept. The read is the one the owner's
   full-resolution geo route makes — with the tracks, without the elevation
   profiles (`get_project(..., include_elevation=False)`); *not*
   `_load_shared_project`, whose light load carries no track and would turn
   every activity into a straight line (R1-1). The token is still resolved
   through the cached lookup (it gives the row id and answers 404 for a dead
   link). One build runs at a time per token and generation; requests that
   arrive meanwhile wait for it and share its result (R1-6).

3. **Tiles live under their generation:**
   `data/tiles/<token>/<generation>/<z>/<x>/<y>.png`. Writing a tile for a
   generation removes the token's other generation folders first. A tile
   rendered from old routes can then never be served for the current trip,
   and a pre-render running in another process cannot refill the folder with
   old tiles.

4. **The tile route resolves the token before it reads the disk.** A revoked
   link, a deleted trip and a deleted account answer 404 whatever is on disk.
   The lookup is the 60 s cached one, so a tile served from disk still costs
   no database read in the common case. When that lookup is cold it loads the
   trip, and the generation read can be a Redis call: both run in the thread
   pool, never on the event loop (R1-5).

5. **The whole tile folder is emptied when the API starts.** Without Redis the
   generation counter restarts at zero with the process, so tiles from before
   the restart cannot be trusted by number. Emptying it also removes, on the
   deploy of this change, every folder of the old layout and every folder
   whose link is gone — which is why no purge script is needed (owner,
   2026-12-12). Tiles are rendered again on demand. The workers do not empty
   it. *Rules out* a sweep that compares folders with live tokens: more code
   for the same result.

6. **Deleting a trip or an account removes its links' tiles and cached
   lookups** at once (`invalidate_tile_cache`, `invalidate_share_cache`),
   after the commit, as revoke does (`api/project_shares.py`, `_evict_revoked`).

7. **The five writers call `queue_share_tiles_refresh`.** With Decisions 1–4
   the link is already correct without it; the call evicts the 60 s share
   lookups (low-res geometry, details, preview card) in the calling process
   and, where the refresh runs in the API process, renders the tiles ahead of
   the next visitor (a worker renders nothing and writes nothing under
   `data/tiles/`: a render killed with its job could leave tiles behind a
   deletion, ledger I2-1; the API draws them on demand). For the encrypted-field
   write, which runs in a request of the API process, that makes every share
   route follow at once. For the three that can run in a worker the 60 s
   residual of #712's Decision 7a remains for those lookups; it holds no
   route that was not already public a minute earlier.

8. **Tiles are sent `Cache-Control: no-cache` with an `ETag`** that is a
   digest of the tile's bytes; a matching `If-None-Match` answers 304. The
   tile is read (or drawn) either way, so a 304 saves the transfer only —
   and it can never confirm a tile that differs from the one the server
   would send, whatever the counters did in between (R1-2, R2-1). *Rules out*
   an ETag made of the generation, with or without a value chosen at start. A cache may keep a tile
   but must ask before using it. *Rules out* putting the generation in the
   address: installed builds that still use tiles build the address
   themselves.

## Review envelope

REVIEW.md defaults apply, with these additions:

- API and workers are separate processes sharing `data/` (`docs/DEPLOYMENT_VPS.md`,
  "Background job worker"); a refresh can run in either. Both layouts — with
  and without Redis — are inside the envelope.
- Redis losing its counters while the API keeps running: the generation
  falls back to a lower number. Inside the envelope only as far as "a link
  never serves routes of a trip that has since been edited *and requested*":
  the first request after the fall writes under the new number and removes
  the old folder. A number reached again with no request in between is
  outside.
- A viewer who loaded the routes before the owner changed them keeps what
  their device already holds. Outside the envelope.
- Old clients that draw raster tiles keep working at the same address.
- Pre-rendering to zoom 14 on the first `/geo` of a link stays as it is.
  With a broker, a pre-render started by a worker job may not outlive the
  job; drawing on demand is enough there (envelope answer, round 1).
- Route changes that never call `bust_geo_cache` are outside this plan,
  except the one named in round 1: account deletion taking the deleted
  user's rows out of other users' trips, which U2 makes bust those trips.
- The server confirming a changed tile as unchanged (a false 304) is inside
  the envelope, under every state of the counters (envelope answers, rounds
  1 and 2). The "Redis losing its counters" line above is about tiles on the
  server's disk only.
- Route changes made by a worker while Redis is unreachable are not seen by
  the API until its next own change or restart: that is how the shared
  counter already works for every cache keyed by it (#173). Outside.

## Boundaries crossed

- **Stored data:** the layout of `data/tiles/` changes; the folder is a cache
  and is emptied at start. No migration.
- **API contract (F4):** the tile route's `Cache-Control` changes and it gains
  `ETag` / 304. Its address and body do not change. It answers 404 for a
  token that no longer exists where it used to answer 200 from disk.
- **Roll-back:** the previous server ignores the generation folders (it looks
  for `<token>/<z>/…`) and renders again; nothing to undo.

## Conventions

- `src/tile_renderer.py` does not import from `api/`: the generation is passed
  in by the caller.
- The generation is read before the trip is loaded, never after.
- A share token is never written to a log line (existing rule of
  `_evict_revoked`).
- Python tests run in the `vlo-pytest` container with `/venv/bin/python -m pytest`.
- Disclosure: commit messages and the PR say what changed and name the draft
  advisory; they do not walk through how to read someone's route. The
  `Release-Note:` trailer is in English.

## Open decisions

- **O1 — Advisory publication.** A draft advisory is opened with this change.
  The owner publishes it with `patched_versions` set to the release carrying
  it, after production reports that version. Owner action, after deploy.
- **O2 — Retire the raster tiles.** No current client draws them, and the
  first `/geo` of every link still renders up to zoom 14 for nobody. Not
  decided here; a follow-up issue records it.
- **O3 — Severity** of the advisory: orchestrator default "low" (needs the
  link, which the owner published, and a route the owner later encrypted;
  none exists in production per the owner). Owner to confirm when publishing.

## Execution units

### Wave 1

#### U1 — Tiles and link geometry are stamped with the trip's generation

- **Goal:** `/geo` and the tile route of a share link never serve routes from
  before the trip's last change, in any process layout, and never serve a
  dead link.
- **Scope:** `src/tile_renderer.py`, `api/share.py`, `api/geo.py`
  (`project_cache_stamp` only), `api/project_shared.py`
  (`_refresh_share_tiles_once` only), `api/router.py` (lifespan only),
  `tests/test_tile_cache_paths.py`, `tests/test_tile_cache_concurrency.py`,
  `tests/test_share_tile_coalescing.py`, `tests/test_tile_renderer_logging.py`,
  `tests/test_share_preview.py` (only where it calls a changed signature),
  new `tests/test_share_tiles_generation.py`.
- **Context:** this plan's Decisions 1–5 and 8. Follow
  `shared_project_geo_simplified` and `_load_shared_project` in `api/share.py`
  for "generation first, then a fresh read by row id", and
  `api/projects.py:275` for the read-before-load comment. Read
  `tests/test_share_tile_coalescing.py` for how the tile tests stub the
  broker and the cache root.
- **Do:**
  1. `tile_renderer`: `_feature_cache` values become `(generation, features)`.
     `get_or_build_features(token, generation, build)` returns the cached
     features only when the stamp matches; otherwise builds, stores under the
     stamp it was given and schedules the pre-render for that generation.
     One build per token and generation: concurrent callers wait for it.
     Correct the docstring, which claims that today.
  2. Tile paths gain the generation folder. `get_cached_tile`,
     `get_or_create_tile`, `_do_prerender`, `refresh_tile_cache` take the
     generation. Creating the folder of a generation removes the token's
     other generation folders, under the token lock. `invalidate_tile_cache`
     keeps removing the whole token folder.
  3. `empty_tile_cache()`: removes everything under the cache root; called
     once from the API's lifespan before requests are served, not from a
     worker. A failure is logged (type only) and does not stop the start.
  4. `api/share.py`: a helper that, for a token, resolves it (404 as today),
     reads the generation, and builds features from a fresh read by row id
     with tracks (Decision 2). `/geo` and the tile route use it. The tile
     route resolves the token first, then reads the disk — all of it in the
     thread pool, nothing that can block on the event loop; it sends
     `Cache-Control: no-cache` and an `ETag` that is a digest of the bytes it
     would send, and answers 304 to a matching `If-None-Match`.
  6. `api/geo.py`: `project_cache_stamp(project_id) -> str`, beside
     `project_cache_generation`: `"r<n>"` when the shared counter answered,
     `"l<start value>-<n>"` when the process's own was used; a stamp read
     from the shared counter drops what this process had stamped locally for
     that trip's links (so a local number met again later cannot match). Nothing else in that file
     changes.
  5. `_refresh_share_tiles_once` reads the generation before loading the trip
     and passes it on.
- **Acceptance** (new tests unless named):
  - after `bust_geo_cache` alone — no refresh queued — `/geo` returns the new
    routes and a tile request renders from them, although the old tile is on
    disk; the fixture activities carry real tracks of more than two points
    and the test asserts the coordinates returned, not their count;
  - twenty concurrent requests after a bust build the features once;
  - an ETag issued for a tile answers 304 only while the tile's bytes are
    the same: after the routes change it answers 200, including when the
    generation number is the same as before (a simulated restart, and a
    simulated Redis outage that falls back to an equal local number);
  - features stamped from the shared counter are rebuilt when the stamp is
    read from the local one with the same number; features stamped locally,
    then a shared read, then the same local number again: rebuilt;
  - the tile route awaits nothing but the thread pool before its response
    (a test that fails if the token lookup or the generation read is called
    on the event-loop thread);
  - the same with the refresh run by a stand-in for another process (the
    renderer's cache of the "API" untouched by it);
  - a build that starts before a bust and ends after it is not kept for the
    new generation;
  - a tile on disk for a token that no longer resolves answers 404;
  - `empty_tile_cache` removes old-layout and new-layout folders and
    survives a missing root;
  - the tile response carries `no-cache` and the ETag; a matching
    `If-None-Match` answers 304; a stale one answers 200;
  - `tests/test_tile_cache_paths.py` still proves a hostile token never reads
    outside the root;
  - the whole suite collects (`pytest --collect-only -q`) and the tile, share
    and preview test files pass.
- **Out of scope:** removing the pre-render; the 180th-meridian drawing of
  tiles (#749); the 60 s share lookups; the client.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed; `_load_shared_project`
  cannot give `_build_features` what the cached trip object gave it; the
  token lookup turns out to read the database on every tile request.
- **Depends on:** —

#### U2 — Every route writer refreshes the link; deletions clear it

- **Goal:** the five writers queue the share refresh, and deleting a trip or
  an account removes its links' tiles and cached lookups.
- **Scope:** `api/activities.py`, `api/segments.py`, `api/strava.py`,
  `api/projects.py` (`delete_project` only), `src/auth/account_deletion.py`,
  new `tests/test_share_refresh_writers.py`, `docs/ENCRYPTION.md` (one
  sentence where sharing is described), `docs/LAUNCH_QA.md` (one row).
- **Context:** Decisions 6 and 7. Follow the existing calls
  `queue_share_tiles_refresh(background_tasks, project_id)` in
  `api/activities.py` (for example near `:1858`) and, for the deletions,
  `_evict_revoked` in `api/project_shares.py` (order: share lookups, then
  tiles; after the commit; token never logged).
- **Do:**
  1. Add the call after `bust_geo_cache` in `_enrich_activities_background`,
     `_refresh_activity_job`, `_resolve_route_job` (pass `None`: they are
     already off the request path), `update_activity_fields` (its
     `background_tasks`, for the holder trip) and `strava_sync`.
  2. `delete_project`: after the commit, `invalidate_tile_cache` for each of
     the trip's tokens, beside the existing `invalidate_share_cache`.
  3. Account deletion: collect the tokens of the trips it deletes before they
     go; after the commit evict lookups and tiles for each. It also takes the
     deleted user's rows out of other users' trips: after the commit, call
     `bust_geo_cache` for each of those trips (`api/auth.py` and
     `api/admin.py` are its two callers; do it inside
     `src/auth/account_deletion.py` if the trips are known there, otherwise
     escalate).
- **Acceptance:** one test per writer that the refresh is queued for the
  right trip (with `enqueue` stubbed to record, as #712's acceptance did);
  for the encrypted-field write, that the share lookups of the holder trip
  are evicted before the response; deleting a trip, and deleting an account,
  leave no tile folder for their tokens and their link answers 404; a failing
  tile eviction does not undo the deletion; deleting an account whose rows
  sat in another user's trip bumps that trip's generation. Whole suite collects; the new
  file and `tests/test_project_shares_api.py` pass.
- **Out of scope:** any other caller of `bust_geo_cache`; the choke-point
  variant (queueing from inside `bust_geo_cache`); `tile_renderer` itself.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed; account deletion removes
  trips in a way that hides their tokens before they can be read; a writer
  runs where opening a session for `queue_share_tiles_refresh` would nest
  inside an open write transaction.
- **Depends on:** —

## Definition of done

- After each of the five writers, and after any edit made in a worker, the
  link's `/geo` and tiles show the trip as it is, with and without Redis.
- A track encrypted by its owner is absent from every share route on the
  next request.
- The tiles of a revoked link, a deleted trip and a deleted account are gone
  and not served.
- Nothing under `data/tiles/` from before the deploy survives the first start.
- Full Python suite green; `alembic heads` unchanged (no migration).
- Draft advisory exists; follow-up issue for O2 exists; #735 closed by the PR.
