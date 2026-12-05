# Trips addressed by a permanent id — Plan for #681

## Problem

A trip is found by its owner and its name. The API path, the screen URL, the
client's `ProjectRef`, device-stored state and the server's own background
jobs and caches all carry the name, so anything that held the name before a
rename loses the trip afterwards. #679 (PR #680) patched the one screen where
the rename is made. It cannot cover a rename made on another device or by a
co-owner, a dialog opened while a rename is in flight (review items R3-1 and
I1-1 of `docs/reviews/TRIP_RENAME_FOLLOW_PLAN.md`), browser history, or the
next feature that stores a name.

On the server the same flaw is silent: a stats or share-tile refresh queued
before a rename runs after it, looks the trip up by its old name, and finds
nothing. A route resolve job keeps `routejob.project_name`, which the rename
never updates.

## Current state

Facts as of 4125322b.

**Server**
- `DBProject` (`models/project_db.py:20`) has an integer primary key `id`,
  never returned by the API. Names are unique per owner
  (`uq_project_user_name`, `:28`).
- 65 routes take the name as `/api/projects/{name}/…` with an optional
  `?owner=` (`OwnerParam`, `api/project_access.py:35`), in 11 files:
  `projects.py` 15, `activities.py` 12, `project_shares.py` 7, `video.py` 7,
  `members.py` 6, `segments.py` 5, `poster.py` 4, `project_items.py` 3,
  `project_transfer.py` 3, `photo_upgrade.py` 2, `strava.py` 1.
- Other routes take the name in a body or a query:
  - **Body `project_name` + `?owner`:** `POST /api/memories/`,
    `/api/journal/`, `/api/people/`, `/api/groups/`, `/api/encounters/`.
  - **Query `name`:** the three `/api/geo/project*` routes (`geo.py:683, 1170,
    1217`).
  - **Query `project_name`:** `GET /api/polarsteps/trips/{trip_id}/steps`.
  - **Query `project` + `owner`:** `GET /api/strava/activities`.
  - **Body `project` + `owner`:** `PUT /api/activities/{id}` and
    `/elevation-gain`, where they serve as the compare-and-swap scope.
- `resolve_project(sess, caller_id, name, owner_id, min_role)`
  (`api/project_access.py:98`) is the one resolver, with 76 call sites.
  `assert_project_access(project_id)` (`:149`) is already keyed by id.
- The repo layer looks trips up by `(user, name)`:
  - `_get_project_row` (`src/project/repo_core.py:192`) is behind
    `get_project` (27 calls), `save_project` (5), `project_id_for`,
    `project_exists`, `delete_project`, `compute_and_cache_stats` and
    `save_project_with_retry` (`repo_retry.py:43`, 7 calls).
  - `save_project` creates a new row when the name finds none (`:324`).
  - `get_project_by_id` exists.
- Keyed by `(owner, name)` beyond the routes:
  - **Payload caches** in `api/geo.py:62-247` (`_geo_cache`, `_geo_gen`,
    `_track_cache`), with `bust_geo_cache` (27 calls) and
    `bust_project_cache` (10).
  - **The Redis generation key** `traxjourney:geo:gen:{uid}:{name}`
    (`geo.py:184`).
  - **RQ payloads** of `_refresh_stats_background` and `_refresh_share_tiles`
    (`api/project_shared.py:208-277`) and `_resolve_route_job`
    (`api/segments.py:171-195`, `src/jobs/route_jobs.py:107-519`).
  - **In-process BackgroundTasks:** `_enrich_activities_background`,
    `_refresh_activity_job`, `warm_geo_cache` and `warm_meta_cache`
    (`activities.py:283, 400, 525, 1626`).
  - **The share geo cache**, which reuses the owner's name keys
    (`api/share.py:494`).
  - **`DBRouteJob.project_name`** (`models/project_db.py:733`), next to its
    `project_id`.
- Keyed by `project.id` or by a token already:
  - poster, video and photo-upgrade jobs;
  - members and invites;
  - sync meta, share visits, memory and journal rows;
  - file storage paths.
- Random public id precedent: `DBMemory.public_id`, which uses
  `default_factory=lambda: uuid.uuid4().hex`, unique and indexed. It was added
  by migrations `a7b8c9d0e1f2` (add nullable, backfill in Python, unique
  index) and `b8c9d0e1f2a3` (NOT NULL through `batch_alter_table`). A new
  `DBProject` field must be listed in `_PROJECT_SERIALIZED_FIELDS` or
  `_PROJECT_INFRA_FIELDS` (`project_db.py:89-118`), or startup fails.
- `GET /api/projects/` entries are `{name, filename, owner_id, owner_name,
  role}`. Create returns `{name, filename}`, rename `{name, trip_start}`,
  import `{name, outcome}`, invite accept `{name, owner_id}`.
- `tests/`: 97 files call `/api/projects/…`, building the URLs inline. There
  is no shared URL helper. `tests/test_project_cache_invalidation.py` walks the
  router table for `/{name}` routes.
- `delete_memories.py` (repo root) calls the name routes. `web_client/` is the
  Flutter web build, not a separate client.

