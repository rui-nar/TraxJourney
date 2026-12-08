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
  the app counts them as imported. Nothing tells the app when the background
  fetches have finished, either: it polls for three minutes and hopes.
- A Polarsteps import shows a refused step as the raw text
  `ApiException(402): {"detail": …}`, tries every remaining step anyway, and
  offers no upgrade.
- Creating a memory, a journal entry, a transport segment, a person or an
  encounter, importing a GPX file and editing trip dates can all be refused
  with a 402 since #718; none opens the upgrade sheet. A refused segment
  closes its dialog and loses the input; a refused date edit leaves the new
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
  (`api/video.py:372–379`) omits `subscribed`. Every message is written in
  the second person to the payer ("your plan covers …", "Upgrade …").
- Whose plan: the trip owner's for trip data (`ensure_can_add`,
  `ensure_trip_days_quota`, memory photos, avatars); the caller's for a new
  trip and for videos.
- `POST /api/memories/{id}/photos/from-url` (`api/memories.py:888–910`)
  checks access and `ensure_can_add`, answers 202, and queues
  `_download_photo_from_url` (`:783–832`) as a `BackgroundTask` (60 s
  timeout each). The storage check runs only there, in
  `_save_photo_files`; a `QuotaExceeded` is logged and dropped (`:822–828`).
  A memory POST is never refused for storage headroom: only when the account
  already holds more than its plan, or for trip length.
- The app's photo polling (`ProjectNotifier.startPhotoPolling`,
  `project_notifier.dart:3030–3056`) is a fixed 3 s × 60 timer on a
  photos-only endpoint; its comment says there is no pending-count signal.
- Polarsteps import (client): `polarsteps_import_notifier.dart` posts each
  step's memory, then its photos to `…/photos/from-url`, 8 steps in
  parallel; the screen pops when no step failed. A failed step keeps
  `e.toString()` as its reason (`:438–441`). A step whose memory exists is
  `already_imported` and cannot be selected again; its photos can be
  re-fetched one step at a time with "Re-sync photos" (`resyncStepPhotos`,
  merge mode: content hashes dedupe, so re-posting every photo is safe).
  `sync_import_notifier.dart` (the pending-sync dialog) keeps the raw string
  for a refused memory, never checks its photo uploads' status, and keeps
  going after a refusal.
- Upgrade sheet: `showUpgradeSheet(context, QuotaError)` →
  `showPlanPicker`; `QuotaError.fromApiException` parses the body.
  `PlanLimits.covers` (`billing_service.dart:36–44`) knows `projects`,
  `storage`, `trip_days` only; the catalogue's `limits` omit the video
  limits.
- `ProjectQuotaMixin.recordQuotaRefusal` / `takeQuotaError` is how raw
  uploads hand a refusal to a dialog: the memory and journal dialogs and the
  people screen take it once, after their own work, and open the sheet. The
  CRUD mixins put the message in `error` instead; the dialogs show
  `notifier.error ?? 'Failed to save …'`.

## Decisions

