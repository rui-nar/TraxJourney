# Review ledger — Trips addressed by a permanent id (#681)

Subject: docs/plans/TRIP_ID_PLAN.md
Envelope: plan §Review envelope (REVIEW.md defaults, E5 suspended by owner decision)

## Round 1 — 2026-12-04, reviewed at 0fddef9c

### R1-1 — Screens opened from `?trip=<id>` lose the trip's owner; imports encrypt a shared trip's memories under the companion's key
- Trigger: a companion (editor) with an unlocked encrypted account opens /polarsteps-import?trip=<id> or the sync-import dialog on a trip whose owner is also encrypted, and imports steps → memory name and description stored as envelopes under the companion's key, unreadable by the owner and other members, nothing reported (refused per step if the owner is not encrypted; import refuses to start if the companion's key is locked)
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=expensive, fix=M/shared, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (D9b, D14; U1, U2, U4, U5)

### R1-2 — The Polarsteps steps query becomes `trip_id` on a route whose path parameter is already `trip_id`, and a mismatch is swallowed
- Trigger: U9 picks another query name or reuses the path value while U4 sends ?trip_id=<hex> → resolver error swallowed (`proj = None`), every step shows already_imported=false; re-importing is harmless (create_memory dedups by step id / name+date)
- Scores: trigger=plausible, impact=degraded-ux (triager corrected from silent-wrong), detect=silent, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Guard (D9)
- Revisit when: —
- Guard: Conventions name the query explicitly (FastAPI alias); U9 Acceptance test that an imported step comes back already_imported=true through that query; `_log.warning` in the `except HTTPException: proj = None` branch with user id and the query value
- Override: —
- Outcome: guard planned (Conventions `for_trip`; U6 step 4 and its test)

### R1-3 — Wave 3 units cannot each be green and still integrate: server test files mix routes owned by different units
- Trigger: U6 and U7 run in parallel worktrees; tests/test_activity_ownership.py needs /activities (U7) by id and /meta (U6) by name to pass → each unit green, integrated branch fails, fix in no unit's Scope; or both edit the same file and conflict
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (wave 3 is one unit, U6; cleanup renumbered U7)

### R1-4 — U3 makes `project_exists` take a project id, but all five callers ask whether a name is taken
- Trigger: U3 implementer converts project_exists as instructed → create and rename name checks break or are dropped; U10's "escalate if a name lookup has another use than import's on_conflict" fires on create and rename
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (U3 step 1 `name_taken`; U7 step 2)

## Round 2 — 2026-12-04, reviewed at b896ca1e (fixes since 0fddef9c)