**Client** (`flutter_client/lib/src/`)
- `ProjectRef{name, ownerId, role}` (`core/project_ref.dart`) is used in 36
  lib files and 121 test files.
  - `path()` / `withOwner()` build almost every API URL.
  - `routeParams` builds `{project, owner}`.
  - `==` compares name, owner and role, so several places compare name and
    owner by hand.
  - The trip list stays raw maps, read through the `ProjectListEntry`
    extension (`:133`).
- URLs that bypass `path()`:
  - `projects_service.dart:21,25`, which do not even encode the name;
  - `projects_notifier.dart:92`;
  - the geo `?name=` queries in `project_service.dart:250-361`;
  - Polarsteps `?project_name=` / body `project_name`
    (`polarsteps_import_notifier.dart:126, 337`);
  - Strava `project` + `owner` (`strava_import_notifier.dart:169`);
  - sync import body `project_name` (`sync_import_notifier.dart:182`);
  - the people, encounter, group, journal and memory bodies (the
    `project_*_crud_mixin.dart` files);
  - the activity CAS bodies in `crypto/encryption_migration.dart:569, 645,
    884, 900`.
- Routes `/app`, `/view`, `/strava-import`, `/polarsteps-import`,
  `/photo-upgrade`, `/stats` and `/project-settings` read `project` + `owner`
  (`core/app_router.dart:241-316`).
- Code that writes `?project=`:
  - `viewport_sync.dart:32`;
  - `app_screen.dart` `_route()` and the mode toggle;
  - `view_screen.dart:389, 469`;
  - `projects_screen.dart:80` (after create, with the typed name), `:363`
    (after import) and `:482` (tile tap);
  - `join_trip_screen.dart:103-111`;
  - `trip_picker_screen.dart:103`;
  - `last_opened_project.dart:74`.
- Device state keyed by name:
  - `last_opened_project_<uid>` (a `ProjectRef` JSON);
  - `video_job_pending` and `poster_job_pending` (`{name, ownerId, role,
    jobId}`);
  - `project_ui_state_<self>:<owner>:<name>` (`project_notifier.dart:983`);
  - the trip data cache key `<uid>:<owner>:<name>`
    (`project_data_cache.dart:180`, sqflite table `project_cache`,
    `project_cache_store_native.dart:22`, `version: 1`);
  - the in-flight dedup keys in `project_service.dart:89-354`;
  - the encryption memo (`encryption_migration.dart:630`).
- Code that exists to survive a rename:
  - #679 (`project_notifier.dart` `_pendingRename`, `pendingRenameFrom`,
    `takeRename`, `_sameTrip` and `_logRenamedUnder`; `app_screen.dart`
    `didUpdateWidget` retarget, `_followRename` and the build hook;
    `retarget` in `video_status_card.dart` and `poster_status_card.dart`);
  - #111 (`core/stale_shared_ref.dart` and its 404 hooks at
    `app_screen.dart:271` and `view_screen.dart:306`).
- `_applyDetails` (`project_notifier.dart:4066`) adopts the server's name into
  `ref`.

## Decisions

- **D1 — A new random public id per trip: `project.public_id`,
  `uuid.uuid4().hex`, unique, indexed, NOT NULL, backfilled for existing
  trips.** On the wire it is always called `trip_id`.
  *Owner decision.* It rules out the integer primary key, which counts the
  trips and invites enumeration. The `memory.public_id` precedent is followed
  exactly.
- **D2 — The id replaces the name and the owner in every route, body and
  query; the name-based routes are removed, not kept beside it.**
  - `/api/projects/{name}/…?owner=` becomes `/api/projects/{trip_id}/…`, and
    `?owner=` disappears everywhere. The id names one trip across all owners.
  - *Owner decision.* It rules out parallel `by-id` routes.
- **D3 — No backwards compatibility.**
  - Old store builds stop working against the new server until updated.
  - Device state stored by name is dropped, not migrated: last-opened trip,
    pending video and poster jobs, per-trip UI state and the trip data cache.
    The owner reopens the trip from the list.
  - *Owner decision.*
- **D4 — Screen URLs carry the id only:
  `/app?trip=<trip_id>`, `/view?trip=<trip_id>`, and the same for the sub-routes.**
  - There is no name in the URL; it would go stale on the next rename.
  - *Owner decision.*
- **D5 — An old-style `?project=<name>` URL lands on the trip list with "This
  link is out of date. Open the trip from your list."**
  - The server does no name-to-id resolution.
  - *Owner decision.*
- **D6 — One resolver: `resolve_trip(sess, caller_id, trip_id, *,
  min_role="viewer") -> DBProject`.**
  - It looks up `public_id`. The caller must be the owner or hold a
    `projectmember` row with at least `min_role`.
  - Unknown id, malformed id and no access all give `404 Project not found`;
    a role too low gives 403. These are today's semantics.
  - It rules out keeping `resolve_project(name, owner)` alive behind the new
    routes.
- **D7 — Inside the server, after the route has resolved the row, a trip is
  `project.id`.**
  - That covers repo functions, payload caches, the Redis generation key, RQ
    and BackgroundTasks payloads, and the route job.
  - `routejob.project_name` is dropped.
  - `save_project` never creates a row; creating stays explicit.
  - The public id stays a wire concept.
  - It rules out converting only the routes. Name-keyed jobs would keep losing
    the trip after a rename, which is the bug this plan removes.
