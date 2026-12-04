# Trip screen follows a rename — Plan for #679

## Problem

An owner or co-owner who renames a trip in **Project settings** goes back to a
trip screen that still uses the old name. Every request that screen builds
from its URL then 404s: the owner saw it with video generation
(`POST /api/projects/{name}/video/plan -> 404: Project not found`), and had to
leave the trip and open it again. Exports, poster, imports, stats and the
manage → view toggle fail the same way. The viewport sync also writes the old
name back into the URL, so a browser reload lands on a 404. The last-opened
project is saved under the old name too, so the next app start fails to open
the trip.

## Current state

- Trips are addressed by `(owner, name)`; the client has no stable trip id
  (`flutter_client/lib/src/core/project_ref.dart`). The server rename
  (`PUT /api/projects/{name}`, `api/projects.py:564-600`) is correct and is not
  touched here.
- `ProjectNotifier.renameProject` (`project_notifier.dart:2559`) updates the
  notifier's `ref` to the new name. The trip screen's title already follows it
  (`app_screen.dart:802`).
- The settings screen is opened only from `AppScreen`, with `context.push`
  (`app_screen.dart:957` and `:1080`), and closes with a plain `context.pop()`
  (`project_settings_screen.dart:495`). The route under it is still
  `/app?project=<old name>`.
- `AppScreen` reads `widget.projectName` / `widget.projectRef` (from the URL,
  `app_router.dart:239-249`) at every request it builds: exports, video,
  poster, GPX and sync import, `_route()` sub-routes, the view toggle, the
  viewport sync (`app_screen.dart:180-197`).
- `context.replace` on `/app` with new query parameters keeps `AppScreen`'s
  State: the viewport sync already relies on it (comment at
  `app_screen.dart:98-101`).
- `VideoStatusNotifier` and `PosterStatusNotifier` keep the ref of a running
  job, and persist `(ref, jobId)` in SharedPreferences to resume it
  (`video_status_card.dart:93-139`, `poster_status_card.dart:121-160`).
- `saveLastOpenedProject` (`core/last_opened_project.dart:34`) is called only
  after a load (`app_screen.dart:278`, `view_screen.dart:313`).

## Decisions

- **D1 — The URL follows the rename, and the URL stays the trip screen's one
  source of the name.** After a successful rename, `AppScreen` replaces its own
  location with the new name. Every existing `widget.projectRef` read then
  becomes right with no change at its call site.
  *Rules out:* making `AppScreen` read the name from the notifier instead of
  its widget. That touches every call site, and the notifier is a singleton
  that can hold another trip during a load or an account change, so "which
  trip is this screen" would get a second source of truth.
- **D2 — The notifier records the rename; `AppScreen` follows it whenever it
  is the current route.** `ProjectNotifier.renameProject`, on success,
  records `(from, to)` and notifies. `AppScreen` reads the record and its own
  route's `isCurrent` (`ModalRoute.of(context)`) in `build`, so it rebuilds
  both when the record appears and when its route becomes current again. When
  its route is current and the record's `from` is this screen's trip (name
  and owner), it schedules, after the frame, a take of the record (which
  clears it) and a `context.replace` with `viewportSyncPath` (new name,
  current camera) — the mechanism the viewport sync already uses, so the
  camera and the screen's State survive. `load()` / `clear()` clear the
  record too, so an old rename never redirects a later visit to another trip
  that happens to have the old name.
  This does not depend on how settings was left or when the request answered:
  arrow, Android back, or the web browser's Back (which completes no push
  future, R2-2); before or after the request answers (R1-1). Because it acts
  only while `AppScreen` is current, the replace never swaps another page
  (R2-3). The settings screen itself does not change.
  *Rules out:* settings returning the new ref as its pop value (first draft):
  a pop before the request answers returns nothing (R1-1). Awaiting the push
  and then the request (second draft): browser Back never completes the push
  future (R2-2), and after the await `AppScreen` may not be on top (R2-3).
  Blocking Back while saving: the web browser's Back is not blocked by
  `PopScope`. The settings screen calling `context.go` itself: it does not
  know the camera or the screen it came from.