### R2-1 — U2 deletes `resolveRoleFor` in wave 1, but two callers are in files only U4 (wave 2) may touch
- Trigger: U2 implementer deletes resolveRoleFor as instructed → flutter analyze fails on polarsteps_import_notifier.dart:249 and sync_import_notifier.dart:120 (U4's files) → U2 escalates, or patches the two `owned =` lines that pick the encrypting key with no instruction or test
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (U2 keeps resolveRoleFor; U4 step 3 deletes it, project_ref.dart added to U4 Scope)

### R2-2 — The restructure dropped `api/project_shared.py` from cleanup; its name-based wrapper belongs to no unit and U7's grep cannot pass
- Trigger: U7 runs `grep resolve_project|OwnerParam api src` → matches project_shared.py:19 (import) and :28-29 (uncalled `_get_project_row` wrapper) → file not in U7 Scope → X3 escalation in the last unit
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (U3 step 5 deletes the wrapper; U6 step 2 and U7 step 1 corrected)

### R2-3 — Post-import reloads pass the URL-built ref, so a known owner and role go back to unknown on each reload
- Trigger: an owner finishes a GPX/Strava/Polarsteps/album import → screen calls notifier.load(widget.projectRef) → load() sets ref to the URL-built ref with unknown owner/role → owner controls drop to least-privileged until /meta answers; an encrypted owner's memory save in that window is refused 409
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local (caller-side fix), confidence=verified (triager)
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (U2 step 1 post-import reloads use the notifier ref for the same trip id; U2 test)

## Round 3 — 2026-12-04, reviewed at 97ee8a14 (fixes since b896ca1e)

### R3-1 — The resolveRoleFor grep landed in U2 (which keeps the method) and U3 (a server unit), and split U2's `?project=` grep
- Trigger: U2 implementer runs its acceptance greps → `resolveRoleFor` must find nothing while U2 keeps the method → U2 can never pass, escalates or deletes it (reintroducing R2-1); the `?project=` grep is no longer runnable. U3 runs a client grep before U4 lands → X3
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (U2 `?project=` grep restored; misplaced resolveRoleFor greps removed from U2 and U3)

### R3-2 — U4's `resolveRoleFor` grep also matches a comment in project_notifier.dart, a U5 file
- Trigger: U4 deletes the method and its last two callers, runs the grep → the comment at project_notifier.dart:1383 matches → X3 escalation, or U4 edits the block U5 rewrites in parallel → merge conflict
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (U4 grep counts code uses only; U5 step 5 rewords the comment)

### R3-3 — The post-import reload list omits the sync-import dialog's reload (app_screen.dart:752)
- Trigger: U2 removes resolveRoleFor at app_screen.dart:737-738 and leaves load() at :752 on the URL-built ref → owner closes the sync-import dialog → owner controls drop to least-privileged until /meta answers
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Defer (D10)
- Revisit when: U2's diff shows the sync-dialog reload (app_screen.dart ~752) using anything other than notifier.ref for the same trip id — check during U2 verification
- Guard: —
- Override: user: Fix now — one more line on the R2-3 list
- Outcome: fixed in plan (app_screen.dart:752 added to U2 step 1 reload list)

## Round 4 — 2026-12-04, reviewed at ec46e29f (fixes since 97ee8a14; owner-authorised 4th round)

### R4-1 — U2's restored `'project':\|?project=` grep also matches the activity CAS bodies in encryption_migration.dart, a U4 file
- Trigger: U2 implementer runs the grep → `'project': tripName` at encryption_migration.dart:569, 645, 884, 900 match; file only in U4's Scope → U2 escalates, or edits U4's CAS bodies with no test
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (U2 grep excludes encryption_migration.dart, which is U4's)

Found by the orchestrator running every unit's acceptance grep against the code (triage-only mode):

### R4-2 — The log-level allowlist in api/middleware.py names poster polling by its `{name}` template; no unit owns the file
- Trigger: U6 renames the poster route parameter to {trip_id} → route_template() returns '/api/projects/{trip_id}/poster/{job_id}', not in DEBUG_ROUTE_TEMPLATES → every poster poll logs at INFO again; also tests/test_metrics_endpoint.py:149, tests/test_request_context.py:245, docs/METRICS.md:68, docs/LOGGING.md:88 cite the `{name}` template
- Scores: trigger=concrete, impact=maintainability (triager corrected from degraded-ux), detect=logged, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (U6 Scope + step 5: middleware allowlist, two tests, METRICS/LOGGING docs; DEBUG-level test)

### R4-3 — U6's `{name}` acceptance grep can never pass: it matches f-strings and docstrings that are not routes
- Trigger: U6 converts every route, runs the grep → still matches api/activities.py:2074 (validator field-name f-string), api/projects.py:111 (name-taken 409 message, kept by D8) and docstring route lists → U6 escalates or rewrites unrelated code
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (U6 grep limited to route decorators; step 6 docstring route lists)

## Unit review U1, round 1 — 2026-12-05, reviewed at 0319d8f9 (DELIVERY.md §5 point 3)

### U1R1-1 — The import response re-reads the trip by name after the commit; a rename or delete in that window fails a committed import and a ZIP import never places its photos
- Trigger: an owner runs a ZIP import with on_conflict=replace on "Alps" while a co-owner renames (or the owner deletes) that trip, committing between replace_project's commit and the `_trip_id` select → `.one()` raises → 500 although the replace committed; staged photos deleted unplaced, rows name photos with no file, replaced photos' files not removed, cache not busted
- Scores: trigger=plausible, impact=data-loss, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (d93d0631; complete fix in U3 step 7)

## Unit review U1, round 2 — 2026-12-05, reviewed at d93d0631 (fix only)

No findings.

## Unit review U4, round 1 — 2026-12-05, reviewed at 5b30a75c (DELIVERY.md §5 point 3)

Envelope question raised: does D9b's "nothing decides encryption from an unknown owner" cover the catch-up's write-back on a trip whose /meta already says caller_role != owner — may the repair be gated on the server-given role instead of the owner id? Answer: (a) yes — the server-given role decides; an unknown role repairs nothing (owner, 2026-12-05).

### U4R1-1 — The companion's envelope repair stays gated on `ref.ownerId`, null for every trip opened from a URL, so the repair is silently skipped
- Trigger: a companion (editor) with an unlocked encrypted account opens a friend's trip from the list or a link; the trip holds a ride with fields encrypted under the companion's key → the catch-up skips the activity write-back; owner and other members keep seeing unreadable fields; nothing counted or logged
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (d69c8f90)

## Unit review U4, round 2 — 2026-12-05, reviewed at d69c8f90 (fix only)

No findings.

## Unit review U3, round 1 — 2026-12-05, reviewed at 5a5b7190 (DELIVERY.md §5 point 3)

Envelope question raised: SQLite reuses the id of a deleted newest trip (DBProject has no sqlite_autoincrement). Should a project row id name one trip forever (autoincrement, table-rebuild migration), or is reuse inside the envelope with each consumer tolerating it? Answer: (a) — a project row id names one trip forever; U3 adds sqlite_autoincrement to project (owner, 2026-12-05). Table approved as presented (owner, 2026-12-05).

### U3R1-1 — A deleted trip's share link serves the geometry of whichever trip reuses its row id, for up to 60 s
- Trigger: an owner deletes a shared trip that is the newest project row; within 60 s any user creates or imports a trip, which gets the same row id; a public viewer who opened the deleted trip's link in the last 60 s pans or zooms → GET /api/share/{token}/geo/simplified answers 200 with the new trip's tracks instead of 404
- Scores: trigger=plausible, impact=security, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (3dbe95b8)

### U3R1-2 — Three tests still call get_project(sess, owner_id, "name") and pass only because the owner id equals the project id
- Trigger: a maintainer seeds one more user or trip in these fixtures so the ids diverge → tests load a different trip or None and fail for an unrelated reason (test_segments_api.py:62, test_activity_shared_rows.py:272, test_has_gain_snapshot.py:114)
- Scores: trigger=concrete, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (3dbe95b8)

### U3R1-3 — docs/VIDEO.md still documents the bench CLI with --project/--owner, which the diff removed
- Trigger: the owner copies the profiling command from docs/VIDEO.md:313/348 → argparse exits "required: --trip-id", no benchmark runs
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (3dbe95b8)

## Unit review U3, round 2 — 2026-12-05, reviewed at 3dbe95b8 (fix only)

U3R1-1, U3R1-2, U3R1-3 and envelope answer (a) fixed in 3dbe95b8. Table approved as presented (owner, 2026-12-05).

### U3R2-1 — The rebuild seeds sqlite_sequence from project rows only, but a deleted trip leaves member, invite, sync and job rows behind, so the first trip created after the deploy can inherit a deleted trip's companions
- Trigger: before the deploy an owner deletes the newest trip, which had a companion → f4c8a2e6d1b9 seeds the sequence from the highest surviving project id → the next trip created gets the deleted id → the old companion sees the stranger's trip under "shared with me" and opens it with the old role; an orphaned invite token also joins it; the trip picks up old projectsyncmeta and sharevisit rows. Pre-existing on main (no autoincrement, delete_project leaves these rows), worse there
- Scores: trigger=plausible, impact=security, detect=silent, later=expensive, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (684e02c2)

### U3R2-2 — A share request in flight when the trip is deleted stores its cache entry after the invalidation, so the deleted trip's link keeps answering for up to 60 s
- Trigger: a public viewer opens a share link with a cold cache while the owner deletes the trip → the request loads the project before the delete commits and sets the cache after invalidate_share_cache ran → the link serves the deleted trip's own content for up to 60 s instead of 404. Same shape in rename and revoke (pre-existing)
- Scores: trigger=plausible, impact=degraded-ux (triager corrected from security: ids no longer reused, only the deleted trip's own content, to a holder of its link), detect=silent, later=cheap, fix=M/local (triager corrected from shared), confidence=verified (triager)
- Decision: Guard (D9)
- Revisit when: —
- Guard: api/share.py keeps recently invalidated tokens (token -> time); the two cache-filling paths skip the set and log a WARNING ("share cache filled after invalidation", token prefix, project_id) when the token was invalidated after their load began
- Override: —
- Outcome: guard added (684e02c2)

## Unit review U3, round 3 — 2026-12-05, reviewed at 684e02c2 (fix only)

No findings.

## Unit review U7, round 1 — 2026-12-06, reviewed at 723e37ed (DELIVERY.md §5 point 3)

### U7R1-1 — The "no route takes a trip name or owner" guard covers path and query parameters only, so the body and geo forms the plan removed can come back with the test green
- Trigger: a maintainer adds a request-body field project_name (or project + owner) to a route, or a ?name= query to an /api/geo route, and resolves the trip from it → test_no_route_takes_a_trip_name_or_owner still passes. No current route does this
- Scores: trigger=theoretical, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: —

Table approved as presented (owner, 2026-12-06).

## Integrated review, round 1 — 2026-12-06, reviewed at a4d7b4e5 (feat/681-trip-id against origin/main)

### I1-1 — A trip that answers 404 still opens from the device's cached copy, so the D11 redirect and the last-opened clear never run on a device that has opened it before
- Trigger: an owner opens a trip on their phone, deletes it (here or from the web), or a companion is removed, then the app is relaunched → the root redirect goes to /view?trip=<id>, /meta answers 404, load() falls back to the cached /meta (project_notifier.dart:1332-1340), the trip opens as an "offline" copy instead of the trip list with "This trip is no longer available", and last-opened is saved again so every launch lands there
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/shared, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (fee69af2)

### I1-2 — Migrations d7f2a4c9e1b6 and e3b9c4d8a2f1 cannot be re-run after an interrupted first run, unlike f4c8a2e6d1b9 next to them
- Trigger: the API container is killed or restarted while startup runs `alembic upgrade head` → the next start fails with "duplicate column name: public_id" (or "table _alembic_tmp_routejob already exists") and the API does not start until the database is repaired by hand
- Scores: trigger=plausible, impact=degraded-ux (triager corrected from wrong-visible), detect=logged, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: any environment fails `alembic upgrade head` in d7f2a4c9e1b6 or e3b9c4d8a2f1 with either error; or before the validation deploy, if the API container can be restarted while startup migrations run
- Guard: —
- Override: —
- Outcome: —

Table approved as presented (owner, 2026-12-06).

## Integrated review, round 2 — 2026-12-06, reviewed at e90fea8e (fixes since a4d7b4e5)

### I2-1 — A 404 is no longer served from the cache, but the cached copy is kept, so a later non-404 failure reopens the gone trip and records it as last-opened again
- Trigger: a removed companion (or an owner who deleted the trip elsewhere) is sent to the list with "This trip is no longer available", then returns to /view?trip=<id> (Back, bookmark, deep link) while /meta fails with anything but 404 (offline, timeout, 5xx) → the gone trip opens as a saved copy and is saved as last-opened again until the next online open
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/shared, confidence=verified (triager)
- Decision: Defer (D10)
- Revisit when: the trip list gets an offline cache, or a user reports a deleted or left trip coming back after the notice, or the owner decides removing a companion must also remove the trip's copy from their device. Fix: drop that trip's project_data_cache entries in the 404 branch or in leaveUnavailableTrip
- Guard: —
- Override: —
- Outcome: —

Table approved as presented (owner, 2026-12-06).

## Delivery

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Permanent trip id, its migration, `resolve_trip`, `trip_id` in responses | Opus | S4 | 1 (+ fix pass) | X3: six test files comparing whole bodies | yes | U1R1-1, I1-2 |
| U2 | Client trip reference by id, `?trip=` routes, old-link redirect | Opus | S4 | 1 | X3: one-line load guard in `project_notifier.dart`, obsolete #679 rename tests deleted | yes (first run cut off by a restart, re-run) | — |
| U3 | Server caches, jobs and data access by id; `routejob.project_name` dropped | Opus | S4 | 1 (+ fix unit, two passes) | X3: video dev tools to `--trip-id` | no — environmental only (SAC blocks osmium natively; rail modules green in Linux) | U3R1-1..3, U3R2-1, U3R2-2, I1-2 |
| U4 | Trip in request bodies and queries; ownership from the server before encrypting imports | Opus | S5 | 1 (+ fix pass) | — | yes | U4R1-1 |
| U5 | Client device keys by id, cache store v2, #679 rename code removed | Opus | S4 | 1 | — | no — unconfirmed (Docker hung on a full disk); full client suite green on re-run | I1-1, I2-1 |
| U6 | Every trip route by id, server tests, log allowlist, docs | Opus | S4 | 1 | — | yes | — |
| U7 | Remove the name resolver and owner parameter; end-to-end rename test | Opus | S5 | 1 | X3: call sites in `repo_transfer.py`, `project_transfer.py`; step 4 dropped (`delete_memories.py` is untracked) | yes | U7R1-1 |
| UF1 | Client leftovers: video download name, `withOwner`, unused dev dependency | Sonnet | — | 1 | — | yes | — |
| F1 | I1-1: a 404 on /meta is not served from the offline cache | Sonnet | — | 1 | — | yes | I1-1, I2-1 |

- Split approved as proposed ("Go"); no route overrides. UF1 and F1 were added by the orchestrator (leftovers; the approved I1-1 fix).
- No X1 or X2 escalations; every escalation was X3, resolved by widening Scope.
- `origin/main` merged at a4d7b4e5: d7f2a4c9e1b6 re-parented onto main's d7e2a9c4b158 (one alembic head); main's new video tests, bench docs and two Flutter tests moved to `trip_id`.
- Final checks at a7a03fd0 (code) — server: 8627 passed in the Linux container (vlo-pytest), plus `test_shell_script_line_endings.py` (9) and `test_no_raw_extract_is_tracked_in_the_repo` natively (both need git, absent in the container); native collection is blocked by Smart App Control on `_pillow_heif`. Client: `flutter analyze` clean, `flutter test` 3022 passed.
- Integrated review: round 1 (I1-1 fixed, I1-2 deferred), round 2 (I2-1 deferred); no open Fix now.