- **D8 — Names stay unique per owner.**
  - `uq_project_user_name` stays, as a product rule (two trips with one name
    in a list is confusing), and import's `on_conflict` keeps resolving by name.
  - It rules out dropping the index now. That is a separate product question.
- **D9 — `ProjectRef` becomes `{id, name, ownerId, role}`, and `==` compares
  the id only.**
  - `path()` builds `/api/projects/<id>` with no owner.
  - `routeParams` is `{trip: id}`.
  - `name` is display text. `ownerId` and `role` stay as information: own vs.
    shared, permissions.
  - Hand-written name and owner comparisons become `a.id == b.id`.
  - A place that needs to notice a role change compares the role explicitly.
  - It rules out keeping the name in equality.
- **D9b — A ref built from a URL does not know its owner or role until the
  server says (review R1-1).**
  - The URL carries only the id (D4), so a `ProjectRef` built from it has the
    owner and role **unknown**. Unknown is distinguishable from "own trip".
  - `resolveRoleFor`, which guessed "owner" whenever the URL had no owner, is
    deleted.
  - While the owner is unknown, every permission getter (`isOwn`, `isOwner`,
    `canEditContent`, `canManageTrip`) answers the least-privileged value.
  - Nothing decides encryption from an unknown owner. The import paths
    (Polarsteps, sync) take ownership from the server: either from a ref whose
    owner is known, or from the trip's `/meta` fetched before importing.
  - The owner and role become known from the trip list, invite accept, or the
    `owner_id` and `caller_role` in the `/meta` and `/{trip_id}` bodies (D14).
  - It rules out putting the owner back into the URL. A URL is
    client-supplied, and ownership decides which key encrypts a memory.
- **D14 — The `/meta` and `/{trip_id}` bodies gain `owner_id`, beside
  `caller_role` (review R1-1).** This is additive.
- **D10 — The rename-survival code is removed.**
  - That covers #679's record, follow and retarget, and #111's
    `stale_shared_ref`.
  - A rename becomes the PUT plus `ref = ref.copyWith(name:)`.
  - It rules out keeping them "just in case". With an id nothing needs to
    follow, and dead code here would keep deferred review items alive.
- **D11 — Any trip load that 404s, own or shared, goes to the trip list with
  "This trip is no longer available."**
  - The trip was deleted or access was removed; renames no longer cause
    404s.
  - It replaces #111's shared-only recovery, and the own-trip dead-end error
    state (`view_screen.dart:352`).
- **D12 — Create, import and invite-accept answer with `trip_id`, and the
  client navigates by it.**
  - It fixes `projects_screen.dart:80`, which navigates by the typed name.
- **D13 — Server and clients ship in one release.**
  - The web client is in the same image.
  - Android and iOS store builds are released with it. Until a phone updates,
    its app fails to load trips (D3).

## Review envelope

REVIEW.md defaults apply, with one change.

- **E5 is suspended for this change by owner decision (D3).** Installed store
  builds from before it are expected to break until updated. A finding that
  only holds for an old client calling the new server, or for device state
  stored by an old build, is outside the envelope (D1).
- **The `trip_id` is an identifier, not a capability.** Knowing a trip's id
  grants nothing: every route still checks ownership or membership (D6). Public
  access stays with the share tokens. A finding that treats a leaked trip id as
  a breach is outside the envelope, unless it shows a route that skips the
  check.
- **RQ jobs queued before the deploy** carry the old name-based payloads. They
  fail once and are not retried.
  - Stats and share tiles are recomputed by the next change to the trip.
  - Route resolves are re-queued from their `routejob` rows by the startup
    sweep, which this plan keys by `project_id`.
  - This is accepted. A finding about one failed job per trip at deploy is
    outside the envelope.

## Boundaries crossed

- **API contract (F4), breaking.** Every trip route, body and query changes as
  listed in Conventions. Old clients are not supported (D3, E5 suspended).
- **Schema (F4).**
  - Add `project.public_id`: unique, NOT NULL, backfilled by the migration with
    `uuid4().hex` per existing trip.
  - Drop `routejob.project_name`.
  - Both are Alembic migrations, and SQLite needs `batch_alter_table`.
  - Downgrades drop the new column and restore `project_name` from
    `project.name` through `project_id`.
- **Stored data on devices.** The old keys are dropped, not migrated (D3):
  - `last_opened_project_<uid>` without an `id` is ignored and deleted;
  - `video_job_pending` and `poster_job_pending` without an `id` are ignored
    and deleted;
  - `project_ui_state_*` keys move to `<self>:<trip_id>`, and old keys are left
    to rot, since they are small;
  - the sqflite trip cache goes to `version: 2`, and the upgrade drops and
    recreates the table.
- **Export formats: none.** `.traxj`, ZIP and GPX exports do not carry the
  public id. An import creates a new trip with a new id. `public_id` goes in
  `_PROJECT_INFRA_FIELDS`, not the serialized fields.
- **Share payloads: none.** Public share responses do not carry the trip id.

## Conventions

Binding on every unit. This is the wire contract the server and client units
build against independently.

- **Path parameter:** `{trip_id}` replaces `{name}` in every
  `/api/projects/{name}/…` route. The rest of each path is unchanged, e.g.
  `/api/projects/{trip_id}/video/plan`. The type is `str`. Any string that does
  not match a trip the caller can reach is a 404.
