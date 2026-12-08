# Review ledger — Say what a plan limit left out, and offer the upgrade (#716)

Subject: docs/plans/LIMIT_FEEDBACK_PLAN.md
Envelope: the plan's "Review envelope" section, plus REVIEW.md defaults

## Round 1 — 2026-12-08, reviewed at b71fa801

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table,
without a triager run: every decision below follows from the finding's own
scores.

Envelope questions, answered by the orchestrator:

- *Is the period after the import screen has closed, while fetches still
  run, inside the envelope?* Yes. Written into the envelope.
- *Is losing the left-out counts on a server roll-back acceptable?* Yes;
  the photos themselves are unaffected and a re-sync fetches them.
- *Must a screen opened by deep link, with no trip screen beneath it, show a
  refusal?* Yes: each dialog handles its own refusal (Decision 8).
- *Does every refusal stop an import?* Only account-level ones (`projects`,
  `storage`). A `trip_days` refusal is per step and the run continues.
- *May any member of a trip learn that the owner's storage is full?* Yes;
  a 402 on that trip already tells them.

### R1-1 — Nothing tells the app that the background fetches have finished
- Trigger: a user imports a Polarsteps trip whose photos tip storage over → the app reads the left-out count while fetches are still running and reports a complete import
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=costly, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decisions 3 and 4 — a `queued` row per fetch and a summary route with `pending`)

### R1-2 — Every existing writer of the photo-order record erases the left-out counter
- Trigger: a user reorders or uploads a photo on a memory with photos left out → the writer rebuilds the record from its four literal keys and the count is gone
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=costly, fix=M/cross-cutting, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 3 — a table of its own, `photo_fetch`; the counter in `photo_order_json` is ruled out)

### R1-3 — Storage met during the photos never produces a 402 the app can turn into an upgrade sheet
- Trigger: a user's import is accepted with 202s and dropped in the background → the app has no refusal body to build the sheet or the recommended plan from
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 4 — the summary carries a `quota` object shaped like a 402 body; Decision 5 — a check at the door)

### R1-4 — A listener mounted with the trip screen opens the sheet under dialogs that pop their own route
- Trigger: a user saves a segment that is refused → the dialog pops, the input is lost and the sheet opens on a route the pop may also close; several refusals in one save stack sheets
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 8 — each dialog takes its own refusal through one shared helper; no global listener)

### R1-5 — The server's message, written to the payer, is shown to a companion
- Trigger: a companion is refused on the owner's trip → reads "your plan covers …" in the dialog or the import summary
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 2 and the Conventions — wording for a non-payer is composed by the client from `resource`, `limit`, `used`)

### R1-6 — U4's scope leaves out dialogs that can be refused
- Trigger: the U4 implementer follows the scope → the person, encounter and GPX dialogs, the settings screen and the photo-upgrade screen keep the raw error
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U4 scope and acceptance name every dialog)

### R1-7 — The cached trip payload would serve a stale counter
- Trigger: a fetch is dropped after the trip payload was cached → the app reads the old count
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=likely
- Decision: Guard (D9)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: moot by redesign (plan: the summary route is its own uncached read, `Cache-Control: no-store`)

### R1-8 — A re-sync counts the same left-out photo twice
- Trigger: a user re-syncs a memory whose photos were left out and storage is still full → the counter adds the second refusal to the first
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 3 — a re-sync deletes the memory's rows first; a late task finds no row)

### R1-9 — A refusal on a screen opened by deep link has no listener beneath it
- Trigger: a user opens trip settings by link and edits the dates → refused, nothing is shown
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=likely
- Decision: Defer (D10)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: moot by redesign (plan: Decision 8 — no listener; U4 acceptance covers the settings screen as the only route)

### R1-10 — The pending-sync dialog keeps going after a refusal
- Trigger: a user over plan runs the pending sync → every remaining memory is posted and refused, each shown as raw text
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 6 and U5 Do 6 — the same stop rule, and uploads check their status)

### R1-11 — The journal half of the counter has no caller
- Trigger: none in a first-party client: no client fetches journal photos by URL
- Scores: trigger=theoretical, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: journal fetches removed from the plan's scope (Decision 3)

## Round 2 — 2026-12-08, reviewed at d043ae71 (fixes only)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table.

Envelope questions, answered by the orchestrator:

- *Is a banner that never goes away intended for a Free user who never
  upgrades, and for viewers?* No. A left-out record expires after thirty
  days, and the banner is shown only to those who may edit the trip.
  Orchestrator default, owner to confirm.
- *Is a large import whose fetches are still queued after five minutes
  inside the envelope?* Yes. A `queued` row counts as pending for an hour;
  the import screen stops waiting after five minutes and says so; the trip
  screen reports what was left out afterwards.

