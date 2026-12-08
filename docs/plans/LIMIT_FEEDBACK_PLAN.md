# Say what a plan limit left out, and offer the upgrade — Plan for #716

Silent run under the owner's instruction of 2026-12-07. Choices the owner has
not made are marked **orchestrator default, owner to confirm**.

Built on #718 (trial and over-plan pause, PR #722): file references below are
to that code. Delivery starts once #722 is on `main`.

## Problem

Importing an existing trip is the first thing a traveller coming from
Polarsteps does, and it is where a plan limit is most likely to be met —
during the trial's last days, or after it. Today, when that happens:

- Photos fetched from a URL are accepted with 202 and then dropped in a
  background task when storage is full. The only trace is a server log line;
  the app counts them as imported.
- A Polarsteps import shows a refused step as the raw text
  `ApiException(402): {"detail": …}`, tries every remaining step anyway, and
  offers no upgrade.
- Creating a memory, a journal entry, a transport segment, a person or an
  encounter, importing a GPX file and editing trip dates can all be refused
  with a 402 since #718; none opens the upgrade sheet. A refused segment or
  date edit is effectively silent, and a refused date edit leaves the new
  dates on screen.
- A companion refused on someone else's trip is told "your plan covers …"
  and offered a purchase that cannot lift the owner's limit (#718 R3-1).
- After a refused video, the "Recommended" plan is not computed from the
  need, because the client's plan limits do not carry the video limits.

A partial import that looks complete reads as data loss. It is also the best
moment to explain what a paid plan adds.

## Current state

- 402 body (`api/router.py:355–375`): `detail`, `code: "quota_exceeded"`,
  `resource`, `plan`, `limit`, `used`, `needed`, `subscribed` (when known).
  Nothing says whose account was measured. `video_height`
  (`api/video.py:372–379`) omits `subscribed`.
- Whose plan: the trip owner's for trip data (`ensure_can_add`,
  `ensure_trip_days_quota`, memory photos, avatars); the caller's for a new
  trip, for videos, and for journal photo storage (`api/journal.py:165–172`).
- Background skip: `api/memories.py:822–828` and `api/journal.py:251–256`
  catch `QuotaExceeded`, log, return. No record a client can read.
  `photo_order_json` (`api/photo_order.py`) stores `hashes` and `sources`
  beside the order, under a compare-and-set `epoch`.
- Polarsteps import (client): `polarsteps_import_notifier.dart` posts each
  step's memory, then its photos to `…/photos/from-url`, 8 steps in
  parallel. A failed step keeps `e.toString()` as its reason (`:438–441`);
  photo post failures are swallowed into a "some photos missing" count. A
  step whose memory exists is `already_imported` and cannot be selected
  again; its photos can be re-fetched one step at a time with "Re-sync
  photos" (`resyncStepPhotos`, merge mode: hashes dedupe, so re-posting every
  photo is safe). `sync_import_notifier.dart` (the pending-sync dialog) keeps
  the raw string for a refused memory and never checks its photo uploads'
  status.
- Upgrade sheet: `showUpgradeSheet(context, QuotaError)` →
  `showPlanPicker`; `QuotaError.fromApiException` parses the body.
  `PlanLimits.covers` (`billing_service.dart:36–44`) knows `projects`,
  `storage`, `trip_days` only; the catalogue's `limits` omit the video
  limits.
- `ProjectQuotaMixin.recordQuotaRefusal` / `takeQuotaError`
  (`project_quota_mixin.dart`) is how raw uploads hand a refusal to a dialog;
  only the memory and journal dialogs and the people screen take it. The CRUD
  mixins put the message in `error` instead.
- The Immich album upgrade already does what this plan wants for one flow: a
  stopped job with a reason, a banner with Resume and "Upgrade your plan"
  (`album_upgrade_screen.dart:339–352`).

## Decisions

1. **The refusal says whose limit it is.** `QuotaExceeded` carries the
   measured account's id; every `ensure_*` and `ensure_can_add` already
   receives it. The 402 body gains `account_id`. The client compares it with
   its own id (`ApiClient.tokenUserId`): equal or absent → the caller's own
   limit. *Rules out* threading the caller through every check to compute a
   boolean on the server. The id is the trip owner's, which a member of the
   trip already receives as `owner_id`.

2. **A refusal on someone else's account is explained, not sold.** When
   `account_id` is another account, the client shows a short dialog — "This
   trip's owner has reached a limit of their plan. Only they can change it."
   with the server's `detail` beneath — and no plan picker. (#718 R3-1.)