- **`?owner=` is removed from every route.** `OwnerParam` is deleted at the
  end.
- **Bodies and queries:**
  - `project_name` (+ `owner`) becomes `trip_id` in the bodies of
    `POST /api/memories/`, `/api/journal/`, `/api/people/`, `/api/groups/`
    and `/api/encounters/`, and in sync import.
  - The geo `?name=` query becomes `?trip_id=`.
  - On `GET /api/polarsteps/trips/{trip_id}/steps`, the path `trip_id` is the
    Polarsteps trip and stays as it is. Its `?project_name=` query becomes
    `?for_trip=<our trip_id>`, as a plain FastAPI argument named `for_trip`.
    It is not `trip_id`, because that name is taken by the path (review
    R1-2). The Polarsteps import body `project_name` becomes `trip_id`.
  - Strava `?project=&owner=` becomes `?trip_id=`.
  - The activity CAS body `project` (+ `owner`) becomes `trip_id`.
- **Responses:**
  - `GET /api/projects/` entries become `{trip_id, name, filename, owner_id,
    owner_name, role}`.
  - `POST /api/projects/` returns `{trip_id, name, filename}`.
  - Import returns `{trip_id, name, outcome}`.
  - `PUT /api/projects/{trip_id}` (rename) returns `{trip_id, name,
    trip_start}`.
  - Invite accept returns `{trip_id, name, owner_id}`.
  - Invite previews keep `project_name` for display.
  - The `/meta` and `/{trip_id}` bodies gain `owner_id` (D14). Nothing else
    in them changes.
- **Screen routes:** `?trip=<trip_id>` replaces `?project=` and `?owner=` on
  `/app`, `/view`, `/strava-import`, `/polarsteps-import`, `/photo-upgrade`,
  `/stats` and `/project-settings`. Camera params are unchanged.
- **Server internals** never pass a trip name to locate a trip, after
  `resolve_trip`. Names appear only as display text: emails, export file
  names, logs.
- **Tests** build trip URLs from the `trip_id` a fixture created, never from a
  name literal. A server test module that creates trips gets a small local
  helper, `_trip_id(client, name)` or similar. There is no new shared fixture
  file unless a unit's Scope lists it.

## Open decisions

- **Store release timing (D13).** When the Android and iOS builds carrying
  this go to review, so that the window in which phones fail is short. It
  affects only the owner's release steps, and must be decided before the
  deploy, not before delivery.
- **Should `uq_project_user_name` go (D8)?** This is a product question, not
  needed for this plan. Revisit if users ask for two trips with one name.

## Execution units

Server units (U1, U3, U6, U7) and client units (U2, U4, U5) build against the
contract in Conventions and do not wait for each other. Server units run their
pytest; client units run `flutter analyze` and `flutter test` in the test
container.

### Wave 1

#### U1 — Trip public id, resolver and id-bearing responses (server)
- **Goal:** Every trip has a permanent `public_id`, a resolver finds trips by
  it, and the responses that hand out trips carry `trip_id`.
- **Scope:**
  - `models/project_db.py`
  - one new migration in `alembic/versions/`
  - `api/project_access.py`
  - `api/projects.py`: list, create and rename responses only
  - `api/project_transfer.py`: import responses only
  - `api/members.py`: invite-accept response only
  - `api/project_shared.py`: `build_meta_payload` and
    `build_details_payload` only (D14)
  - `src/project/repo_core.py`: list entries only
  - new `tests/test_trip_public_id.py`
- **Context:** Follow `memory.public_id`: `models/project_db.py:440`,
  `alembic/versions/a7b8c9d0e1f2_add_public_id_to_memory.py` and
  `b8c9d0e1f2a3_set_memory_public_id_not_null.py`. Fold both steps into one
  migration if `batch_alter_table` allows it. Also read `resolve_project`
  (`api/project_access.py:98`), and `_PROJECT_INFRA_FIELDS`
  (`project_db.py:89-118`).
- **Do:**
  1. Add `public_id: str` (default factory `uuid.uuid4().hex`, unique,
     indexed) to `DBProject`, and list it in `_PROJECT_INFRA_FIELDS`.
  2. Write the migration:
     - add the column nullable;
     - backfill each row with `uuid4().hex`;
     - make it NOT NULL with a unique index;
     - in the downgrade, drop it.
  3. Add `resolve_trip(sess, caller_id, trip_id, *, min_role="viewer")` beside
     `resolve_project`, with D6's semantics. Do not change
     `resolve_project`'s callers.
  4. Add `trip_id` to the list entries, the create, rename and import
     responses, and the invite-accept response, as in Conventions. Add
     `owner_id` to the `/meta` and `/{name}` bodies (D14). This is additive:
     no field is removed.
- **Acceptance:**
  - `tests/test_trip_public_id.py`:
    - a created trip has a 32-hex `public_id`;
    - two trips get different ids;
    - a rename keeps the id;
    - the migration backfills existing rows (upgrade on a DB holding trips
      without ids);
    - `resolve_trip` returns the trip for its owner and for a member, 404 for
      a stranger, for an unknown id and for a malformed id, and 403 for a role
      below `min_role`;
    - the list, create, rename, import and accept responses carry `trip_id`;
    - `/meta` and `/{name}` carry the owner's `owner_id` for the owner and
      for a member.
  - `uv run python -m pytest` is green, with the command from
    `.github/workflows/test.yml`.
  - `alembic heads` shows one head.
