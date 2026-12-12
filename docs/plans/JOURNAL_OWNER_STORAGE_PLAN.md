# Journal photos on the trip owner's storage — Plan for #726 and #727

## Problem

A trip has one owner and may have companions (#106). Every user keeps their
own journal in a trip, readable by them alone.

- **#726.** A companion's journal photo is written to the companion's folder
  and counted against the companion's storage (`api/journal.py:163-173`,
  `:509`, `:537`, `:599`), while the over-plan check on the same routes looks
  at the trip owner (`api/journal.py:495`, `:532`). Two accounts decide one
  upload. `docs/BILLING.md` "Whose allowance" says storage is the owner's
  without exception; only its "Known limits" list admits the journal case.
- A companion who leaves or is removed keeps their journal rows and files
  (`api/members.py:447-478` deletes the membership only). Nobody can reach
  them afterwards: `_get_owned_journal` needs access to the trip. The bytes
  stay counted for ever.
- The owner has no action on a companion's journal at all.
- **#727.** The Immich album-upgrade screen sends anyone to the plan page by
  its own route (`flutter_client/lib/src/photos/album_upgrade_screen.dart:58`,
  buttons at `:350` and `album_upgrade_widgets.dart:657`), whatever their
  role, instead of the shared limit feedback of #716 (upgrade sheet for the
  account whose limit it is, "the owner's plan is full" line for anyone else).

Found while delivering #716 (ledger `docs/reviews/LIMIT_FEEDBACK_PLAN.md`,
plan Decision 11).

## Current state

- Journal photo files: `data/users/<author>/journal/<journal_id>/`
  (`photo_folder`, `src/utils/photo_paths.py:30-33`). Memory photo files:
  `data/users/<owner>/memories/<id>/`, through `_owner_dir_id`
  (`api/memories.py:218-227`).
- The storage counter follows the folder a file is in
  (`src/billing/usage.py`: `record_written`, `unlink_and_record`,
  `reconcile_usage`). There is no per-row size.
- `DBJournalEntry.user_info_id` is the author; NULL is a legacy row of the
  owner (`models/project_db.py:472-523`).
- Album upgrade: a journal row's bytes go to the runner's folder, who is
  always the author (`src/photo_upgrade/apply_job.py:234-249`, `:494-497`;
  review folder `api/photo_upgrade.py:387-391`; scan `scan_job.py:321`). The
  summary's storage is the runner's (`api/photo_upgrade.py:313-316`, `:335`).
- Account deletion of a companion deletes their journal rows in other
  owners' trips and relies on `purge_user_files` for the files
  (`src/auth/account_deletion.py:801-805`, `:846-865`).
- The remove dialog tells the owner "Their journal entries stay private to
  them." (`flutter_client/lib/src/projects/travel_companions_section.dart:199-203`).

## Decisions

Owner decisions of 2026-12-12 are marked **(owner)**. The others are the
orchestrator's defaults, to be confirmed by the owner.

1. **(owner) A journal photo belongs to the trip owner's storage.** A trip
   belongs to its owner, so anything a companion adds goes into the owner's
   storage; the owner stays the one who pays for it and can remove it. The
   files move to `data/users/<owner>/journal/<journal_id>/`, the same rule as
   memories, and the storage check, the counter and the over-plan check all
   name the owner. Rules out: charging the author and pointing the over-plan
   check at the author too, which would let a companion fill a trip the
   owner cannot clean.
2. **(owner) A companion's journal goes when they go.** Leaving a trip, or
   being removed from it, deletes that user's journal entries in the trip and
   their photos. Rules out: keeping orphan rows that nobody can read or
   delete and that the owner now pays for.
3. **(owner) The owner can delete a companion's journal without reading
   it.** A new action on the companions list, for the strict owner only. It
   deletes every entry of that companion in the trip; it shows no entry, no
   count and no size beforehand. Co-owners do not get it: the storage is the
   owner's.