- **D2b — A rename applies only to the trip the notifier still holds**
  (R2-1). When the PUT answers and `this.ref` is no longer the ref the rename
  started from (name and owner), `renameProject` changes nothing locally,
  records nothing and returns null. The server rename has happened; the
  projects list shows it. Returning null sends the settings screen's `_save`
  down its existing refused-rename branch (`if (!mounted) return;` then a
  message), so it does not go on writing trip A's settings through a
  notifier that now holds trip B.
- **D3 — `AppScreen.didUpdateWidget` handles a changed name** (same owner,
  different name): saves the last-opened project under the new ref and
  retargets the video and poster status notifiers. Handling it there, not in
  `_followRename()`, covers any later path that changes the name in the URL.
- **D4 — The status notifiers get `retarget(from, to)`.** When the tracked job
  belongs to `from` (name and owner), they switch `_ref` to `to` and rewrite
  the persisted pending job. A job of another trip is left alone. The server
  addresses the job by trip name and job id, so polling must use the new name.
- **D5 — Guards, not handling, for the two edges the review found** (R1-2,
  R1-3, decided Guard): a `debugPrint` when `AppScreen`'s name changes without
  a rename the notifier knows about, and one when a notifier poll or the
  degraded-route check stops because the trip was renamed under it. No
  restart or recovery code.
- Settings opened with nothing under it gets no special handling: no user
  reaches a successful rename there (R1-4).

## Review envelope

REVIEW.md defaults apply. Client-only change; no new trust boundary, external
service or concurrency.

## Boundaries crossed

None. No API, schema, stored-data or export-format change. The persisted
pending-job entries keep their current JSON shape; only the name in them is
rewritten.

## Conventions

- Keep `widget.projectRef` as the screen's source of the name (D1); do not
  add a second one.
- Widget tests pump bounded frames, not `pumpAndSettle` (see
  `test/settings/project_settings_rename_conflict_test.dart`).
- Every changed behaviour gets a regression test that fails on today's code.

## Open decisions

- **Rename made elsewhere** (another device, another session, a co-owner):
  the screen still holds the old name and 404s until reopened, and an own
  trip has no stale-ref recovery (`stale_shared_ref.dart` covers shared trips
  only). Fixing that needs a stable trip id in the client (routes,
  last-opened, `ProjectRef`). Out of this plan; decide whether to open a
  follow-up issue before this ships.
- **Browser history on web**: the back button can still reach the
  `/app?project=<old name>` entry, as it does today for viewport-sync
  entries. Accepted unless the owner wants it handled here.

## Execution units

### Wave 1 (parallel)

#### U1 — Status notifiers can be retargeted

- **Goal:** `VideoStatusNotifier` and `PosterStatusNotifier` follow a trip
  rename for a running job.
- **Scope:** `flutter_client/lib/src/projects/video_status_card.dart`,
  `flutter_client/lib/src/projects/poster_status_card.dart`,
  `flutter_client/test/video_status_card_test.dart`,
  `flutter_client/test/poster_status_card_test.dart`.
- **Context:** read both notifiers' `start`, `resume`, `_poll` and the
  `_savePendingJob` / `_readPendingJob` helpers. Follow `resume`'s match on
  name and owner. Tests shaped like the existing ones in the two test files.
- **Do:**
  1. Add `Future<void> retarget(ProjectRef from, ProjectRef to)` to both.
     When the tracked `_ref` matches `from` by name and owner, set `_ref = to`.
     When the persisted pending job matches `from`, save it again under `to`
     with the same job id. Otherwise do nothing.
  2. Tests: a running job retargeted from `Trip` to `Alps` polls
     `/api/projects/Alps/...` next, and the persisted job resumes under
     `Alps`; a job of another trip is untouched; with no job, nothing happens.
- **Acceptance:** the new tests pass and fail without step 1;
  `flutter test test/video_status_card_test.dart test/poster_status_card_test.dart`.