- **Out of scope:** converting any route, internal cache or job, and removing
  `resolve_project` or `OwnerParam`.
- **Latitude:** local design.
- **Escalate if:**
  - the backfill cannot be written as one migration on SQLite;
  - a file outside Scope is needed (X3).
- **Depends on:** —

#### U2 — Client: ProjectRef by id, routes and navigation (client)
- **Goal:** The client addresses trips by `trip_id` everywhere `ProjectRef.path()`
  and the screen routes are used, and old `?project=` URLs land on the list.
- **Scope:**
  - `flutter_client/lib/src/core/` files: `project_ref.dart`,
    `app_router.dart`, `last_opened_project.dart`; `stale_shared_ref.dart`
    (deleted)
  - `flutter_client/lib/src/projects/` files:
    - `viewport_sync.dart`
    - `projects_service.dart`, `projects_notifier.dart`, `projects_screen.dart`
    - `trip_picker_screen.dart`
    - `app_screen.dart` and `view_screen.dart`: constructor params, URL
      writers, 404 handling and `resolveRoleFor` uses only
    - `project_stats_screen.dart`: constructor params and its
      `resolveRoleFor` use
    - `project_settings_screen.dart`: constructor params only
    - `strava_import_screen.dart`, `polarsteps_import_screen.dart`:
      constructor params and the post-import reload only
  - `flutter_client/lib/src/photos/album_upgrade_screen.dart`: constructor
    params and the post-import reload only
  - the join-trip screen
  - every test file that only needs its `ProjectRef(...)` construction, its
    mocked `/api/projects/<name>` URL or its `?project=` route string
    changed
- **Context:**
  - Read Conventions.
  - `project_ref.dart`, `app_router.dart:60-320`, `viewport_sync.dart`,
    `stale_shared_ref.dart` and its hooks (`app_screen.dart:271`,
    `view_screen.dart:306`), and `last_opened_project.dart`.
  - The example to follow for a redirect with a message is how
    `recoverFromStaleSharedRef` clears and routes to `/projects` with a
    snackbar (`stale_shared_ref.dart:40-69`).
- **Do:**
  1. `ProjectRef`:
     - add a required `id`;
     - `path()` builds `/api/projects/${encodeComponent(id)}$suffix` with no
       owner;
     - delete `withOwner`, or keep it only where a non-trip route still needs
       it;
     - `routeParams` is `{'trip': id}`;
     - `==` and `hashCode` use the id;
     - `toJson`/`fromJson` carry `id`, and `fromJson` returns null without
       one;
     - `ProjectListEntry.ref` reads `trip_id`;
     - D9b: a ref built from a URL has the owner and role unknown, distinct
       from "own"; the permission getters answer least-privileged while
       unknown; the callers of `resolveRoleFor` in Scope stop using it and use
       the known ref or wait for the load. The method itself stays until U4
       removes its last two callers, the import notifiers (review R2-1).
     - Post-import reloads (reviews R2-3, R3-3): `app_screen.dart:752` (after
       the sync-import dialog), `app_screen.dart:774`,
       `polarsteps_import_screen.dart:57`, `strava_import_screen.dart:122` and
       `album_upgrade_screen.dart:51-65` call `load()` with the notifier's
       `ref` when it holds the same trip id, and with the widget's URL-built
       ref otherwise. A known owner and role are then not reset to unknown.
  2. Router:
     - every listed route reads `trip` and passes a trip id to its screen;
     - a URL with `project` and no `trip` redirects to `/projects` with D5's
       message.
  3. URL writers (`viewportSyncPath`, `_route()`, the mode toggle,
     `projects_screen`, `trip_picker_screen`, join, `last_opened_project`)
     write `trip=<id>`.
     - Create, import and join navigate by the returned `trip_id` (D12).
  4. `projects_service` and `projects_notifier` use the id for get and delete
     (fixing the unencoded name).
  5. Last-opened:
     - a stored value without an `id` is ignored and deleted (D3);
     - the root redirect goes to `/view?trip=<id>`.
  6. Delete `stale_shared_ref.dart`. Any 404 on a trip load, own or shared,
     goes to `/projects` with D11's message and clears last-opened.
  7. Update the tests in Scope mechanically. Add tests for:
     - `ProjectRef` equality by id, `fromJson` without id, and `path()`;
     - a URL-built ref is not "own" and grants no edit or manage permission
       until its owner and role are known;
     - the old-URL redirect and its message;
     - last-opened dropping an id-less value;
     - create navigating by the returned id;
     - the D11 404 redirect for an own trip and a shared trip;
     - after an import on an own trip, the reload keeps the owner's role:
       `canManageTrip` stays true throughout (R2-3).
- **Acceptance:**
  - `flutter analyze` is clean, and `flutter test` is green in the container.
  - The new tests pass: `test/core/project_ref_test.dart`,
    `test/core/app_router_redirect_test.dart` (old URL),
    `test/core/last_opened_project_test.dart`, and a projects-screen create
    test.
  - `grep -rn "'project':\|?project=" flutter_client/lib
    --exclude=encryption_migration.dart` finds nothing, except in the D5
    redirect. The activity CAS bodies in `encryption_migration.dart` are
    U4's (review R4-1).