### R2-1 — The summary's `quota` and the door check both test one byte, so neither fires when storage runs out during an import
- Trigger: a Free user imports a trip whose photos fill storage → each dropped photo leaves usage just under the limit, the one-byte check passes, `quota` is absent and the screen has no refusal to open the sheet with
- Scores: trigger=concrete, impact=wrong-visible, detect=silent, later=expensive, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: the row records the size of the photo it could not store; `quota` is checked for the largest recorded size; Decision 5 withdrawn)

### R2-2 — A completion that is refused or interrupted erases the left-out record; photos refused at the door never get one
- Trigger: a user over plan taps "Complete the import" without buying → the re-sync deletes the rows, is refused, and nothing re-records the photos; the banner and the action are gone
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Guard (D9)
- Revisit when: —
- Guard: rows are keyed by memory and URL and replaced only by a new post of the same URL; a re-sync deletes nothing; a refusal at the door is recorded; U2 acceptance tests the refused and the interrupted completion
- Override: —
- Outcome: guard added (plan: Decision 3, U2 Do 2–4 and Acceptance)

### R2-3 — Left-out rows outlive memories deleted by a trip Replace import, and SQLite can reuse the memory id
- Trigger: a user with photos left out re-imports the trip from a file with Replace → rows for deleted memories keep the banner up, or attach to a new memory with the reused id
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a user reports a banner for photos that cannot be completed, or `repo_transfer.replace_project` is next changed
- Guard: —
- Override: —
- Outcome: deferred; bounded by the thirty-day expiry of left-out rows

### R2-4 — A trip already longer than the plan covers refuses every step with `trip_days`, which the stop rule treats as per-step
- Trigger: a user whose trial ended with a 120-day trip on a 100-day plan imports more steps → every step is posted and refused, and reported as outside the covered days
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: U5 is delivered — the two refusals can be told apart (`needed == used`); or a user reports it
- Guard: —
- Override: —
- Outcome: deferred

### R2-5 — "Complete the import" cannot map a left-out memory to its step
- Trigger: a user taps "Complete the import" straight after the run → the steps just imported hold no `memory_id` and every re-sync answers "no memory to re-sync"
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7 and U5 — completion reloads the steps listing first; the later-visit offer waits for the Polarsteps trip to be chosen)

### R2-6 — The plan does not say where `quota_body` lives
- Trigger: the U1 implementer puts it beside `_quota_handler` in `api/router.py` → U2's import from `src/` makes a cycle
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U1 Do 2 — `src/billing/entitlements.py`)

## Round 3 — 2026-12-08, reviewed at 1dad6fbd (fixes only)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table.
This is the last round under the cap: the changes below were not reviewed
again as a plan; the delivery's unit and integrated reviews cover them.

### R3-1 — "The row id is gone" does not hold on SQLite unless the table never reuses ids
- Trigger: a user re-syncs while an earlier fetch of the same URL is queued → old and new task share a row id; the old one deletes the row and the new one's refusal goes unrecorded
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=expensive, fix=S/local, confidence=inferred
- Decision: Guard (D9)
- Revisit when: —
- Guard: `sqlite_autoincrement` on `photo_fetch`; replacing is delete then insert; U2 acceptance covers a replaced row that was the only one in the table
- Override: —
- Outcome: guard added (plan: Decision 3, U2 Do 1–2 and Acceptance)

### R3-2 — Reloading the steps listing resets the selection, so the completion imports steps the user had deselected
- Trigger: a user deselects steps, imports, storage runs out, taps "Complete the import" → the reload selects every step not imported and they are all created
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7, U5 Do 3 and Acceptance — the selection is kept; a failed reload starts nothing)

### R3-3 — U2 acceptance expects `needed` to be the photo's size; the refusal reports usage plus the size
- Trigger: the U2 implementer builds `quota` as Do 5 says → the acceptance assertion fails and gets rewritten or special-cased
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U2 Acceptance; `bytes` is taken from the caught refusal)

## Unit review U2 — 2026-12-08, reviewed at 213ee00f (unit/716-u2)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table.

Envelope questions, answered by the orchestrator:

- *Should a photo a plan left out stop being reported once a retry of it
  fails for another reason (download error, restart)?* No. The app said
  "N photos left out" before the retry; it must not say nothing after it.