1. **The refusal says whose limit it is.** `QuotaExceeded` carries the
   measured account's id; every `ensure_*` and `ensure_can_add` already
   receives it. The 402 body gains `account_id`. The client compares it with
   its own id (`ApiClient.tokenUserId`, the same id space: the Polarsteps
   notifier already compares it with a trip's `owner_id`): equal or absent →
   the caller's own limit. The id is the trip owner's, which a member of the
   trip already receives as `owner_id`.

2. **A refusal on someone else's account is explained, not sold, in words
   the client writes.** When `account_id` is another account, the client
   shows a dialog with no plan picker: "This trip's owner has reached a
   limit of their plan. Only they can change it.", and one neutral line it
   composes from `resource`, `limit` and `used` ("Their plan covers 3 trips;
   the account has 5." / "Their plan's photo storage is full." / "Their plan
   covers trips of up to 100 days."). The server's `detail` — written to the
   payer — is not shown to a non-payer, here or in an import summary (R1-5).

3. **Background photo fetches are recorded, in a table of their own.**
   `photo_fetch` (`id`, `project_id`, `memory_id`, `account_id` — whose
   storage —, `url_hash`, `status`, `bytes`, `created_at`), unique on
   (`memory_id`, `url_hash`). The from-url route writes the row for that
   memory and URL as `queued` — replacing whatever row that URL had — and
   passes its id to the background task. The task, at its end: stored or
   duplicate or failed for any other reason → deletes its row; refused for
   storage → sets `left_out` and records the size of the photo it could
   not store in `bytes`. A fetch the route itself refuses with a plan
   refusal (the account or the trip is over its plan) is recorded too, as
   `left_out` with no size, in a transaction of its own so that the 402
   does not undo it. So the table holds only what is still running and
   what a plan left out.
   - Posting the same URL for the same memory again replaces its row, so a
     re-sync never counts a photo twice (R1-8) and never needs to clear
     anything first: a completion that is refused again, or interrupted
     before it re-posts a photo, leaves that photo's record in place
     (R2-2). Replacing is a delete followed by an insert, and the table's
     ids are never reused (`sqlite_autoincrement`), so an old task that
     finishes after its row was replaced finds that the id it was given is
     gone and records nothing (R3-1).
   - A `queued` row older than one hour is a task that died with the
     process; readers ignore it. A `left_out` row expires thirty days after
     it was written. The daily sweep removes both.
   - Deleting a memory or a trip, and deleting an account, delete the rows.
   *Rules out* a counter inside `photo_order_json`: every existing writer of
   that record rebuilds it from four literal keys and would erase it (R1-2),
   and the trip payload that carries it is cached (R1-7).
   Journal entries are left out: no first-party client fetches journal
   photos by URL (R1-11).

4. **One read tells the app where an import stands.**
   `GET /api/projects/{trip_id}/photo-fetches` (any member of the trip):
   `pending` and `left_out` for the trip, the same two per memory, and —
   when `left_out > 0` — `quota`, an object with the fields of a 402 body
   (`resource`, `plan`, `limit`, `used`, `needed`, `subscribed`,
   `account_id`, `detail`), built by the same code that builds the
   refusal: the over-plan check for the trip, then the storage check for
   the largest size recorded on the trip's left-out rows (one byte when
   none has a size). `quota` is absent only when both pass — the account
   now has room for what was left out. Not cached. This gives the app the
   "have the fetches finished" signal it never had, and a `QuotaError` for
   a limit that was met in the background (R1-1, R1-3, R2-1).

5. *(Withdrawn in round 2.)* A one-byte check at the door would refuse only
   an account whose storage is full to the byte: an account over its
   storage is already refused by the over-plan check, and one just under it
   passes. Decision 3 records both the refusal at the door and the one in
   the background instead.

6. **A Polarsteps import stops at an account-level refusal, and groups the
   rest.** A `quota_exceeded` with `resource` `projects` or `storage` — on a
   memory or on a photo — ends the run: nothing further is started; what is
   in flight finishes. A `trip_days` refusal does not end the run (each step
   is judged on its own date; later steps inside the covered span still
   fit): those steps are grouped under one line. The import screen no longer
   closes while the trip has fetches `pending`: it shows progress from
   Decision 4's read, polled every three seconds for up to five minutes, then
   the result in words — memories added, steps not imported (with the
   grouped reason), photos left out — then the upgrade sheet (own account)
   or the owner dialog. Raw exception text is never shown: wording comes
   from `QuotaError` for the payer, from Decision 2 for anyone else, and
   from `apiErrorMessage` for other errors.
   The pending-sync dialog (`sync_import_notifier`) follows the same stop
   rule and checks its uploads' status.

7. **"Complete the import" is one action, offered where the user is.**
   - On the import screen: after a run that left something out, and on any
     later visit, once the user has chosen the Polarsteps trip again,
     while Decision 4's read reports `left_out > 0` for the trip. It first
     reloads the steps listing for the trip — that is what ties a step to
     the memory it became (`memory_id`), which a run that has just finished
     does not yet hold (R2-5) — keeping the user's selection: a step the
     user had deselected is not imported by the completion (R3-2). If the
     reload fails, nothing is started and the screen says so, with the
     action still offered. Then it re-syncs (merge) every step whose
     memory has photos left out, then imports the steps not yet imported — both idempotent (step id for
     memories, content hash for photos). It is offered after the sheet
     closes, whether or not a purchase was made; never started
     automatically.
   - On the trip screen: when a trip loads, and when its photo polling ends,
     the app reads Decision 4's endpoint; `left_out > 0` shows a banner —
     "N photos from your import were left out: photo storage is full." with
     "Complete the import" (opens the import screen for the trip, where the
     user picks the Polarsteps trip) and, for the payer, "See plans". It is
     shown only to those who may edit the trip, and goes away when the rows
     do: fetched, or expired after thirty days. The same read ends the photo polling early when
     `pending` reaches 0.
   *Rules out* a persisted import job: the two idempotent calls and the
   fetch table make the screens themselves resumable.

8. **Each dialog handles its own refusal, the way the photo uploads already
   do.** In every `ProjectNotifier` create/update path, a `quota_exceeded`
   goes to `recordQuotaRefusal` and sets no `error`. The dialog that made
   the call takes it after the call returns: a refusal → the dialog stays
   open with its input, shows no error banner, and opens the sheet (or the
   owner dialog) once; any other failure → the banner as today. One shared
   helper holds that branch for the memory, journal, segment, person and
   encounter dialogs, the GPX import dialog, the trip settings screen and
   the photo-upgrade screen. *Rules out* one listener mounted with the trip
   screens: the dialogs pop their own routes, several refusals in one save
   would stack sheets, and screens opened by deep link have no trip screen
   beneath them (R1-4, R1-9).

9. **A refused trip-date edit is rolled back** to the dates the server
   holds, before the sheet opens. A refused segment keeps its dialog open.

10. **The recommended plan covers video needs.** The catalogue's `limits`
    gain `max_videos_per_month` and `max_video_height`; `PlanLimits.covers`
    handles `videos` and `video_height`; the `video_height` refusal carries
    `subscribed`.

11. **Out of scope, recorded as issues:** journal photos are stored against
    the author's storage while the over-plan check on the same route looks
    at the owner; the album-upgrade banner keeps its own "Upgrade your plan"
    route; the pending-sync dialog posts memories without a Polarsteps step
    id, so "Complete the import" cannot reach them.

## Review envelope

REVIEW.md defaults apply, with these additions:

- Background fetches outlive the request, the import run and the import
  screen; a re-sync can start while earlier fetches are still queued; the
  API process can restart with fetches queued. All three are inside the
  envelope (Decision 3).
- A large import can leave fetches legitimately queued for many minutes.
  They count as `pending` for up to an hour; the import screen stops
  waiting after five minutes and says photos are still being fetched; the
  trip screen's banner reports what is left out afterwards.
- A left-out record is kept for thirty days. A viewer who cannot edit the
  trip is not shown the banner.
- Several fetches for one memory finish at once: each updates its own row.
- Old clients ignore the new fields and never call the new endpoint; a new
  client against an older server gets 404 from it and behaves as today
  (three-minute polling, no banner, "Complete the import" only for steps
  refused in the current run), sees no `account_id` (its own limit) and no
  video limits.
- Roll-back: the previous server ignores the table; the migration's
  downgrade drops it. Counts are lost on roll-back; accepted.
- Every member of a trip can read the fetch summary, and so learns that the
  owner's storage is full — the same thing a 402 on that trip already tells
  them. No new trust boundary.
- A screen opened by deep link without the trip screen beneath it handles
  its own refusals (Decision 8); the banner of Decision 7 is shown only on
  the trip screen and the import screen.

## Boundaries crossed

- **Schema:** one new table, `photo_fetch`, one Alembic migration on the
  head left by #718 (`c8e1a4d7f2b6`). No existing table changes.
- **API contract (F4), additive:** `account_id` on the 402 body;
  `subscribed` on the `video_height` refusal; a new route,
  `GET /api/projects/{trip_id}/photo-fetches`; two keys in the catalogue's
  `limits`.
- **Behaviour changes:** a Polarsteps import stops at
  an account-level refusal; the import screen waits for pending fetches.

## Conventions

- No refusal is shown as raw exception text.
- Wording shown to someone who is not the payer is composed by the client
  (Decision 2), never the server's `detail`.
- Python tests run in the `vlo-pytest` container; Flutter tests in the
  Flutter test container. No `flutter build`.
- User-visible commits carry an English `Release-Note:` trailer.
- After any rebase or merge of `main`: `alembic heads` shows one head.

## Open decisions

- **O1 — wording** of the owner dialog, the import result and the banner:
  owner to confirm on validation.
- **O2 — the import screen waits** for background fetches (up to five
  minutes, with progress and a "Close" that leaves them running) instead of
  closing at once: orchestrator default; without it the result cannot say
  what was left out.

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
- **Context:** Decisions 1, 10. `subscribed` (added by #718: the constructor
  argument, the `ensure_*` call sites, the handler's "only when set" rule)
  is the example to follow field for field.
- **Do:**
  1. `QuotaExceeded(..., account_id: int | None = None)`; every raiser in
     Scope passes the id it measured.
  2. `_quota_handler` adds `account_id` when set. Move the building of the
     body's quota fields into one function, `quota_body(exc) -> dict`
     (without `request_id`), in `src/billing/entitlements.py` — importable
     from `src/` and `api/` alike — that U2 reuses (R2-6).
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
- **Not in scope:** which account each check measures; any message text.

### Wave 2

#### U2 — Record background photo fetches and report them

- **Goal:** The server knows which URL fetches are still running and which a
  plan left out, and says so in one read.
- **Scope:** `models/project_db.py` (the new model);
  `alembic/versions/<new>_add_photo_fetch.py`; `src/photos/photo_fetches.py`
  (new: create, finish, summary, sweep; or beside the existing photo
  helpers if `src/photos/` does not exist — follow the tree);
  `api/memories.py` (`queue_photo_from_url`, `_download_photo_from_url`,
  `resync_photos`, memory delete); `api/projects.py` (the new route; trip
  delete if rows are not removed by the memory delete path);
  `src/auth/account_deletion.py`; `api/router.py` (registering the daily
  sweep beside the existing sweeps, only if the route module does not own
  its own scheduling); `tests/test_photo_fetches.py` (new); existing tests
  only where the from-url route's new 402 or the owned-tables test require
  it.
- **Context:** Decisions 3, 4. `PlanGrant` and its migration
  `c8e1a4d7f2b6` (#718) are the example for a small table, its naming and
  its account-deletion entry (`tests/test_account_deletion_owned_tables.py`
  enforces it). `tests/test_over_plan.py`'s fixture (file-backed SQLite,
  the background fetch replaced by a recorder) is the example for route
  tests; here the background function is also called directly with a fake
  download. `quota_body` from U1 builds the `quota` object. The poster
  sweep (`tests/test_poster_sweep.py`) is the example for a sweep.
- **Do:**
  1. Model and migration (Decision 3): the unique constraint on
     (`memory_id`, `url_hash`), an index on `project_id`, and
     `sqlite_autoincrement` on the table (`DBProject`,
     `models/project_db.py:30–35`, is the example and says why). `url_hash` is a
     SHA-256 of the URL as posted.
  2. `queue_photo_from_url`: after the access check, write the `queued` row
     for (memory, URL), replacing an existing one by deleting it and
     inserting a new row, so the id changes; pass its id to the task.
     When `ensure_can_add` refuses, write the row as `left_out` (no size)
     in its own committed transaction, then let the 402 go out.
  3. `_download_photo_from_url`: on every exit path, finish the row it was
     given — delete it, or `left_out` on `QuotaExceeded`, with `bytes` taken from the
     caught refusal (`needed - used`: the stored size, which only
     `_save_photo_files` knows). A row id that no longer exists (replaced by a later
     post, or deleted) is not an error and nothing is recorded. The
     function keeps working when called without a row id.
  4. `resync_photos` leaves the rows alone. Memory delete, trip delete and
     account deletion remove them.
  5. `summary(sess, project_id, now)` → the shape of Decision 4, ignoring
     `queued` rows older than one hour and `left_out` rows older than
     thirty days; `quota` from the first `QuotaExceeded` raised by
     `ensure_can_add` for the trip, then by the storage check for the
     largest recorded size (one byte when none), passed through
     `quota_body`; absent when both pass.
  6. `GET /api/projects/{trip_id}/photo-fetches`: same access rule as
     reading the trip; `Cache-Control: no-store`.
  7. Daily sweep: delete `queued` rows older than a day and `left_out` rows
     older than thirty days.
- **Acceptance:** `tests/test_photo_fetches.py`: a queued fetch → `pending`
  1; stored → gone; duplicate → gone; download failure → gone; storage
  refusal in the task (the account has room for one byte but not for the
  photo) → `left_out` 1 with a `quota` for `storage` whose `needed` is the
  account's usage plus the photo's stored size — what a 402 for that photo
  carries — and whose `account_id` is the owner's, also when a companion
  asks; three concurrent refused fetches for one memory → 3; the same URL
  posted and refused again → still 1; a re-sync whose `ensure_can_add` is
  refused, and one after which no photo is re-posted, leave `left_out`
  unchanged; a re-post that is stored removes its row; an old task whose
  row was replaced changes nothing, also when that row was the only one in
  the table, and the new task's refusal is still recorded; an over-plan account → the route
  answers 402 and the summary reports that photo `left_out` with a `quota`;
  `quota` absent once the account has room for the largest left-out photo,
  while `left_out` stays; a `queued` row older than an hour and a
  `left_out` row older than thirty days are not counted and the sweep
  removes them; memory, trip and account deletion remove rows; a viewer can
  read the summary, a stranger gets what reading the trip gives them;
  upgrade → downgrade → upgrade of the migration on a database with data.
  `pytest tests/test_photo_fetches.py tests/test_over_plan.py
  tests/test_memory_photo_resync.py tests/test_memories_photo_order.py
  tests/test_alembic_migrations.py tests/test_account_deletion_owned_tables.py -q`
  passes; `alembic heads` shows one head; `pytest --collect-only -q`
  collects.

- **Not in scope:** journal photo fetches; other failure reasons; the
  Immich paths.

#### U3 — Client billing core: whose limit, video limits, the owner dialog

- **Goal:** The client knows whether a refusal is about the signed-in
  account, recommends a plan for video needs, and explains an owner's limit
  without selling.
- **Scope:** `flutter_client/lib/src/billing/billing_service.dart`,
  `upgrade_sheet.dart`, `plan_picker.dart`, one new file
  `owner_limit_dialog.dart`; tests under `flutter_client/test/billing/`.
- **Context:** Decisions 1, 2, 10. `subscribed` on `QuotaError` is the
  example for `accountId`. `plan_picker_test.dart`'s `_FakeBilling` and
  `_refusal()` are the test helpers.
- **Do:**
  1. `QuotaError.accountId` (`int?`), `QuotaError.fromJson(Map)` (so a
     summary's `quota` object parses like a 402 body), `bool
     isOwnAccount(int? myId)` — true when `accountId` is null or equals
     `myId`.
  2. `ownerLimitLine(QuotaError)` → the neutral line of Decision 2 for each
     resource (a fallback sentence for an unknown one);
     `showOwnerLimitDialog`.
  3. `PlanLimits`: `maxVideosPerMonth`, `maxVideoHeight` (nullable); `covers`
     handles `videos` and `video_height`; fix the stale doc comment on
     `QuotaError`.
  4. `showUpgradeSheet` returns `Future<bool>` (true when the user was sent
     to a purchase); for a refusal that is not about the signed-in account
     (`api.tokenUserId`) it shows the owner dialog and returns false.
     `maybeShowUpgradeSheet` keeps its contract.
- **Acceptance:** tests: parsing with and without `account_id`, from an
  exception and from a map; `isOwnAccount` in the three cases; the owner
  line for each resource, none containing "your plan"; `covers` for the two
  video resources, with and without the limits; the cheapest covering plan
  for a 1080p refusal on Free; the owner dialog (no picker, no server
  `detail`) for another account's refusal; the picker for one's own.
  `flutter analyze` clean; `flutter test test/billing` passes.
- **Not in scope:** any call site outside `billing/`.

### Wave 3

#### U4 — Every refused save inside a trip opens the sheet

- **Goal:** Creating or changing trip data that a plan refuses keeps the
  dialog and its input, shows no error banner, and opens the upgrade sheet
  once; a refused date edit is rolled back.
- **Scope:** `flutter_client/lib/src/projects/project_quota_mixin.dart`,
  `project_memory_crud_mixin.dart`, `project_journal_crud_mixin.dart`,
  `project_segment_crud_mixin.dart`, `project_people_crud_mixin.dart`,
  `project_notifier.dart` (`setTripDates` only), `memory_dialog.dart`,
  `journal_dialog.dart`, `segment_dialog.dart`, `person_form_dialog.dart`,
  `encounter_dialog.dart`, `people_screen.dart`, `gpx_import_dialog.dart`,
  `project_settings_screen.dart` (the date edit's call site),
  `flutter_client/lib/src/photos/photo_upgrade_screen.dart`; one new file
  for the shared helper beside `save_error_banner.dart`; their tests.
- **Context:** Decisions 8, 9. `memory_dialog.dart:280–291` (take the
  recorded refusal once, after the dialog's own work, then
  `maybeShowUpgradeSheet`) is the pattern being generalised.
  `test/billing/upload_quota_test.dart` is the example test for the mixin.
- **Do:**
  1. In each CRUD mixin's create and update paths, a `quota_exceeded`
     `ApiException` goes to `recordQuotaRefusal` and returns failure without
     setting `error`. `addSegment` / `updateSegment` get a result the dialog
     can read (follow how `createMemory` reports failure).
  2. The helper: given the notifier and a fallback message, after a failed
     save — a recorded refusal → open the sheet through
     `maybeShowUpgradeSheet` and return null (no banner); otherwise return
     `notifier.error ?? fallback`. Use it in the five dialogs; a refused
     save never pops the dialog. The memory and journal dialogs keep
     opening exactly one sheet when several photo uploads of one save are
     refused.
  3. `setTripDates`: keep the previous dates; on failure restore them and
     notify; the settings screen awaits it and uses the helper.
  4. `gpx_import_dialog.dart`: a `quota_exceeded` body opens the sheet and
     is not listed among the file's errors. `photo_upgrade_screen.dart`:
     after its replace loop, take the recorded refusal once and open the
     sheet.
- **Acceptance:** widget/notifier tests: for memory, journal entry, segment,
  person and encounter create (and memory/journal update for trip length) a
  402 `quota_exceeded` → one sheet, no error banner, the dialog still open
  with its input intact; a non-quota error → banner as before, no sheet; a
  refusal on another account → the owner dialog; three refused photo
  uploads in one memory save → one sheet; a refused date edit shows the old
  dates and one sheet, also when the settings screen is the only route; the
  GPX dialog and the photo-upgrade screen each open one sheet. The existing
  test `gpx_import_dialog_test.dart:996` changes with the behaviour: say so
  in the report. `flutter analyze` clean; `flutter test` passes.
- **Not in scope:** the Polarsteps and sync imports; photo polling (U5).

### Wave 4

#### U5 — Imports: stop, wait, say what was left out, complete

- **Goal:** A Polarsteps import that meets a plan limit stops, waits for
  its photos, says what was not imported, offers the upgrade, and can be
  completed without duplicates; the trip screen says so too.
- **Scope:** `flutter_client/lib/src/projects/polarsteps_import_notifier.dart`,
  `polarsteps_import_screen.dart`, `sync_import_notifier.dart`,
  `sync_import_dialog.dart`, `project_notifier.dart`
  (`startPhotoPolling` and one new read of the fetch summary only),
  `flutter_client/lib/src/api/` (one method for the new endpoint, where the
  project calls live), one new widget file `photos_left_out_banner.dart`,
  `app_screen.dart` and the trip-view screen (mounting the banner only);
  their tests.
- **Context:** Decisions 4, 6, 7. `_resumeAction` (notifier `:113,
  226–255`) is the example for an action offered after an interruption;
  `resyncStepPhotos` (merge) is the call "Complete the import" repeats per
  step, and it needs the step's `memory_id`, which only the steps listing
  (`selectTrip`, `?for_trip=`) fills; `TrialNotice` / `TrialNoticeSlot` (#718, `billing/trial_notice.dart`)
  is the example for a quiet banner fed by one read, silent on failure;
  `polarsteps_import_batch_failure_test.dart` and
  `projects/polarsteps_resync_test.dart` are the test examples;
  `strava_import_notifier.dart:28–34` is the example of a notifier exposing
  `quotaError` / `takeQuotaError`. U3's `QuotaError.fromJson`,
  `isOwnAccount`, `ownerLimitLine`.
- **Do:**
  1. Notifier: classify a step's failure — account-level quota
     (`projects`/`storage`, on the memory or on a photo post): record the
     `QuotaError`, start nothing further, let in-flight work finish;
     `trip_days`: record once, mark the step "outside the days the plan
     covers", continue; anything else: a readable reason through
     `apiErrorMessage`. Steps never started stay selected, with no failure
     entry.
  2. After the run: poll the fetch summary (3 s, up to 5 min, cancellable)
     while `pending > 0`; expose progress; then `left_out` and its `quota`.
     A 404 (older server) skips the wait. Still `pending` after five
     minutes → say that photos are still being fetched and stop waiting.
  3. Screen: progress while waiting, with "Close" (leaves fetches running);
     the result in words (Decision 6); then one sheet or owner dialog, from
     the recorded refusal or from the summary's `quota`; then "Complete the
     import" when steps were not imported or `left_out > 0` — also on
     a later visit, once a Polarsteps trip is selected and the summary
     says so. Completing: reload the steps listing while keeping the
     selection the user had (a reload that fails starts nothing and says
     so; the action stays); merge re-syncs, sequentially, for the steps
     whose memory has photos left out; then the normal import of the
     selected steps not imported.
  4. `ProjectNotifier`: photo polling reads the summary each tick and stops
     when `pending` is 0 (keeps today's limit as the ceiling; a 404 keeps
     today's behaviour); the last summary is exposed.
  5. `PhotosLeftOutBanner` on the trip screens (Decision 7): read on trip
     load and when polling ends; silent on failure; payer → "See plans" and
     "Complete the import"; an editor who is not the payer → the
     owner line and "Complete the import"; someone who cannot edit → no
     banner.
  6. `sync_import_notifier.dart`: an account-level refusal on a memory or a
     photo upload stops the loop and maps to `quotaError`; uploads check
     their status; `sync_import_dialog.dart` opens the sheet.
- **Acceptance:** notifier and widget tests with a mock client: the account
  already over plan → the first batch is refused, nothing further starts,
  the result counts steps not imported, no raw exception text anywhere, one
  sheet; storage running out during the photos (202s, then the summary
  reports `left_out` 4 with a `quota`) → the screen waits while `pending`,
  then says 4 photos were left out, one sheet, "Complete the import";
  completing, straight after the run, reloads the steps listing and then
  calls re-sync (merge) for exactly the steps of those memories and imports
  the not-imported steps that were selected — a step the user had
  deselected stays out; a failed reload starts nothing, says so and keeps
  the action; a second summary with nothing left out removes
  the action and the banner; `trip_days` refusals → the run continues and
  the steps are grouped under one line; a companion → the owner dialog and
  no `detail` text; an older server (404 on the summary, no `account_id`) →
  the flow completes with what the run itself saw; the trip screen's banner
  appears from the summary and its polling stops at `pending` 0; the sync
  dialog stops at the first account-level refusal and opens one sheet.
  `flutter analyze` clean; `flutter test` passes.
- **Not in scope:** batch size, re-sync modes, the server.

### Wave 5

#### U6 — Documents

- **Goal:** The billing reference and the launch checklist describe what a
  user sees at a limit.
- **Scope:** `docs/BILLING.md`; `docs/LAUNCH_QA.md`.
- **Context:** all Decisions; the "Over the plan" section of `BILLING.md`.
- **Do:** `BILLING.md`: `account_id`; the fetch table, its summary route
  and what the from-url route records; the import's stop, wait and complete behaviour; the
  owner dialog; the video limits in the catalogue; the three out-of-scope
  items of Decision 11. `LAUNCH_QA.md`: checks for a Polarsteps import that
  fills storage (waits, result, sheet, upgrade, complete, no duplicates;
  the banner on the trip screen), a companion refused on an owner's trip, a
  refused memory / segment / date edit, a 1080p refusal's recommended plan.
- **Acceptance:** `pytest tests/test_docs_layout.py
  tests/test_text_files_are_utf8.py tests/test_no_legacy_brand.py -q`.

## Definition of done

- No plan refusal is shown as raw text or lost: each opens the upgrade sheet
  for the account it concerns, or tells a companion — in words not written
  to the payer — that the limit is the owner's.
- A photo dropped for storage is recorded, reported on the import screen and
  the trip screen, and fetched by "Complete the import" once there is room,
  with no duplicate memory or photo.
- A Polarsteps import stops at an account-level refusal, waits for its
  photos, and says what it did not import.
- A refused save keeps its dialog and input; a refused date edit leaves the
  old dates on screen.
- One Alembic head; the full Python suite, `flutter analyze` and
  `flutter test` pass.