4. **(owner) No migration of existing data.** No companion has been added to
   any trip, so no journal photo sits in a folder other than its trip
   owner's. The deploy note carries a query that proves it on the box.
5. **Account deletion of a companion** deletes their journal photos from
   each trip owner's folder and gives the bytes back to that owner, through
   the same helper as Decision 2.
6. **Album upgrade follows the folder.** A journal row's replacement bytes
   are written to, and counted in, the trip owner's folder; the storage
   figure of a scan's summary is the trip owner's; the Immich connection
   stays the runner's. Who may scan and apply is unchanged (the author, for
   their own entries).
7. **#727: the album-upgrade screen uses the shared limit feedback.** The
   summary says whose storage it is (`storage.account_id`). The two "Upgrade
   your plan" buttons become: for that account, the upgrade sheet
   (`showUpgradeSheet`); for anyone else, the owner line
   (`ownerLimitLine` / `showOwnerLimitDialog`). No private route to the plan
   page remains on that screen.
8. **Deleting a trip deletes its photo files.** Today it deletes the rows
   and leaves every file (`src/project/repo_core.py:438`, `:445`), counted
   for ever. Until now those were the owner's own bytes; after Decision 1
   they include companions' private journal photos, in the owner's folder,
   with no route left to remove them. So the trip's memory and journal
   photo folders are removed with it and the bytes given back to the owner.
   Rules out: filing it as a later issue while this plan makes it worse.
9. **Two pull requests**, one per issue. #727 is stacked on #726 because its
   figure is only right once journal bytes are the owner's.

## Review envelope

REVIEW.md defaults apply, with these additions.

- **Concurrency.** A member being removed, leaving, or deleting their
  account, or the owner deleting the trip, while a member writes to their
  journal is inside the envelope, for every writer: creating an entry, uploading, replacing or
  fetching a photo from a URL, and the album-upgrade apply job, which may
  run in a worker process. After both finish there is no journal row of
  that user in the trip and no photo file of theirs in the owner's folder
  that no row names. The storage counter is held to the tolerance
  `src/billing/usage.py:8-13` states: it may be off by a photo until the
  nightly reconcile.
- **Existing data.** No deployment holds a journal entry whose author is not
  the trip's owner with photos (owner, 2026-12-12). A finding that needs
  such a row from before this change is outside the envelope.
- **Encryption.** Companions cannot join an encrypted owner's trip and an
  owner with companions cannot turn encryption on, so the owner's folder
  never holds a companion's files of an encrypted trip. An encrypted
  companion's journal text is ciphertext under their own key; deleting it
  needs no key.

## Boundaries crossed

- **Stored data.** The folder of a journal photo whose author is not the
  owner changes from the author's to the owner's. No such file exists
  (Decision 4). Owner-authored and legacy NULL-author entries do not move.
- **API, behaviour.** `DELETE /api/projects/{trip_id}/members/{user_id}` now
  also deletes that user's journal in the trip. An installed app from before
  this change still tells the owner "Their journal entries stay private to
  them." while the server deletes them. Accepted: there are no companions
  yet and the apps are not publicly released; the text is corrected in the
  same delivery.
- **API, new.** `DELETE /api/projects/{trip_id}/members/{user_id}/journal`
  (owner only), 200 with `{"deleted": <n>}`.
- **API, additive.** The album-upgrade summary's `storage` object gains
  `account_id`. A client that does not know it ignores it; a new client on
  an older server reads its absence as its own account, the convention #716
  set for `account_id`.
- **API, behaviour.** A 402 for storage on a journal photo route now carries
  the owner's `account_id` and figures.
- Schema and export format: none.

## Conventions

- The folder of a journal photo is always computed from the trip's owner,
  through one helper; no route passes `current_user["sub"]` to a path or to
  a storage function for a journal photo.