- *Are Polarsteps photo URLs identical between two fetches of the steps
  listing?* Not verifiable from the code. The row key is the URL exactly as
  posted. If a URL changes between fetches, a completed photo leaves a
  stale record and the banner stays until the record expires after thirty
  days: visible and bounded, accepted. (A first answer made the key ignore
  the query string; the re-review of the fix pointed out that two photos
  differing only there would then share a record and one could silently
  erase the other's, so that was withdrawn.)

### U2R1-1 — Re-posting a left-out URL erases its record before the retry's outcome is known
- Trigger: a user with photos left out taps "Complete the import", and one download fails for a non-plan reason or the API restarts while the tasks run → the row is deleted or goes stale; the banner disappears and the photo is still missing
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=M/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: a re-post of a left-out row is marked `retrying` and keeps its size; it is deleted only when the photo is stored or a duplicate; any other outcome, and a stale `retrying` row, read as left out again; tests for a failed and an interrupted retry
- Override: —
- Outcome: guard added (e69bfa22); the fix commit was re-reviewed on its own with no findings

### U2R1-2 — The from-url route now writes to SQLite on the event loop
- Trigger: a user runs a Polarsteps import while another writer holds SQLite's write lock → each POST waits for the lock on the event-loop thread and every other request stalls
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: an import is seen stalling other requests on validation or production, or the from-url route is next changed
- Guard: —
- Override: —
- Outcome: deferred; listed for the owner in the delivery report (the fix is to move the write to the thread pool)

## Integrated review I1 — 2026-12-08, reviewed at 2dad4b6d (feat/716-limit-feedback against origin/main)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table.

### I1-1 — On a later visit, "Complete the import" also imports every step the user chose not to import the first time
- Trigger: a user imports only some steps, photos are left out; later they tap "Complete the import" on a fresh import screen → every step they had deselected is created as a memory and its photos queued against storage that is already full
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (a9240d86, ef34937a): new steps are imported by the completion only after an import on the same screen; on a later visit it only re-syncs

### I1-2 — Completing the import from the banner on the view screen leaves that screen showing the old trip
- Trigger: a user taps "Complete the import" on the view screen's banner, completes it and comes back → the banner goes but the screen shows the memories and photos it had before
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (a9240d86): the view's own notifier reloads the trip and polls for photos when the import screen closes

### I1-3 — A refusal recorded while its dialog is being dismissed is never shown, then opens the sheet after a later unrelated save
- Trigger: a user saves a segment, encounter, person, memory or journal entry and dismisses the dialog before the server answers 402 → nothing is shown; the next successful memory or journal save, or avatar upload, opens the upgrade sheet
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: a user reports an upgrade sheet with no refused action before it; issue #731
- Guard: —
- Override: —
- Outcome: deferred (#731)

## Integrated review I2 — 2026-12-08, reviewed at ef34937a (the I1 fixes only, unit/716-f1)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table.

### I2-1 — Leaving the import screen while a run is still going reloads the view screen once, too early, and never again
- Trigger: an editor opens the import screen from the view screen's banner, starts a run and presses Back while it is running → the view shows only what existed at that moment; later memories and photos appear only after the trip is reopened
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: issue #730; not a regression (before the fix the view showed the whole old trip)
- Guard: —
- Override: —
- Outcome: deferred (#730)

### I2-2 — The view screen reloads the whole trip every time the import screen closes, even when nothing was imported
- Trigger: an editor opens the import screen from the view screen's banner and presses Back without running anything → the view drops to its loading state and fetches the trip again
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Defer (D8)
- Revisit when: issue #730
- Guard: —
- Override: —
- Outcome: deferred (#730)

## Delivery

Split not shown to the owner before dispatch: silent run (owner's instruction of 2026-12-07).

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | `account_id` on the refusal, video limits in the plan limits | Sonnet | — | 1 | no | yes | — |
| U2 | Photo fetch records, the summary route, the daily sweep | Opus | S4 | 1 (+ two commits from the unit review) | no | yes | U2R1-1, U2R1-2 (deferred, #729) |
| U3 | Client: whose limit it is, the owner line, the upgrade sheet's result | Sonnet | — | 1 | no | yes | I1-3 (deferred, #731) |
| U4 | Client: dialogs report their own refusals | Opus | S2 | 1 | no | yes | I1-3 (deferred, #731) |
| U5 | Client: the import stops, waits and completes; the left-out banner | Opus | S2 | 1 | no | yes | I1-1, I1-2 |
| U6 | Documentation and launch checks | Sonnet | — | 1 | no | yes; two loose sentences noted, corrected in F1 | — |
| F1 | Fix: later-visit completion, view reload after import, doc sentences | Opus | S2 | 1 (+ one docs commit, scope extended to a third sentence) | no | yes | I2-1, I2-2 (both deferred, #730) |

Checks on the integrated branch (2dad4b6d, before the fix unit): full Python
suite 9180 passed, 39 skipped; `flutter analyze` clean; `flutter test` 3397
passed. After the fix unit (ef34937a): `flutter analyze` clean, `flutter test`
3399 passed, and the docs tests pass.

Follow-up issues: #726, #727, #728 (the three items of Decision 11), #729
(U2R1-2), #730 (I2-1, I2-2), #731 (I1-3), #732 (R2-4), #733 (R2-3).