3. **A skipped background photo is counted where the client already looks.**
   The photo list record (`photo_order_json`) gains `left_out`, a count of
   fetches dropped for storage since the list was last (re)synchronised. The
   memory and journal-entry payloads expose it as `photos_left_out`; the
   Polarsteps steps listing exposes it per imported step. It is incremented
   in the same compare-and-set write the list uses, and reset to 0 by a
   re-sync (`…/photos/resync`, both modes) — after which the client re-posts
   every photo, and whatever is still refused is counted afresh. *Rules out*
   a table of fetch attempts: more schema and a sweep, for a number.
   Only the storage refusal is counted; a fetch that failed for another
   reason (dead URL) is not "left out by the plan" and stays a log line.
   Journal entries get the count but no re-sync (there is none today); it is
   cleared when a later fetch for that entry stores a photo.

4. **A Polarsteps import stops at the first plan refusal.** On a
   `quota_exceeded` for a step's memory, the run ends: steps not yet started
   are not attempted; steps in flight finish. The result says, in words, how
   many memories were added, how many steps were not imported and why (the
   server's `detail`), and — once the photo polling settles — how many photos
   were left out. The raw exception text is never shown: any refusal reads
   through `apiErrorMessage`.

5. **"Complete the import" is one action.** After an import that left
   something out, and on any later visit to the import screen for that trip
   while imported steps report `photos_left_out > 0`, the screen offers
   "Complete the import": it re-syncs (merge) every step with photos left
   out, then imports the steps that were not imported. Both are already
   idempotent (step-id match for memories, content hash for photos), so
   nothing is duplicated. It is offered after the upgrade sheet closes,
   whether or not a purchase was made; it is not started automatically
   (a purchase may still be settling). *Rules out* a persisted import job on
   the server: the two idempotent calls make the screen itself resumable.

6. **One path from a refusal to the upgrade sheet inside a trip.** Every
   `ProjectNotifier` operation that receives a `quota_exceeded` records it
   with `recordQuotaRefusal` and sets no `error`. One listener widget,
   mounted with the trip screens, takes the recorded refusal and opens the
   sheet (or the dialog of Decision 2) over whatever is showing. The memory
   and journal dialogs and the people screen stop taking it themselves.
   Flows outside `ProjectNotifier` (trip list, Strava import, video, GPX
   dialog, Polarsteps import, photo upgrade) call `maybeShowUpgradeSheet`
   directly. *Rules out* a global hook in `ApiClient`: it cannot know the
   screen, and seven call sites already open the sheet themselves.

7. **A refused trip-date edit is rolled back.** The optimistic dates return
   to what the server holds before the sheet opens.

8. **The recommended plan covers video needs.** The catalogue's `limits`
   gain `max_videos_per_month` and `max_video_height`; `PlanLimits.covers`
   handles `videos` and `video_height`; the `video_height` refusal carries
   `subscribed`.

9. **Out of scope, recorded:** journal photos are stored against the
   author's storage while the over-plan check on the same route looks at the
   owner (two accounts judge one upload); the album-upgrade banner keeps its
   own "Upgrade your plan" route. Each gets an issue.

## Review envelope

REVIEW.md defaults apply, with these additions:

- Old clients ignore the new fields. A new client against an older server
  sees no `account_id` (treated as its own limit), no `photos_left_out`
  (treated as 0: "Complete the import" is offered only for steps that failed
  in the current run) and no video limits (today's recommendation).
- `photo_order_json` written by this version is read by the same version
  only; a roll-back to the previous server must still read a record that has
  `left_out` (unknown keys are ignored there — U2 verifies this in the
  reader, or the plan changes).
- Concurrency: several background fetches for one memory finish at once; the
  count uses the list's existing compare-and-set.
- No new trust boundary. `account_id` is visible only to a caller who
  already passed the route's access check.

## Boundaries crossed

- **API contract (F4), additive:** `account_id` on the 402 body;
  `subscribed` on the `video_height` refusal; `photos_left_out` on memory,
  journal-entry and Polarsteps-step payloads; two keys in the catalogue's
  `limits`.
- **Stored data:** one new key, `left_out`, inside `photo_order_json`. No
  migration; absent means 0.
- **Behaviour:** a Polarsteps import no longer attempts the remaining steps
  after a plan refusal.

## Conventions

- No refusal is shown as raw exception text; `apiErrorMessage` /
  `QuotaError.detail` are the only sources of wording.
- Python tests run in the `vlo-pytest` container; Flutter tests in the
  Flutter test container. No `flutter build`.
- User-visible commits carry an English `Release-Note:` trailer.

## Open decisions

- **O1 — wording** of the owner-limit dialog and the import summary: owner
  to confirm on validation.
- **O2 — stop at first refusal** (Decision 4) rather than import what still
  fits (a step with no photos could fit when storage is the limit):
  orchestrator default; simpler to explain, and "Complete the import"
  finishes it after the upgrade.

## Execution units

### Wave 1

#### U1 — The refusal names its account; video limits in the catalogue

- **Goal:** Every 402 `quota_exceeded` says whose account was measured, and
  the catalogue carries the video limits.
- **Scope:** `src/exceptions/errors.py`; `src/billing/entitlements.py`;
  `src/billing/over_plan.py`; `api/router.py` (`_quota_handler` only);
  `api/video.py` (`_ensure_height` only); `src/billing/plans.py`
  (`Limits.as_dict`); `tests/test_quota_account_id.py` (new); existing tests
  that assert the exact 402 body or the exact `limits` dict, only to add the
  new keys.
- **Context:** Decisions 1, 8. `subscribed` (added by #718: the constructor
  argument, the `ensure_*` call sites, the handler's "only when set" rule)
  is the example to follow field for field.
- **Do:**
  1. `QuotaExceeded(..., account_id: int | None = None)`; every raiser in
     Scope passes the id it measured.
  2. `_quota_handler` adds `account_id` when set.
  3. `_ensure_height` passes `subscribed` and `account_id` (the requester).
  4. `Limits.as_dict` adds `max_videos_per_month`, `max_video_height`.
- **Acceptance:** `tests/test_quota_account_id.py`: for each resource
  (`projects`, `storage`, `trip_days`, `videos`, `video_height`) and for
  `ensure_can_add`, the body's `account_id` is the measured account — the
  owner's when a companion adds to the owner's over-plan trip, the caller's
  for a new trip and for a video. `/api/billing/plans` carries the two video
  limits per plan. `pytest tests/test_quota_account_id.py
  tests/test_over_plan.py tests/test_quota_enforcement.py
  tests/test_video_quota.py tests/test_billing_plans.py
  tests/test_billing_api.py -q` passes; `pytest --collect-only -q` collects.
- **Not in scope:** which account each check measures (unchanged).

#### U2 — Count the photos a plan left out

- **Goal:** A background photo fetch dropped for storage is counted on its
  memory or journal entry, visible in the payloads, and reset by a re-sync.
- **Scope:** `api/photo_order.py`; `api/memories.py` (the background fetch,
  the photo-list write, `resync_photos`, the memory payload);
  `api/journal.py` (the background fetch, the entry payload);
  `api/polarsteps.py` (the steps listing); the serializer that builds memory
  and journal payloads if it lives elsewhere; `tests/test_photos_left_out.py`
  (new).
- **Context:** Decision 3. `hashes` in `photo_order_json` and its helpers
  (`has_hash`, the write in `_write_memory_photo`, `api/memories.py:725–740`)
  are the example of a value kept beside the order under the same epoch.
  `tests/test_over_plan.py`'s fixture (file-backed SQLite, recorders for the
  background fetch) and `tests/test_memory_photo_resync.py` are the examples
  for tests; here the background function is called directly with a fake
  fetch.
- **Do:**
  1. `photo_order.py`: read and write `left_out` (int, absent = 0); a
     helper that increments it under the list's compare-and-set, retrying on
     an epoch conflict the way the photo write does. Confirm the reader
     ignores unknown keys (roll-back safety) and say so in a test.
  2. Memory background fetch: on `QuotaExceeded`, increment, keep the log
     line. Journal background fetch: the same; on a stored photo, reset the
     entry's count to 0.
  3. `resync_photos` (merge and replace) resets the memory's count to 0.
  4. Payloads: `photos_left_out` on a memory and on a journal entry; on each
     `already_imported` step with a `memory_id` in
     `GET /api/polarsteps/trips/{id}/steps`.
- **Acceptance:** `tests/test_photos_left_out.py`: a fetch refused for
  storage → count 1, nothing stored, payload shows 1; three concurrent
  refused fetches for one memory → 3; a duplicate or a failed download → 0;
  re-sync merge and replace → 0; a journal fetch refused → 1, a later stored
  fetch → 0; the steps listing carries the count; a record without the key
  reads as 0; a record with the key is read correctly by the order/hashes
  readers. `pytest tests/test_photos_left_out.py tests/test_memories_photo_order.py
  tests/test_memory_photo_resync.py tests/test_over_plan.py tests/test_polarsteps*.py -q`
  passes.
- **Escalate if:** the journal entry has no photo-list record to hold the
  count (then the count needs a column and a migration — stop and report).
- **Not in scope:** counting other failure reasons; a re-sync for journal
  entries.

### Wave 2

#### U3 — Client billing core: whose limit, video limits, the owner dialog

- **Goal:** The client knows whether a refusal is about the signed-in
  account, recommends a plan for video needs, and explains an owner's limit
  without selling.
- **Scope:** `flutter_client/lib/src/billing/billing_service.dart`,
  `upgrade_sheet.dart`, `plan_picker.dart`; tests under
  `flutter_client/test/billing/`.
- **Context:** Decisions 1, 2, 8. `subscribed` on `QuotaError` (parsed when
  present, null when absent) is the example for `accountId`.
  `plan_picker_test.dart`'s `_FakeBilling` and `_refusal()` are the test
  helpers.
- **Do:**
  1. `QuotaError.accountId` (`int?`); `bool isOwnAccount(int? myId)` — true
     when `accountId` is null or equals `myId`.
  2. `PlanLimits`: `maxVideosPerMonth`, `maxVideoHeight` (nullable, absent on
     an older server); `covers` handles `videos` and `video_height`; fix the
     stale doc comment on `QuotaError`.
  3. `showUpgradeSheet` returns `Future<bool>` (true when the user was sent
     to a purchase); when the refusal is not about the signed-in account
     (`api.tokenUserId`), it shows the dialog of Decision 2 and returns
     false. `maybeShowUpgradeSheet` keeps its contract.
- **Acceptance:** tests: parsing with and without `account_id`;
  `isOwnAccount` in the three cases; `covers` for the two video resources,
  with and without the limits; the cheapest covering plan for a 1080p
  refusal on Free; the owner dialog shown (and no picker) for another
  account's refusal; the picker for one's own. `flutter analyze` clean;
  `flutter test test/billing` passes.
- **Not in scope:** any call site outside `billing/`.

### Wave 3

#### U4 — Every refusal inside a trip opens the sheet

- **Goal:** Creating or changing trip data that a plan refuses opens the
  upgrade sheet, whichever dialog is in front; a refused date edit is rolled
  back.
- **Scope:** `flutter_client/lib/src/projects/project_quota_mixin.dart`,
  `project_memory_crud_mixin.dart`, `project_journal_crud_mixin.dart`,
  `project_segment_crud_mixin.dart`, `project_people_crud_mixin.dart`,
  `project_notifier.dart` (`setTripDates` only), one new widget file
  `quota_refusal_listener.dart`, `app_screen.dart` and the trip-view screen
  (mounting the listener only), `memory_dialog.dart`, `journal_dialog.dart`,
  `people_screen.dart` (removing their own `takeQuotaError` handling),
  `gpx_import_dialog.dart`, `flutter_client/lib/src/photos/photo_upgrade_screen.dart`;
  their tests.
- **Context:** Decisions 6, 7. `recordQuotaRefusal` / `takeQuotaError` and
  `memory_dialog.dart:290` are the existing hand-off; the listener replaces
  the taking side. `SaveErrorBanner` usage stays for every other error.
  `test/billing/upload_quota_test.dart` is the example test for the mixin.
- **Do:**
  1. In each CRUD mixin's create and update paths, a `quota_exceeded`
     `ApiException` goes to `recordQuotaRefusal` and returns failure without
     setting `error`; every other error is unchanged.
  2. `QuotaRefusalListener`: listens to the `ProjectNotifier`; when a
     refusal is recorded, takes it and calls `maybeShowUpgradeSheet` on the
     root navigator, once per refusal, never while a sheet it opened is still
     up.
  3. Mount it where the trip editor and the trip view build; remove the
     three dialogs' own handling.
  4. `setTripDates`: keep the previous dates; on failure restore them and
     notify; a quota refusal is recorded as in step 1.
  5. `gpx_import_dialog.dart`: a `quota_exceeded` body opens the sheet
     through `maybeShowUpgradeSheet` and is not listed among the file's
     errors. `photo_upgrade_screen.dart`: take the recorded refusal after a
     refused replace and open the sheet.
- **Acceptance:** widget/notifier tests: for memory, journal entry, segment,
  person and encounter create (and memory/journal update for trip length) a
  402 `quota_exceeded` → one sheet, no error banner, the dialog still open
  with its input intact; a non-quota error → banner as before, no sheet; two
  refusals in a row → two sheets, not stacked; photo upload refusals in the
  memory and journal dialogs still open exactly one sheet; a refused date
  edit shows the old dates; the GPX dialog and the photo-upgrade screen each
  open the sheet. The existing test `gpx_import_dialog_test.dart:996`
  changes with the behaviour: say so in the report. `flutter analyze` clean;
  `flutter test` passes.
- **Not in scope:** the Polarsteps and sync imports (U5).

#### U5 — Polarsteps import: stop, say what was left out, complete

- **Goal:** A Polarsteps import that meets a plan limit stops, says what was
  not imported, offers the upgrade, and can be completed without
  duplicates.
- **Scope:** `flutter_client/lib/src/projects/polarsteps_import_notifier.dart`,
  `polarsteps_import_screen.dart`, `sync_import_notifier.dart`,
  `sync_import_dialog.dart`; the memory and Polarsteps-step model classes
  (the `photos_left_out` field only); their tests.
- **Context:** Decisions 4, 5. `_resumeAction` (the reconnect-then-resume
  pattern, notifier `:113, 226–255`) is the example for an action offered
  after an interruption; `resyncStepPhotos` (merge) is the call "Complete the
  import" repeats per step; `polarsteps_import_batch_failure_test.dart` and
  `projects/polarsteps_resync_test.dart` are the test examples;
  `strava_import_notifier.dart:28–34` is the example of a notifier exposing
  `quotaError` / `takeQuotaError`.
- **Do:**
  1. A `quota_exceeded` on a step's memory POST: record the `QuotaError`,
     stop scheduling further batches, let in-flight steps finish; steps not
     attempted are kept as "not imported" (still selected), not as failures
     with a reason string. Any other failure keeps a readable reason through
     `apiErrorMessage`.
  2. A `quota_exceeded` on a photo POST is recorded the same way (no further
     photo posts for that step); other photo failures count as today.
  3. After the run and the photo polling, read `photos_left_out` from the
     trip's memories for the steps of this run.
  4. Screen: the summary of Decision 4; then the upgrade sheet or owner
     dialog (U3); then, when something was left out, a "Complete the import"
     action (Decision 5) — also shown when the steps listing reports
     `photos_left_out > 0` for imported steps. It runs merge re-syncs
     sequentially, then imports the not-imported steps through the normal
     path (so a second refusal behaves like the first).
  5. `sync_import_notifier.dart`: a refused memory maps to `quotaError` like
     the Strava half; photo uploads check their status and a 402 is recorded,
     not dropped; `sync_import_dialog.dart` opens the sheet for either.
- **Acceptance:** notifier and widget tests with a mock client: storage
  refused on the third of ten steps → at most the in-flight batch is
  attempted, the summary counts added / not imported, no raw exception text
  anywhere, one sheet; a companion's refusal → the owner dialog; memories
  reporting `photos_left_out` → the summary names the photo count and
  "Complete the import" appears; completing calls re-sync (merge) for exactly
  those steps and posts the not-imported steps, and a second run with the
  limit lifted ends with nothing left out; an older server (no
  `photos_left_out`, no `account_id`) → the flow works with what the run
  itself saw; the sync dialog opens the sheet for a refused memory and for a
  refused photo upload. `flutter analyze` clean; `flutter test` passes.
- **Not in scope:** changing batch size, re-sync modes or the server.

### Wave 4

#### U6 — Documents

- **Goal:** The billing reference and the launch checklist describe what a
  user sees at a limit.
- **Scope:** `docs/BILLING.md`; `docs/LAUNCH_QA.md`.
- **Context:** all Decisions; the "Over the plan" section of `BILLING.md`.
- **Do:** `BILLING.md`: `account_id`, `photos_left_out` and its reset, the
  import's stop-and-complete behaviour, the owner dialog, the video limits in
  the catalogue, the two out-of-scope items of Decision 9. `LAUNCH_QA.md`:
  checks for a Polarsteps import that fills storage (summary, sheet, upgrade,
  complete, no duplicates), a companion refused on an owner's trip, a
  refused memory / segment / date edit, a 1080p refusal's recommended plan.
- **Acceptance:** `pytest tests/test_docs_layout.py
  tests/test_text_files_are_utf8.py tests/test_no_legacy_brand.py -q`.

## Definition of done

- No plan refusal is shown as raw text or lost: each opens the upgrade sheet
  for the account it concerns, or tells a companion the limit is the
  owner's.
- A photo dropped for storage is counted, shown, and fetched by "Complete
  the import" once there is room, with no duplicate memory or photo.
- A Polarsteps import stops at the first plan refusal and says what it did
  not import.
- A refused trip-date edit leaves the old dates on screen.
- The full Python suite, `flutter analyze` and `flutter test` pass.