- Every writer that deletes journal rows advances the trip's `lock_version`
  in SQL before it touches item rows, as the existing account-deletion code
  does (`src/auth/account_deletion.py:846-857`).
- Files are unlinked after the commit that deleted their rows, with
  `unlink_and_record(<owner id>, ...)`, never before.
- Python tests run in the `vlo-pytest` container; Flutter checks in the
  `traxjourney-flutter-3.50.1-tests` container. Every new test is shown to
  fail on the code before the change.
- User-visible commits carry an English `Release-Note:` trailer.

## Open decisions

- **O1 — Should the owner see how much of their storage each companion's
  journal uses?** Decision 3 shows nothing. A size per companion would help
  an owner whose storage is full choose whom to ask, at the cost of telling
  the owner how much a companion writes. Not needed to deliver; to be
  decided by the owner afterwards.

## Execution units

### Wave 1

#### U1 — Journal photos are stored in, and counted against, the trip owner's folder

- **Goal:** every journal photo route reads, writes, counts and checks
  quota in the trip owner's folder.
- **Scope:** `api/journal.py`, `api/project_transfer.py` (the ZIP export's
  journal photo folder only), `scripts/immich_upgrade_probe.py` (its
  journal folder only), `tests/test_journal_owner_storage.py` (new),
  `tests/test_export_zip_full_format.py`,
  `tests/test_journal_per_user.py`, `tests/test_journal.py`,
  `tests/test_quota_enforcement.py`, `tests/test_quota_account_id.py`,
  `docs/BILLING.md`.
- **Context:** `api/memories.py:218-227` (`_owner_dir_id`) and how the
  memory routes use it (`:902-919`, `:947-950`, `:1108-1124`) are the
  example to follow. In `api/journal.py` the author is passed at `:168`,
  `:190`, `:457-458`, `:509`, `:511`, `:537`, `:568-569`, `:599`, `:632`,
  `:652`. Read `src/billing/usage.py` (`record_written`,
  `unlink_and_record`) and `src/billing/entitlements.py:311-328`.