- **Out of scope:** any change to polling, give-up or download behaviour.
- **Latitude:** none.
- **Escalate if:** a file outside Scope is needed; the poster and video
  notifiers turn out to persist the job differently from what is described
  here.
- **Depends on:** —

#### U2 — The notifier records a rename

- **Goal:** `ProjectNotifier` records a successful rename for `AppScreen` to
  take (D2), applies a rename only to the trip it still holds (D2b, R2-1), and
  logs polls dropped by a rename (D5, R1-3).
- **Scope:** `flutter_client/lib/src/projects/project_notifier.dart`, a new
  `flutter_client/test/project_notifier_rename_test.dart`.
- **Context:** `renameProject` (`project_notifier.dart:2559`), `load()` and
  `clear()` (where the other per-trip state is reset, `:2540-2556`),
  `_checkDegradedRouteUpgrade` (`:2708`) and the poll loop guard (`:3253`).
  Test with a `ProjectNotifier(ProjectService())` and the `api` global swapped
  for a `MockClient`, as `test/settings/project_settings_rename_conflict_test.dart`
  does.
- **Do:**
  1. R2-1: after the PUT answers, if `this.ref` no longer matches the ref the
     call started from by name and owner, change nothing, record nothing,
     notify nothing and return null. Same check in the error branch: do not
     set `error` on a notifier that now holds another trip.
  2. On success, record `({ProjectRef from, ProjectRef to})` (from = the ref
     before the rename) before `notifyListeners()`. Expose
     `ProjectRef? pendingRenameFrom` (the record's `from`, for `AppScreen`'s
     `select`) and `ProjectRef? takeRename(ProjectRef current)`: when a record
     exists and its `from` matches `current` by name and owner, clear it and
     return `to`; otherwise return null and leave it. `load()` and `clear()`
     clear the record.
  3. Guard (R1-3): in `_checkDegradedRouteUpgrade` and the poll loop, when the
     early return happens because `this.ref` has the same owner and a
     different name from the captured ref, `debugPrint` one line naming both.
     The return itself does not change.
  4. Tests: after a successful rename `takeRename(Trip)` returns `Alps` once
     and null the second time; `takeRename` of another trip returns null and
     keeps the record; a refused rename records nothing; `load()` clears the
     record. **R2-1:** rename `Trip` with a delayed PUT, `load(B)` before it
     answers, let it answer: `ref` is still `B`, no record, return null; a
     `saveDayMeta` / `saveLanguages` after that goes to `B`'s path, not
     `Alps`'s.
- **Acceptance:** `flutter test test/project_notifier_rename_test.dart`
  passes, and the R2-1 test and the record tests fail without steps 1-2;
  `test/settings/project_settings_rename_conflict_test.dart` still passes.
- **Out of scope:** restarting the degraded-route watch or any poll after a
  rename; any change to the settings screen.
- **Latitude:** none.
- **Escalate if:** a file outside Scope is needed; `load()` / `clear()` turn
  out not to be the only places the notifier switches trip.
- **Depends on:** —

### Wave 2

#### U3 — Trip screen follows the rename

- **Goal:** after a rename in settings, `AppScreen`'s URL, requests,
  last-opened project and status cards all use the new name, however
  settings was left (D1-D3, R1-1, R2-2, R2-3, R1-2 guard).
- **Scope:** `flutter_client/lib/src/projects/app_screen.dart`, a new
  `flutter_client/test/app_screen_rename_test.dart`.
- **Context:** `app_screen.dart` — `_onMapEvent` (the viewport sync to copy
  for the replace), `build`'s existing `context.select` calls (`:802-808`),
  `initState`'s `saveLastOpenedProject`. Test harness: follow
  `test/app_screen_remount_load_guard_test.dart` (fake `ProjectService`,
  `GoRouter` with `initialLocation`, bounded pumps).