- **Out of scope:**
  - request bodies and queries that carry the name: U4;
  - device keys, caches, status cards and the #679 code: U5.
- **Latitude:** local design.
- **Escalate if:**
  - a lib file outside Scope must change for the build to compile, other than
    a one-line `ProjectRef(...)` construction;
  - a test outside Scope fails for a reason other than a name-based URL or
    construction.
- **Depends on:** —

### Wave 2

#### U3 — Server internals keyed by project id (server)
- **Goal:** After a route resolves the trip, nothing inside the server locates
  it by name again.
- **Scope:**
  - `api/geo.py`: caches, Redis key, bust helpers
  - `api/project_shared.py`
  - `api/share.py`: geo cache keys only
  - `src/project/repo_core.py`, `src/project/repo_retry.py`,
    `src/project/repo_transfer.py`
  - `src/jobs/route_jobs.py`
  - `models/project_db.py`: `DBRouteJob` only
  - one new migration
  - the call sites of the changed helpers in `api/*.py`: argument changes
    only, not the route signatures
  - the tests of those helpers
- **Context:**
  - Current state, "Keyed by `(owner, name)` beyond the routes".
  - `get_project_by_id` (`repo_core.py`) is the example for by-id repo
    functions.
  - `assert_project_access(project_id)` is the example for id-keyed access
    inside a job.
- **Do:**
  1. Repo:
     - `get_project`, `save_project`, `save_project_with_retry`,
       `compute_and_cache_stats` and `delete_project` take `project_id`;
     - `project_exists` stays a per-owner name check (D8): its five callers
       (create, rename, three import paths) ask "is this name taken?".
       Rename it `name_taken(sess, owner_id, name)` (review R1-4);
     - `save_project` updates the row by id and never inserts (D7);
     - creating stays in the create and import paths.
  2. Key the payload caches, `_geo_gen`, `_track_cache`, the coalescing keys
     and the Redis generation key by `project.id`.
  3. RQ and BackgroundTasks payloads carry `project_id`.
     `_refresh_share_tiles_once` queries by id.
  4. Route jobs run by `project_id`. The migration drops
     `routejob.project_name`; its downgrade restores it from `project.name`.
  5. In `api/project_shared.py`, delete the uncalled name-based
     `_get_project_row` wrapper and its `resolve_project` import (review
     R2-2).
  6. Add a test: a stats refresh and a route resolve queued before a rename
     complete against the renamed trip.
  7. Review U1R1-1, the complete fix: the repo's create and import functions
     (`create_project`, and `import_project` / `replace_project` in
     `repo_transfer.py`) return the written row's `public_id`. The create
     route (`api/projects.py`) and the import routes
     (`api/project_transfer.py`) use it, instead of re-reading the trip by
     name after the commit. Add a test that a trip renamed right after its
     create or import commits still gets its `trip_id` in the response.
- **Acceptance:**
  - `uv run python -m pytest` is green.
  - The new rename-then-job tests pass.
  - `alembic heads` shows one head.
  - `grep -rn "project_name" src/jobs/route_jobs.py` finds nothing.
- **Out of scope:** route paths and parameters, which are U6.
- **Latitude:** local design.
- **Escalate if:**
  - a cache key change crosses into E2EE code;
  - a route handler would need more than an argument change;
  - a file outside Scope is needed (X3).
- **Depends on:** U1.

#### U4 — Client: trip id in request bodies and queries (client)
- **Goal:** Every client request that names a trip in a body or a query sends
  `trip_id`.
- **Scope:**
  - `flutter_client/lib/src/projects/` files:
    - `project_service.dart`: geo queries and in-flight dedup keys
    - `project_people_crud_mixin.dart`, `project_journal_crud_mixin.dart`,
      `project_memory_crud_mixin.dart`
    - `polarsteps_import_notifier.dart`, `strava_import_notifier.dart`,
      `sync_import_notifier.dart`
  - `flutter_client/lib/src/crypto/encryption_migration.dart`
  - `flutter_client/lib/src/core/project_ref.dart`: deleting `resolveRoleFor`
    only (review R2-1)
  - their tests
- **Context:** Conventions; the client current-state list of URLs that bypass
  `path()`. Follow how `ref.path()` is already used in the same files.
- **Do:**
  1. Replace each body and query field as in Conventions. Drop the `owner`
     companions.
  2. Key the dedup keys and the encryption memo by trip id.
  3. D9b, for the Polarsteps and sync import notifiers: ownership comes from
     the server. Use the ref when its owner is known; otherwise fetch the
     trip's `/meta` and use its `owner_id` before encrypting anything. If
     that fails, the import fails; it never falls back to "owner". Then delete
     `ProjectRef.resolveRoleFor`, which has no callers left (review R2-1).
  4. Update the tests and add one per changed request asserting the new field.
     Add a test: a companion imports into an encrypted owner's trip opened
     from a URL, and sends exactly what it sends today when the URL carries
     the owner, never an envelope under its own key.