- **Do:**
  1. Add a helper in `api/journal.py` that returns the trip owner's id for a
     journal row (as `_owner_dir_id` does for a memory) and use it at every
     site above: upload, from-URL (the background task receives the owner's
     id, resolved in the request), replace, delete entry, delete photo,
     serve photo and thumbnail, reorder if it touches files.
  2. `_save_photo_files` checks `ensure_storage_quota` for the owner and
     records the bytes for the owner; fix its comment.
  3. The ZIP export reads a journal entry's photos from the caller's
     folder (`api/project_transfer.py:988-992`, "a journal photo lives
     under its author: the caller"); read them from the trip owner's.
     Same for `scripts/immich_upgrade_probe.py:230`. Before finishing,
     grep `photo_folder(` and `"journal"` across `api/`, `src/` and
     `scripts/` and report every remaining site that keys a journal
     photo on anything but the trip owner (those under
     `src/photo_upgrade/`, `api/photo_upgrade.py`, `api/members.py` and
     `src/auth/` belong to U2 and U3).
  4. `docs/BILLING.md`: "Whose allowance" names journal photos beside
     memory photos; remove the first bullet of "Known limits" (journal
     photos stored against the author).
- **Acceptance:** in `tests/test_journal_owner_storage.py`, each run through
  the routes with an owner and a companion (editor):
  - a companion's uploaded journal photo is on disk under
    `users/<owner>/journal/<id>/`, the owner's `storage_bytes` grew by its
    size and the companion's did not change;
  - the companion can fetch the photo and its thumbnail; the owner and a
    second companion get the refusal they get today;
  - with the owner's storage full, the companion's upload is refused 402
    with the owner's `account_id`; with the companion's own storage full and
    the owner's not, it succeeds;
  - from-URL: same folder and same counter as upload;
  - replace: the growth is checked against and counted for the owner;
  - deleting the photo, and deleting the entry, remove the files and give
    the bytes back to the owner;
  - an owner's own entry and a legacy NULL-author entry behave as before
    (same folder as today);
  - a companion's ZIP export of the trip holds the photo files of their
    own journal entries (`tests/test_export_zip_full_format.py:233-267`
    asserts the owner's folder).
  `pytest tests/test_journal_owner_storage.py tests/test_export_zip_full_format.py tests/test_journal.py tests/test_journal_per_user.py tests/test_quota_enforcement.py tests/test_quota_account_id.py tests/test_over_plan.py tests/test_photo_path_containment.py -q` passes.
- **Out of scope:** member removal, account deletion, trip deletion, album
  upgrade (`src/photo_upgrade/`, `api/photo_upgrade.py`,
  `api/photo_replace.py`),
  a `photo_fetch` record for journal from-URL refusals, any data migration.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed (X3); `replace_photo_bytes`
  cannot take the owner's id through its existing `owner_dir` parameter; a
  journal route turns out to resolve its folder somewhere other than
  `api/journal.py`.
- **Depends on:** —

### Wave 2

#### U2 — A companion's journal is deleted when they leave, are removed, delete their account, or the owner asks

- **Goal:** one helper deletes a user's journal in a trip, rows and files,
  and the three departures and the new owner route call it.
- **Scope:** `src/project/member_journal.py` (new), `api/members.py`,
  `api/journal.py` (`create_journal` only), `src/auth/account_deletion.py`, `tests/test_member_journal_removal.py`
  (new), `tests/test_project_members.py`, `tests/test_companion_roles.py`,
  `tests/test_account_deletion.py`, `docs/BILLING.md` (one sentence under
  "Whose allowance").
- **Context:** `api/members.py:447-478` (`remove_member`);
  `src/auth/account_deletion.py:798-865` is the example for deleting
  journal rows of one author in other owners' trips with the lock bump;
  `api/journal.py`'s delete-entry route for the file removal after commit;
  memory note: every project writer advances `lock_version` in SQL before
  item rows.
- **Do:**
  1. `src/project/member_journal.py`: a function that, inside the caller's
     session, first advances the trip's `lock_version` in SQL (which takes
     the database's write lock), and only then selects the author's
     `DBJournalEntry` rows in the trip, deletes them with their
     `DBProjectItem` rows, and returns the number of entries and their
     ids; and a function for use after the commit that removes each
     deleted entry's folder under the owner — every file found on disk
     there, not a photo list read earlier — and counts the bytes back to
     the owner. Reading the rows before the bump, as
     `account_deletion.py:803-865` does, leaves a window in which a photo
     writer commits a new name the helper never sees; a writer that
     commits after the helper finds its row gone and removes its own file
     (`api/journal.py:228-231`, `api/photo_replace.py:152-156`). The
     helper never takes `photo_lock` while its transaction is open: every
     photo writer takes `photo_lock` first and the write lock second
     (`api/journal.py:220-222`), and the reverse order here would stall
     both until the 30 s busy timeout. `photo_lock` is taken per entry
     only around the folder removal after the commit, when no write lock
     is held. An author id equal to the trip owner's is
     refused (the owner's journal, legacy NULL rows included, is never
     deleted by this path).
  2. `remove_member`: call it in the same transaction as the membership
     delete, for both a removal and a leave; unlink after the commit.
  3. New route `DELETE /{trip_id}/members/{user_id}/journal`: strict owner
     only (`require_role(..., "owner")`), 404 when `user_id` is not a member
     of the trip, 400 when it is the owner's own id; returns
     `{"deleted": n}`; busts the project cache.
  4. Account deletion: the authored entries in other owners' trips have
     their files in those owners' folders now; delete them through the
     helper (bump first, then read), and remove the folders after the
     commit, counted for each owner. Correct the comment at `:801-802`.
  5. `create_journal` (`api/journal.py:306-404`) checks membership once,
     before its write transaction: a removal that commits between that
     check and the insert leaves an entry of a non-member that nobody can
     read or delete. Check again that the author is still the owner or a
     member after the first write of the transaction (when the write lock
     is held) and refuse with the status the route gives a non-member,
     writing nothing.
- **Acceptance:** in `tests/test_member_journal_removal.py`:
  - a companion with two entries and photos leaves → no `DBJournalEntry` of
    theirs in the trip, no item row naming one, the files are gone from the
    owner's folder, the owner's `storage_bytes` is back to its value before
    the uploads, and the trip's `lock_version` advanced;
  - the same when the owner removes them, and when a co-owner removes an
    editor;
  - the owner's own entries and another companion's entries and files are
    untouched in each case;
  - the owner route deletes a member's journal and leaves the membership;
    a co-owner, an editor and the companion themself get 403; a user who is
    not a member gives 404; the owner's own id gives 400;
  - deleting a companion's account removes their photo files from the
    owner's folder and gives the bytes back to the owner;
  - a removal whose file unlink raises still removes the membership and
    the rows (the nightly reconcile settles the counter);
  - a create whose author's membership is deleted between the route's
    access check and its insert writes no journal row and no item row
    (drive the interleaving with a hook on the session, not with threads);
  - a photo name committed to an entry after the route's access check and
    before the helper's bump is removed from disk with the entry; and a
    file placed in the entry's folder that no list names is removed too;
  - with an entry's `photo_lock` held by another thread, the helper's
    transaction still commits (it does not wait for that lock), and the
    folder removal runs once the lock is released.
  `pytest tests/test_member_journal_removal.py tests/test_project_members.py tests/test_companion_roles.py tests/test_companion_e2e.py tests/test_account_deletion.py tests/test_journal_per_user.py -q`
  passes, and `pytest --collect-only -q tests/` collects.
- **Out of scope:** trip deletion's files (U6); the owner's own account
  deletion; scans of a removed companion (already handled,
  `tests/test_photo_upgrade_api.py:586`); any client change.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed (X3); a photo writer can
  leave a file behind when the row was deleted under it (report the
  sequence instead of patching the writer).
- **Depends on:** U1

#### U3 — Album upgrade writes a journal row's bytes to the trip owner's folder

- **Goal:** scan, review, apply and recovery of a journal row use the trip
  owner's folder and storage; the summary's storage is the owner's.
- **Scope:** `src/photo_upgrade/apply_job.py`,
  `src/photo_upgrade/scan_job.py`, `api/photo_upgrade.py`,
  `tests/test_photo_upgrade_apply_job.py`, `tests/test_photo_upgrade_api.py`,
  `tests/test_photo_upgrade_scan_job.py` if it exists.
- **Context:** `apply_job.py:234-249` (`owner_dir = runner` for a journal
  row, `project.user_info_id` for a memory row — make the journal branch do
  what the memory branch does), `:494-497`, `scan_job.py:321`,
  `api/photo_upgrade.py:313-316`, `:335`, `:387-391`.
  `docs/plans/IMMICH_ALBUM_UPGRADE_PLAN.md:135-144` (D3) describes the rule
  being changed.
- **Do:** switch each of those sites to the trip owner's id; keep the
  author check and the runner's Immich connection as they are; rewrite the
  tests that assert the runner's folder (`test_photo_upgrade_apply_job.py:899`,
  `:676`) to assert the owner's, without weakening what else they check.
- **Acceptance:** a companion applies an upgrade to their own journal photo
  → the new file is under `users/<owner>/journal/<id>/`, the owner's counter
  moved by the difference and the companion's did not; with the owner's
  storage full the apply stops with `storage_full`; recovery after a crash
  finds the file in the owner's folder; the summary's storage figures are
  the owner's for a scan run by a companion.
  `pytest tests/test_photo_upgrade_apply_job.py tests/test_photo_upgrade_api.py -q`
  and every other `tests/test_photo_upgrade*.py` pass.
- **Out of scope:** `storage.account_id` in the summary (U5); who may scan;
  the client.
- **Latitude:** none.
- **Escalate if:** a file outside Scope is needed (X3); a site reads the
  folder from somewhere this unit does not list.
- **Depends on:** U1

#### U6 — Deleting a trip deletes its photo files

- **Goal:** after a trip is deleted, none of its memory or journal photo
  files remain in the owner's folder and the owner's counter has dropped
  by their size.
- **Scope:** `api/projects.py` (the delete-trip route only),
  `src/project/repo_core.py` (`delete_project` only),
  `tests/test_trip_delete_photo_files.py` (new).
- **Context:** `api/projects.py:1162-1200`,
  `src/project/repo_core.py:423-481` (comments "photos on disk are left —
  no user_id available here" at `:438`, `:445`). `src/billing/usage.py`
  (`unlink_and_record`, `_inside_user_dir`), `src/utils/photo_paths.py`.
  The delete-entry route in `api/journal.py` is the example for "rows in
  the transaction, files after the commit".
- **Do:** `delete_project` returns (or the route collects before calling
  it) the ids of the trip's memories and journal entries; after the
  commit the route removes each one's folder under the owner —
  `users/<owner>/memories/<id>/` and `users/<owner>/journal/<id>/`, every
  file found there — and counts the bytes back to the owner. A failure
  to remove files is logged by type and does not undo the deletion.
  Update the two comments.
- **Acceptance:** in `tests/test_trip_delete_photo_files.py`: a trip with a
  memory photo, an owner journal photo and (placed directly in the
  owner's journal folder for an entry authored by a companion) a
  companion journal photo is deleted → the three folders are gone, the
  owner's `storage_bytes` is back to its value before the uploads, and
  another trip's photos are untouched; a failing unlink still deletes
  the trip and answers as today.
  `pytest tests/test_trip_delete_photo_files.py tests/test_usage_accounting.py -q`
  and every test file that deletes a trip (`grep -l "delete_project\|DELETE.*projects" tests/`) pass.
- **Out of scope:** account deletion (`purge_user_files` already removes
  the owner's whole folder); people avatars; videos; share tiles.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed (X3); a caller of
  `delete_project` other than the route exists and would need the same
  cleanup.
- **Depends on:** U1

### Wave 3

#### U4 — The companions list says what leaving deletes, and gives the owner the journal action

- **Goal:** the remove and leave dialogs state that the journal is deleted,
  and the owner can delete a companion's journal from the list.
- **Scope:** `flutter_client/lib/src/projects/travel_companions_section.dart`,
  the members service file it calls (one new method),
  `flutter_client/test/travel_companions_section_test.dart`.
- **Context:** `travel_companions_section.dart:199-203` (remove dialog),
  `:229-282` (leave flow), `:321-335` (role gating). Follow the existing
  remove action for the dialog, the service call and the error path.
  Design tokens: `design_tokens.dart`.
- **Do:**
  1. Remove dialog: replace "Their journal entries stay private to them."
     with "Their journal entries and photos in this trip are deleted."
  2. Leave dialog: add "Your journal entries and photos in this trip are
     deleted."
  3. For the strict owner, a per-companion action "Delete journal", with a
     confirmation: title "Delete {name}'s journal?", body "Their journal
     entries and photos in this trip are deleted for good. You cannot read
     them first.", destructive button "Delete". On success a snackbar:
     "Journal deleted." (the same text when the count is zero). It calls
     `DELETE …/members/{id}/journal`.
- **Acceptance:** widget tests: both dialogs show the new sentences; the
  action is offered to the owner and not to a co-owner, editor or viewer;
  confirming calls the service once with the member's id; cancelling calls
  nothing; a failing call shows the section's existing error feedback.
  `flutter analyze` on the changed paths is clean and
  `flutter test test/travel_companions_section_test.dart` passes.
- **Out of scope:** showing counts or sizes (O1); any other screen.
- **Latitude:** local design (placement of the action in the row's
  existing menu or buttons).
- **Escalate if:** a file outside Scope is needed (X3).
- **Depends on:** U2

#### U5 — The album-upgrade screen uses the shared limit feedback (#727, second pull request)

- **Goal:** the storage figure of a scan says whose it is, and the two
  "Upgrade your plan" buttons open the upgrade sheet for that account or
  the owner line for anyone else.
- **Scope:** `api/photo_upgrade.py` (the summary's `storage` object only),
  `tests/test_photo_upgrade_api.py`,
  `flutter_client/lib/src/photos/album_upgrade_screen.dart`,
  `flutter_client/lib/src/photos/album_upgrade_widgets.dart`,
  `flutter_client/lib/src/photos/album_upgrade_service.dart`,
  `flutter_client/test/photos/album_upgrade_screen_test.dart`,
  `flutter_client/test/photos/album_upgrade_service_test.dart`,
  `docs/BILLING.md` (remove the "album-upgrade banner" bullet of "Known
  limits").
- **Context:** `flutter_client/lib/src/billing/upgrade_sheet.dart:24-63`
  (`showUpgradeSheet` already sends a refusal about another account to the
  owner dialog), `owner_limit_dialog.dart:17-65`,
  `billing_service.dart:393-441` (`QuotaError`, `isOwnAccount`), and
  `journal_dialog.dart:249-252` as a call site to follow.
  `album_upgrade_screen.dart:58`, `:118`, `:326-372`;
  `album_upgrade_widgets.dart:615-680`.
- **Do:**
  1. Server: `storage` in the summary gains `account_id`, the id of the
     account the figures belong to.
  2. Client: parse it (absent → the caller's own account). Replace
     `_openPlan` and both buttons: build the storage `QuotaError` from the
     summary's figures and account and hand it to `showUpgradeSheet`. When
     the account is not the caller's, the button's label is not "Upgrade
     your plan": show the owner line (`ownerLimitLine`) as text instead of
     a button to the plan page. Remove the screen's own use of
     `kPlanRoute`.
- **Acceptance:** server test: the summary's `storage.account_id` is the
  trip owner's for a scan run by the owner and for one run by a companion.
  Widget tests: over storage as the owner → the button opens the upgrade
  sheet and no navigation to the plan route happens directly; over storage
  as a companion → no upgrade button, the owner line is shown; the same two
  cases for an apply stopped with `storage_full`; a summary without
  `account_id` behaves as the owner case.
  `flutter analyze` on the changed paths is clean;
  `flutter test test/photos` passes;
  `pytest tests/test_photo_upgrade_api.py -q` passes.
- **Out of scope:** the upgrade sheet and owner dialog themselves; other
  screens' routes to the plan page.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed (X3); `QuotaError` cannot
  be built for storage without a server refusal.
- **Depends on:** U3

## Definition of done

- A journal photo, whoever wrote the entry, is a file in the trip owner's
  folder, counted in the owner's storage, checked against the owner's plan.
- After a companion leaves, is removed or deletes their account, no journal
  row or photo file of theirs remains in the trip, and the owner's storage
  figure has dropped by what they used.
- After a trip is deleted, none of its photo files remain.
- The owner can delete a companion's journal from the companions list and
  cannot read it.
- The album-upgrade screen has no route of its own to the plan page.
- `docs/BILLING.md` "Known limits" no longer lists either issue.
- Full `pytest`, `flutter analyze` and `flutter test` pass.
- Deploy note written in the pull request: the query
  `SELECT count(*) FROM journalentry j JOIN project p ON p.id = j.project_id WHERE j.user_info_id IS NOT NULL AND j.user_info_id != p.user_info_id AND j.photos_json NOT IN ('', '[]')`
  must return 0 on the box before deploying.