- **Do:**
  1. In `build`, read `context.select((n) => n.pendingRenameFrom)` and
     `ModalRoute.of(context)?.isCurrent`. When the route is current and
     `pendingRenameFrom` matches `widget.projectRef` by name and owner,
     schedule `_followRename()` after the frame (once; a flag stops a second
     schedule before it runs). `_followRename()` re-checks `mounted` and
     `isCurrent`, then `final to = notifier.takeRename(widget.projectRef)`;
     when non-null, `context.replace(viewportSyncPath(basePath: '/app',
     projectName: to.name, ownerId: widget.ownerId, lat/lng/zoom from the
     camera))`, the camera read guarded as in the view toggle (`:855-861`).
     The settings pushes are not changed.
  2. Add `didUpdateWidget`: when `projectName` changed and `ownerId` did not,
     save the last-opened project under the notifier's ref (role resolved as
     in `initState`) and call `retarget(old, new)` on `_videoStatusNotifier`
     and `_posterStatusNotifier`. Guard (R1-2): when `notifier.ref?.name`
     differs from the new `widget.projectName`, `debugPrint` one line with the
     old name, the new name and the notifier's name. No other handling.
  3. Tests (new file), with the notifier holding `Trip` and a stub
     `/project-settings` route whose button calls `renameProject('Alps')` and
     pops: the location becomes `/app?project=Alps...`; `load()` was not
     called again; the manage → view toggle goes to `/view?project=Alps`; the
     last-opened project reads back as `Alps`. **R1-1:** the stub pops
     *before* a delayed PUT answers, and the location still ends on `Alps`.
     **R2-2:** instead of popping, the test leaves settings with
     `router.go('/app?project=Trip')` (the page list changes without the push
     future completing, as with browser Back), and the location ends on
     `Alps`. **R2-3:** settings left before a delayed PUT answers, a second
     route pushed from `AppScreen`, then the PUT answers: that route stays on
     top and untouched; popping it, the location ends on `Alps`. A close of
     settings with no rename leaves the location on `Trip`. One
     test that the reported request (video plan, through `fetchVideoPlan`
     with `widget.projectRef`) goes to `/api/projects/Alps/video/plan`, or,
     if driving the dialog is too heavy, that `widget.projectRef.name` is
     `Alps` after the replace — state which in the report.
- **Acceptance:** `flutter test test/app_screen_rename_test.dart` passes and
  fails on today's `app_screen.dart`; `test/app_screen_remount_load_guard_test.dart`
  and `test/app_screen_account_switch_test.dart` still pass.
- **Out of scope:** `ViewScreen` (it has no rename entry point and loads from
  its URL); renames made in another session (Open decisions); a stable trip
  id.
- **Latitude:** local design (test harness details only).
- **Escalate if:** a file outside Scope is needed; `context.replace` turns
  out to remount `AppScreen` (load count rises) — that breaks D2's premise;
  `AppScreen` does not rebuild when its route becomes current again (the
  R2-2 test shows it); U2's `pendingRenameFrom` / `takeRename` do not fit as
  described.
- **Depends on:** U1, U2.

## Definition of done

- Renaming a trip in settings and then creating a video, a poster, any export
  or an import works without leaving the trip; no request goes to the old
  name.
- The URL shows the new name right after settings closes, keeps the camera,
  and a browser reload opens the renamed trip.
- The manage → view toggle opens the renamed trip.
- The next app start reopens the renamed trip.
- A video or poster job running during the rename keeps reporting progress
  and can be downloaded.
- Leaving settings before the rename request answers (arrow, Android back,
  browser Back) still ends on the renamed trip once it succeeds (R1-1,
  R2-2); a page opened from the trip screen meanwhile is left alone (R2-3).
- A rename that answers after another trip was opened changes nothing on
  that other trip and writes none of the first trip's settings into it
  (R2-1).
- The R1-2 and R1-3 log lines are in place (device-only; see the ledger).
- Regression tests for each of the above where a widget test can reach it;
  full Flutter suite green in CI.
- Commit carries a `Release-Note:` trailer and `Closes #679`.