- **Acceptance:**
  - `flutter analyze` is clean, and `flutter test` is green.
  - `grep -rn "resolveRoleFor" flutter_client/lib` finds no code use. A
    comment in `project_notifier.dart` (U5's file, reworded by U5) does not
    count (review R3-2).
  - `grep -rn "project_name\|'project':\|name=\${" ` over the Scope files finds
    nothing trip-related.
- **Out of scope:** the files in U2 and U5.
- **Latitude:** none.
- **Escalate if:**
  - a request's server contract in Conventions is unclear;
  - a file outside Scope is needed (X3).
- **Depends on:** U2.

#### U5 — Client: device state by id, rename-survival code removed (client)
- **Goal:** Device-stored trip state is keyed by trip id, and a rename is just
  a name change.
- **Scope:**
  - `flutter_client/lib/src/projects/` files:
    - `project_notifier.dart`
    - `project_data_cache.dart`, `project_cache_store_native.dart`, and its
      web twin if it exists
    - `video_status_card.dart`, `poster_status_card.dart`
    - `app_screen.dart`: the #679 code only
    - `project_segment_crud_mixin.dart`: `_sameTrip`
    - `incoming_gpx.dart`
    - `travel_companions_section.dart`
  - their tests, including the deletion of `test/app_screen_rename_test.dart`
    and the rename-record parts of `test/project_notifier_rename_test.dart`
- **Context:**
  - D3, D9, D10 and the Boundaries' device list.
  - The #679 code to remove is listed in Current state.
  - The example for a schema bump that drops old rows is any `onUpgrade` in
    the sqflite stores. If there is none, follow `openDatabase`'s documented
    `onUpgrade`.
- **Do:**
  1. `renameProject`:
     - PUT to `ref.path()` with `{new_name}`;
     - on success `ref = ref.copyWith(name: newName)` and notify;
     - remove `_pendingRename`, `_lastRename`, `pendingRenameFrom`,
       `takeRename`, `_sameTrip` and `_logRenamedUnder` and their calls.
  2. Remove `AppScreen`'s `_followRename`, its build hook, and the
     `didUpdateWidget` retarget, plus the `retarget` methods on both status
     cards.
  3. Change the keys:
     - per-trip UI state becomes `project_ui_state_<self>:<trip_id>`;
     - the data cache key becomes `<uid>:<trip_id>`, with the store at
       `version: 2` and the upgrade dropping and recreating the table;
     - the pending video and poster prefs store `id`, and an id-less value is
       deleted on read.
  4. Hand-written name and owner comparisons become id comparisons (D9).
  5. `load()` and `_applyDetails` adopt `owner_id` and `caller_role` from the
     body into `ref` (D9b, D14), so a URL-built ref becomes known. Reword the
     comment above that adoption (`project_notifier.dart:1383`), which names
     the `resolveRoleFor()` placeholder U4 deletes (review R3-2).
- **Acceptance:**
  - `flutter analyze` is clean, and `flutter test` is green.
  - A new `test/project_notifier_rename_test.dart` (replacing the #679 one)
    passes:
    - after a rename every request still goes to the same
      `/api/projects/<id>/…`;
    - a check that captured the ref before the rename is not refused.
  - Pending job tests pass: an id-less stored value is dropped, and a stored
    id resumes.
  - The cache store upgrade test passes: a v1 database opens empty at v2.
  - `grep -rn "pendingRenameFrom\|takeRename\|retarget" flutter_client/lib`
    finds nothing.
- **Out of scope:** the files in U2 and U4.
- **Latitude:** local design.
- **Escalate if:**
  - removing the #679 code changes behaviour beyond renames;
  - a file outside Scope is needed (X3).
- **Depends on:** U2.

### Wave 3

#### U6 — Every trip route by id (server)
- **Goal:** Every route that names a trip takes the `trip_id` as in
  Conventions, and every server test reaches trips by id.
- **Why one unit:** the route modules can't be split across parallel units.
  Many test files call routes from several modules (`test_activity_ownership`,
  `test_activity_refresh_async`, `test_import_replace`,
  `test_request_value_rules`, `test_project_items_delete_rows`,
  `test_trip_activity_rows`, the GPX and elevation tests), so no split leaves
  each unit green and file-disjoint (review R1-3). The work is mechanical:
  swap the resolver and its parameters.
- **Scope:**
  - routes and parameters only:
    - `api/projects.py`, `api/project_items.py`, `api/project_shares.py`,
      `api/project_transfer.py`
    - `api/activities.py` (including the activity CAS `trip_id` body field),
      `api/segments.py`
    - `api/video.py`, `api/poster.py`, `api/photo_upgrade.py`,
      `api/members.py`
    - `api/memories.py`, `api/journal.py`, `api/people.py`, `api/groups.py`,
      `api/encounters.py`
    - `api/polarsteps.py`, `api/strava.py`
    - `api/geo.py`: its three routes only
  - the route lists in the module docstrings of the files above
  - `api/middleware.py`: the `DEBUG_ROUTE_TEMPLATES` entry for poster polling
    only (review R4-2)
  - `docs/METRICS.md` and `docs/LOGGING.md`: their `/api/projects/{name}`
    examples only
  - every test file under `tests/` that builds a trip URL, body or query, or
    asserts a `/api/projects/{name}` route template
    (`test_metrics_endpoint.py`, `test_request_context.py`)
- **Context:**
  - Conventions;
  - `resolve_trip` (U1);
  - `api/video.py`'s `_load` wrapper, as the example of a thin module-local
    wrapper.
- **Do:**
  1. Convert each route from `resolve_project(name, owner)` to
     `resolve_trip(trip_id)`, and change its path, body and query as in
     Conventions.
  2. Convert the module-local wrappers (`_get_project_id` in `groups.py` and
     `people.py`, `_load` in `video.py`) to take a trip id.
  3. Update the tests to build URLs from the `trip_id` their fixture created.
  4. Polarsteps (R1-2 guard): add `_log.warning` in the
     `except HTTPException: proj = None` branch, with the user id and the
     `for_trip` value.
  5. `api/middleware.py`: the poster-polling entry in `DEBUG_ROUTE_TEMPLATES`
     becomes `/api/projects/{trip_id}/poster/{job_id}`. Update the
     route-template assertions in `test_metrics_endpoint.py` and
     `test_request_context.py`, and the examples in `docs/METRICS.md` and
     `docs/LOGGING.md` (review R4-2).
  6. Update the route lists in the module docstrings of the converted files
     (review R4-3).
- **Acceptance:**
  - `uv run python -m pytest` is green.
  - Over the `api/` files in Scope, `grep -n "resolve_project\|OwnerParam"`
    finds nothing, and `grep -n "@router\..*{name}"` finds no route
    definition. Other `{name}` f-strings are not routes and stay, such as the
    name-taken 409 message (D8) and a validator's field name (review R4-3).
  - New test (R4-2): a poll of `/api/projects/<trip_id>/poster/<job_id>` is
    logged at DEBUG, not INFO.
  - New test, one per route module: a renamed trip still answers on its
    `trip_id`, and a stranger gets 404.
  - New test (R1-2 guard): import a Polarsteps step, then call
    `GET /api/polarsteps/trips/{ps_trip}/steps?for_trip=<trip_id>`; the step
    comes back `already_imported: true`.
- **Out of scope:**
  - deleting `resolve_project` or `OwnerParam`: U7;
  - any change beyond the resolver and its parameters.
- **Latitude:** none.
- **Escalate if:**
  - a route needs anything beyond swapping the resolver and its parameters;
  - a file outside Scope is needed (X3).
- **Depends on:** U1, U3.

### Wave 4

#### U7 — Remove name addressing and prove the rename (server)
- **Goal:** Nothing in the server can address a trip by name, and one test
  proves a rename loses nothing.
- **Scope:**
  - `api/project_access.py`
  - `src/project/repo_core.py`: the remaining name lookups
  - `tests/test_project_cache_invalidation.py`
  - `delete_memories.py`
  - new `tests/test_trip_rename_keeps_everything.py`
- **Context:** the output of U6. The cache-invalidation test walks routes by
  path pattern.
- **Do:**
  1. Delete `resolve_project`, `OwnerParam` and the name-based
     `_get_project_row` in `src/project/repo_core.py` (the `api/project_shared.py`
     one is gone in U3).
  2. Keep the per-owner name lookups that D8 needs (review R1-4):
     - `name_taken` for the create, rename and import name checks;
     - the import `on_conflict=replace` lookup of the trip to replace.
     Each is named for its use.
  3. Point `test_project_cache_invalidation.py` at `{trip_id}`.
  4. `delete_memories.py` takes a trip id.
  5. Add the end-to-end test. Create a trip as owner, add a member, and queue
     a stats refresh, then rename it as a co-owner. Then:
     - the owner and the member reach `/api/projects/<same id>` for `/meta`,
       `/stats`, `/video/plan`, `/export`, `/members`, a geo query and a
       memory create;
     - the queued refresh completes.
- **Acceptance:**
  - `uv run python -m pytest` is green, including the new test.
  - `grep -rn "resolve_project\|OwnerParam" api src` finds nothing.
- **Out of scope:** dropping `uq_project_user_name` (D8).
- **Latitude:** local design.
- **Escalate if:** a remaining name lookup serves something other than a
  name-taken check or import's `on_conflict`.
- **Depends on:** U6.

## Definition of done

- Every trip has a `public_id`, existing trips included, and the API calls it
  `trip_id`.
- No route, body or query addresses a trip by name or owner. `resolve_project`
  and `OwnerParam` no longer exist.
- Renaming a trip, from any device and by anyone allowed to, leaves every
  open screen, link, stored state and queued job on the same trip:
  - U7's server test proves it for the routes and queued jobs;
  - U5's client test proves it for the requests a screen makes after a rename.
- Screen URLs are `?trip=<id>`. An old `?project=` URL lands on the trip list
  with the out-of-date message.
- A trip that 404s, own or shared, lands on the trip list with "no longer
  available".
- The #679 rename-follow code and `stale_shared_ref.dart` are gone.
- `routejob.project_name` is gone, and server caches and job payloads are
  keyed by `project.id`.
- Device state from before the change is dropped cleanly: no crash, and the
  trip list shows.
- `alembic heads` shows one head. Pytest, `flutter analyze` and
  `flutter test` are green.
- Every commit a user would notice has a `Release-Note:` trailer. The release
  notes say that installed phone apps must be updated, and that the last-opened
  trip is forgotten once.
