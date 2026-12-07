# Re-sync a memory's photos from Polarsteps — Plan for #565

## Problem

A memory imported from Polarsteps cannot have its photos brought back in line
with its step. The import screen shows the step as "Already imported" and
offers nothing for it, and `POST /api/memories/` answers with the existing
memory untouched when it gets the same step id.

So when a memory's photos are incomplete (a download failed during the import)
or in the wrong order (an import from before #237), the owner's only remedy is
to delete the memory and import the step again. That loses the memory's
position in the trip, its comments and likes, and every photo added by hand.

The #237 repair script (`scripts/reorder_polarsteps_memory_photos.py`) flags
memories it cannot reorder, and `docs/RELEASING.md` has to tell the admin that
a flagged memory "stays as it is".

## Current state

- **Import** (`flutter_client/lib/src/projects/polarsteps_import_notifier.dart`,
  `_importStep`): creates the memory, then posts each of the step's photos to
  `POST /api/memories/{id}/photos/from-url` with `order` = the photo's index in
  the step. Each answers 202; the server downloads in a background task.
- **Placement** (`api/memories.py`, `_download_photo_from_url` →
  `_write_memory_photo`): the download's sha256 is compared with the hashes of
  the memory's photos (`api/photo_order.py`, `has_hash`). A match stores
  nothing (#566). Otherwise the photo is placed by rank (`place`).
- **State** (`photo_order_json`): `{"epoch", "ranks", "hashes", "sources"}`.
  `clear()` empties it and bumps the epoch, which makes downloads queued before
  it stale. `replace()` hands a photo's hash to its replacement, so an Immich
  upgrade (#33) still counts as the Polarsteps photo it replaced.
- **Photos from before #566 have no hash.** `_hash_unhashed_photos` and
  `fill_hashes` (used by `_adopt_and_refresh`) give each one the sha256 of its
  full-size file. A photo that is not HEIC is stored byte for byte
  (`src/utils/photo_store.py`, `prepare_photo`), so that hash equals the hash
  of a new download of the same photo.
- **Steps listing** (`api/polarsteps.py`, `polarsteps_trip_steps`): with
  `for_trip`, each step carries `already_imported`. It does not say which
  memory holds the step.
- **Deleting photos** (`api/memories.py`, `delete_memory`,
  `_delete_photo_files`): files are unlinked and the owner's storage counter
  follows (`unlink_and_record`).
- The issue's own sketch (clear the photos, bump the epoch, queue again)
  describes `_adopt_and_refresh` as it was. That path no longer clears
  anything.

## Decisions

**D1 — Two actions, both on the Polarsteps import screen** (owner decision
2026-12-07). A step shown as "Already imported" gets a menu with:

- **Re-sync photos**: adds the step's photos the memory lacks and puts the
  ones it has back in their Polarsteps order. Nothing is deleted.
- **Replace all photos…**: deletes every photo of the memory, then downloads
  the step's photos. Behind a confirmation that says hand-added and upgraded
  photos go too.

Rules out: an action on the memory itself (owner decision: the import screen
already holds the step and its photo links).

**D2 — Re-sync is the existing download path with one new flag.**
`PhotoFromUrlIn` gains `rerank: bool = False`. When a download's hash matches
a photo the memory already has and `rerank` is true and `order` is given, that
photo's rank is set to `order` and it is moved to the place that rank calls
for (new pure function `rerank` in `api/photo_order.py`). Its uuid, files,
hash and source are unchanged. Without `rerank`, a match stores nothing, as
today. Rules out a server-side re-sync job that fetches from Polarsteps
itself: the client already has the links, and the import already works this
way.

**D3 — A prepare call before the downloads.** New route
`POST /api/memories/{memory_id}/photos/resync` with body
`{"mode": "merge" | "replace"}`, answering `{"ok": true}`:

- `merge`: gives every listed photo without a hash the sha256 of its file
  (`_hash_unhashed_photos` + `fill_hashes`, in one compare-and-set under
  `photo_lock`), so photos from before #566 are recognised. Nothing else
  changes.
- `replace`: under `photo_lock`, empties the photo list, applies `clear()`
  (epoch bumped, so downloads still in flight are dropped), and deletes the
  files of the photos that were listed, with the storage counter following.
  Files on disk the list does not name are left alone: they belong to an
  upload waiting to be placed, which is still placed afterwards, or to a
  refused download, which removes its own files (R1-3). `delete_memory`'s
  sweep is right only because the memory row goes with it.

  Replace refuses, before deleting anything, when it can tell the photos
  would not come back:
  - the body's `photo_count` (how many photos the app is about to queue,
    required for `replace`) is 0: 409, "This step has no photos to
    download." (R1-1);
  - the trip owner's stored bytes are at or over their plan's storage limit:
    402 with the wording the upload routes use for a full quota. Downloads
    after the delete would be declined silently by the same check (R1-2).

The client calls it once, then queues the step's photos as the import does,
with `rerank: true` in merge mode.

**D4 — Only for a memory that carries a step id.** The route answers 409 for
a memory whose `polarsteps_step_id` is NULL. Such a memory (imported before
step ids existed) is not covered: the app shows its step as "Already
imported" and never sends it, so nothing gives it a step id today. Deferred
(R1-5): revisit when someone needs to re-sync one, or when the #237 script
flags memories without a step id.

**D5 — Who may.** `merge`: whoever may import into the trip (editor, the
`_get_owned_memory` default). `replace`: the trip's owner only (403
otherwise), because it deletes photos other people may have added. The app
shows "Replace all photos…" to the owner only.

**D6 — The steps listing names the memory.** With `for_trip`, a step matched
by step id also carries `memory_id`. A step matched only by name+date carries
none, and the app offers it no menu (D4).

**D7 — What re-sync does not promise.**

- Photos added by hand keep no rank and stay after the ranked ones.
- A photo upgraded from Immich *before it ever had a hash* is hashed as the
  upgrade, not as the Polarsteps original, so a re-sync adds the original
  beside it. The user removes whichever they do not want. Photos upgraded
  after #566 are unaffected (`replace()` carries the hash).
- Downloads run in the background and report nothing back. The app says how
  many photos were queued, as the import does.
- If Polarsteps cannot serve a photo after "Replace all", that photo is gone.
  The same holds for a photo our side declines after the delete (over 25 MB,
  refused by `safe_fetch`, or the quota filling up meanwhile), and for the
  app losing its connection between the prepare call and the queue posts,
  after which the action can simply be run again. The confirmation says the
  photos are deleted first and then downloaded again from Polarsteps.
- Re-sync recognises a photo only when Polarsteps serves the same bytes as
  at import. Where it now serves different files (the #237 script's "no
  photo matched" and "only N/M matched" flags), re-sync would add the step's
  photos beside the old copies. Those memories are for "Replace all
  photos…" (R1-4).

**D8 — No change to stored data shape.** `photo_order_json` keeps its four
keys; `rerank` only changes a rank and the list order.

## Review envelope

REVIEW.md defaults apply, with these additions:

- **Untrusted input (E2).** The photo URLs come from the client, as today, and
  are fetched through `src/utils/safe_fetch`. `rerank` and `mode` are client
  input.
- **Concurrency.** A step's downloads land concurrently and each placement or
  re-rank is a compare-and-set (`api/photo_write.py`, `mutate_photos`) under
  `photo_lock`. A `replace` while downloads from an earlier run are in flight
  is covered by the epoch. Two users re-syncing the same memory at once is in
  scope and must leave a valid list (no photo twice, no placeholder).
- **Out of the envelope:** Polarsteps changing a photo's bytes between two
  downloads (it then counts as a new photo; orchestrator default on the
  reviewer's envelope question, see D7), and journal entries (Polarsteps
  import creates memories only).
- **Replace is destructive by request.** It refuses up front when it can
  tell the photos would not come back (D3). A single photo failing after the
  delete is accepted (D7; orchestrator default on the reviewer's second
  envelope question).

## Boundaries crossed

- **API contract (additive).** New route
  `POST /api/memories/{memory_id}/photos/resync`. New optional field `rerank`
  on `POST /api/memories/{memory_id}/photos/from-url`. New field `memory_id`
  on steps from `GET /api/polarsteps/trips/{trip_id}/steps`. Older app builds
  send none of this and see no difference (E5).
- **Schema, stored data, export formats:** none. No migration.

## Conventions

- Every write to a memory's photo list goes through `mutate_photos` under
  `photo_lock`; `photo_lock` is not re-entrant.
- A write that changes the list busts the project payload caches
  (`bust_project_payloads`).
- Files removed are removed with `_delete_photo_files`, never a bare unlink,
  so the storage counter follows.
- Commits that change what a user sees carry a `Release-Note:` trailer in
  English (docs/RELEASING.md).

## Open decisions

None blocking. For the owner to confirm after delivery: D5 (replace is
owner-only, merge is for editors).

## Execution units

### Wave 1 (independent)

#### U1 — Server: re-rank on match, and the resync route

- **Goal:** A re-sync download moves a photo the memory already has to its
  Polarsteps position, and one call prepares a memory for a merge or a
  replace.
- **Scope:** `api/photo_order.py`, `api/memories.py`,
  `tests/test_photo_order.py`, `tests/test_memories_photo_order.py`, new
  `tests/test_memory_photo_resync.py`.
- **Context:** Read `api/photo_order.py` (module docstring, `place`,
  `replace`, `has_hash`, `fill_hashes`, `clear`), `api/photo_write.py`
  (`mutate_photos`), and in `api/memories.py`: `_adopt_and_refresh`,
  `_write_refresh`, `_write_memory_photo`, `_download_photo_from_url`,
  `queue_photo_from_url`, `delete_memory`. Example to follow for the route:
  `delete_photo` in `api/memories.py` (lock, `mutate_photos`, cache bust).
  Example for tests: `tests/test_polarsteps_dedup.py`.
- **Do:**
  1. `api/photo_order.py`: add `uuid_with_hash(state, photos, content_hash)
     -> Optional[str]` (first listed uuid carrying the hash; same validity
     rules as `has_hash`) and `rerank(photos, state, uuid, rank) ->
     Tuple[list, dict]`: take *uuid* out of the list and insert it where
     `place` would put that rank, set `ranks[uuid] = rank`, keep its hash and
     source, keep the epoch. No-op (same list, same state values) when *uuid*
     is not in *photos*. Pure, inputs not mutated.
  2. `PhotoFromUrlIn`: add `rerank: bool = False` with a description.
     `queue_photo_from_url` passes it to `_download_photo_from_url`.
  3. `_download_photo_from_url`: when the download's hash is already in the
     memory and `rerank` is true and `order` is not None, re-rank that photo
     under `photo_lock` with `mutate_photos` (drop it when the stored epoch
     differs from the queued one), bust the caches when the list changed, and
     store no file. When `rerank` is false, behave exactly as today. The
     early duplicate check outside the lock stays an optimisation; the check
     inside `mutate_photos` is the authoritative one, for both the placement
     and the re-rank.
  4. New route `POST /{memory_id}/photos/resync`, body model with
     `mode: Literal["merge", "replace"]`, response `OkOut`-shaped
     (`{"ok": true}`; reuse the file's existing response model for that shape
     if there is one). 409 when `polarsteps_step_id` is NULL. `merge`:
     `_get_owned_memory` (editor), hash unhashed photos before the lock, then
     `fill_hashes` through `mutate_photos` under `photo_lock`; 409 with
     `PHOTO_CONFLICT_DETAIL` on `PhotoWriteConflict`. `replace`: trip owner
     only (403 otherwise). The body carries `photo_count: int` (ge=0,
     required for `replace`, ignored for `merge`): 409 "This step has no
     photos to download." when it is 0. 402, worded as the upload routes'
     full-quota answer, when the trip owner's stored bytes are at or over
     their plan's storage limit; read this through an existing read-only
     helper in `src/billing/entitlements.py`. Both refusals come before
     anything is deleted. Then, under `photo_lock`, `mutate_photos` writes an
     empty list with `clear(state)`, and `_delete_photo_files` removes the
     files of the photos that were listed, and only those: no sweep of the
     directory (D3). Bust the caches. The memory row, its item row and its
     directory stay.
  5. Tests (see Acceptance).
- **Acceptance:** `tests/test_photo_order.py`: `rerank` moves a photo
  forward and backward among ranked and unranked photos, keeps hash and
  source, is a no-op for an unknown uuid, does not mutate its inputs;
  `uuid_with_hash` ignores stale and malformed hashes.
  `tests/test_memory_photo_resync.py`, through the API with a fake fetch:
  (a) merge on a memory whose photos have no hashes, then the step's
  downloads with `rerank` → no photo added twice, order equals the step's,
  a hand-added photo stays last; (b) a missing photo is added at its rank;
  (c) without `rerank` a duplicate download changes nothing (today's
  behaviour); (d) replace empties the list, bumps the epoch, deletes the
  files and lowers the owner's storage usage by their size, and a download
  queued before it is dropped; (d2) replace with `photo_count` 0 → 409 and
  nothing deleted; (d3) replace for an owner at or over their storage limit
  → 402 and nothing deleted; (d4) a hand upload whose files are on disk but
  not yet placed when replace runs is still placed afterwards with its files
  present (replace does not sweep the directory); (e) replace by a non-owner
  editor → 403;
  (f) either mode on a memory with no step id → 409; (g) a re-rank queued
  under an older epoch changes nothing. Run:
  `uv run python -m pytest tests/test_photo_order.py tests/test_memories_photo_order.py tests/test_memory_photo_resync.py tests/test_polarsteps_dedup.py -q`
  and `uv run python -m pytest --collect-only -q` on the whole suite.
- **Out of scope:** journal entries; a server-side fetch from Polarsteps;
  re-ranking on a normal import (the flag stays false there); changing
  `create_memory`'s idempotent answer; the #237 repair script.
- **Latitude:** local design (helper names and where the re-rank helper
  lives inside `api/memories.py`); list each choice in the report.
- **Escalate if:** a file outside Scope is needed (X3); the storage counter
  cannot be made to follow a replace with the existing helpers; no read-only
  helper tells whether the owner is at or over their storage limit; `rerank`
  cannot be expressed without changing `place`'s behaviour for existing
  callers.
- **Depends on:** —

#### U2 — Server: the steps listing names the memory

- **Goal:** A step already imported by step id says which memory holds it.
- **Scope:** `api/polarsteps.py`, `tests/test_polarsteps_dedup.py`.
- **Context:** `polarsteps_trip_steps` in `api/polarsteps.py`. Example to
  follow: the existing `already_imported` tests in
  `tests/test_polarsteps_dedup.py`.
- **Do:** Select `(DBMemory.polarsteps_step_id, DBMemory.id)` instead of the
  step id alone; set `s['memory_id']` to the memory's id for a step matched
  by step id; leave the key out for every other step. `already_imported` is
  unchanged. Update the route's docstring.
- **Acceptance:** tests in `tests/test_polarsteps_dedup.py`: a step matched
  by id carries `memory_id` equal to the memory's id; a step matched by
  name+date only has `already_imported` true and no `memory_id`; a new step
  has neither. Run: `uv run python -m pytest tests/test_polarsteps_dedup.py -q`.
- **Out of scope:** anything else in the Polarsteps routes.
- **Latitude:** none.
- **Escalate if:** a file outside Scope is needed (X3).
- **Depends on:** —

#### U3 — App: the two actions on an already-imported step

- **Goal:** From the Polarsteps import screen, the user can re-sync or
  replace the photos of a step that is already imported.
- **Scope:** `flutter_client/lib/src/projects/polarsteps_import_notifier.dart`,
  `flutter_client/lib/src/projects/polarsteps_import_screen.dart`, new
  `flutter_client/test/projects/polarsteps_resync_test.dart`.
- **Context:** `_importStep`, `_uploadPhotoFromUrl`, `_ownsTrip` and
  `selectTrip` in the notifier; the step list tile around the "Already
  imported" subtitle in the screen. Existing notifier tests under
  `flutter_client/test/projects/` that fake the `api` client are the example
  to follow. UI follows `lib/src/core/design_tokens.dart`; widgets come from
  `package:material_ui/material_ui.dart`, never `package:flutter/material.dart`.
  The server contract is this plan's D2, D3, D5 and D6.
- **Do:**
  1. Notifier: `Future<ResyncOutcome> resyncStepPhotos(Map<String, dynamic>
     step, {required bool replace})`: read the step's `memory_id` (return a
     failure outcome when absent); `POST /api/memories/$id/photos/resync`
     with `{'mode': 'merge'}`, or `{'mode': 'replace', 'photo_count': N}`
     where N is the number of photos about to be queued; then post each photo
     with a non-empty `url` to `/photos/from-url` with `order` = its index
     and, in merge mode, `rerank: true`; count queued and failed posts as
     `_importStep` does. Polarsteps-auth errors are handled as the notifier
     already does elsewhere. One re-sync at a time per step: a set of step
     ids in progress, exposed for the screen.
  2. Notifier: expose whether the signed-in user owns the trip
     (`_ownsTrip`), loaded once per trip selection, false when it cannot be
     determined.
  3. Screen: a step that is already imported and has a `memory_id` gets a
     trailing menu button with "Re-sync photos" and, for the owner only,
     "Replace all photos…", disabled when the step has no photo with a
     link (R1-1). It opens a confirmation dialog that names the memory, says
     every photo of it is deleted first, including photos added by hand and
     upgraded ones, and that the step's N photos are then downloaded again
     from Polarsteps; its confirm button reads "Replace photos". A 402 or
     409 from the prepare call is shown with the server's message. While a step's re-sync runs, its menu is disabled and shows
     progress. Afterwards a snackbar reports "N photos queued" or the
     failure; photos that could not be queued are counted in it.
  4. After a re-sync or a replace whose prepare call succeeded, reload the
     trip and start photo polling exactly as the import does on this screen
     (`ProjectNotifier.load` and `startPhotoPolling`), so the trip view does
     not keep the old photo list (R1-6).
  5. A step that is already imported without `memory_id` keeps today's tile.
- **Acceptance:** `flutter_client/test/projects/polarsteps_resync_test.dart`:
  merge sends the prepare call with `merge`, then one `from-url` post per
  photo with its index and `rerank: true`; replace sends `replace` and posts
  without `rerank`; a step without `memory_id` sends nothing and fails; a
  failed prepare call queues no photo; the menu shows "Replace all photos…"
  only to the owner, disabled for a step without photos; the confirmation
  must be accepted before anything is sent; replace sends `photo_count`; a
  successful re-sync reloads the trip and starts photo polling. `flutter analyze` reports no issues; the whole Flutter suite passes.
- **Out of scope:** any action on the memory's own screen; showing download
  completion; changing the import flow or which steps are pre-selected.
- **Latitude:** local design (widget structure, names, wording details
  beyond the strings fixed above); list each choice in the report.
- **Escalate if:** a file outside Scope is needed (X3); the trip's ownership
  cannot be known on this screen.
- **Depends on:** — (builds against the contract in D2, D3, D5, D6)

### Wave 2

#### U4 — Docs

- **Goal:** The runbook and the plans index describe the feature.
- **Scope:** `docs/RELEASING.md`, `docs/plans/README.md`.
- **Context:** `docs/RELEASING.md`, the post-deploy actions for #237/#511
  ("A flagged memory stays as it is" and the lines after it);
  `docs/plans/README.md`'s table.
- **Do:** Replace the "no in-app way" paragraph and its delete-and-reimport
  workaround with the new remedy, per flag: for `source download failed`,
  the memory's owner opens the Polarsteps import for that trip and uses
  "Re-sync photos" on the step; for `no photo matched the source` and `only
  N/M local photos matched`, "Replace all photos…" only, because a re-sync
  there adds the step's photos beside the old copies (D7). State D7's other
  limits, and that a memory imported before step ids existed has no menu
  (D4). Add this plan to `docs/plans/README.md` in alphabetical order with
  issue #565.
- **Acceptance:** `docs/RELEASING.md` no longer says a flagged memory cannot
  be re-synced, names both actions and says which flag gets which; the README
  row exists.
  `uv run python -m pytest tests/ -q -k "docs or readme or plans"` passes
  (whatever doc-guard tests the suite has).
- **Out of scope:** user-facing help pages, legal texts.
- **Latitude:** none.
- **Escalate if:** a file outside Scope is needed (X3).
- **Depends on:** U1, U3 (final wording of the actions).

## Definition of done

- On the import screen, an already-imported step with a step-id memory
  offers "Re-sync photos", and its owner also "Replace all photos…".
- After a re-sync of a memory that lacked two photos and had the rest in the
  wrong order, the memory has every photo of the step exactly once, in the
  step's order, with hand-added photos after them, and its comments, likes,
  description and position are unchanged.
- After "Replace all photos…", the memory's photos are exactly the step's,
  and the owner's storage usage reflects the deleted files.
- A normal import behaves as before: a duplicate download stores nothing and
  moves nothing.
- Server suite, `flutter analyze` and the Flutter suite pass; there is no
  new migration.
- `docs/RELEASING.md` describes the remedy for a memory the #237 script
  flagged.
