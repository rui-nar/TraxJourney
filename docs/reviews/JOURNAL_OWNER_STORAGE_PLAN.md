# Review ledger — Journal photos on the trip owner's storage (#726, #727)

Subject: docs/plans/JOURNAL_OWNER_STORAGE_PLAN.md
Envelope: the plan's "Review envelope" section, plus REVIEW.md defaults

## Round 1 — 2026-12-12, reviewed at 28d3b3ac

Triage approved by the orchestrator under the owner's delegation of
2026-12-12. Decided by the orchestrator straight from the REVIEW.md table.

Envelope questions, answered by the orchestrator (owner to confirm):
replace, the from-URL download and the album-upgrade apply job are inside
the Concurrency clause, and so is a companion's account deletion racing
them; trip deletion leaving photo files on disk comes inside the plan
(Decision 8, unit U6), because the plan would otherwise leave companions'
private journal photos in the owner's folder with no route to remove them.

### R1-1 — ZIP export still reads a companion's journal photos from the companion's folder, and no unit owns that file
- Trigger: a companion with journal photos in an owner's trip exports the trip as a ZIP after U1 ships → the archive lists the photos of their journal entries and holds none of the files, with no error
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U1 Scope, Do 3 and Acceptance — the export and the operator probe read the owner's folder; U1 reports every remaining site)

### R1-2 — A journal entry created while its author is being removed survives the removal, and the new owner route cannot delete it
- Trigger: a companion saves a new entry while the owner removes them: the create passes its membership check, the removal commits, then the create commits → a row of a non-member stays in the trip, readable and removable by nobody
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U2 Scope, Do 5 and Acceptance — create_journal checks membership again once it holds the write lock)

### R1-3 — The removal helper can unlink a stale photo list and leave a file in the owner's folder that no row names
- Trigger: a companion's photo upload, replace, from-URL download or album-upgrade apply commits its photo list after the removal helper read it and before the helper's delete commits → the new file stays in the owner's folder, counted against the owner, with no row and no route to remove it
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U2 Do 1 and 4, Acceptance — bump first, read after, remove the entry's folder as found on disk; envelope Concurrency clause names every writer)

## Round 2 — 2026-12-12, reviewed at 6ac93478 (fixes only)

Triage approved by the orchestrator under the owner's delegation of
2026-12-12.

Envelope questions, answered by the orchestrator (owner to confirm): the
owner deleting the trip while a journal writer is in flight is inside the
Concurrency clause, so U6 is held to the same end state as U2; the storage
counter being off by one photo until the nightly reconcile is inside the
tolerance `src/billing/usage.py` already states, and the clause's end state
is about rows and files.

### R2-1 — The R1-3 fix makes the removal helper take the per-entry photo lock while it already holds SQLite's write lock, the reverse of every photo writer
- Trigger: a companion saves an entry with several photos while the owner removes them (or they leave, the owner deletes their journal, or they delete their account) → the helper holds the write lock and waits for the photo lock, the writer holds the photo lock and waits for the write lock; the upload answers 500 after 30 s and every other write in the app waits behind the helper for that time
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: U2 Do 1 is implemented
- Guard: —
- Override: —
- Outcome: fixed (plan: U2 Do 1 and Acceptance). The revisit condition is this delivery, and the sentence at fault was written as the fix for R1-3, an approved Fix now: the orchestrator corrected it as part of completing that fix instead of handing a unit an instruction known to be wrong. Owner to confirm.

## Round 3 — 2026-12-12, reviewed at 17ce2a9b (fixes only)

No findings. The round cap is reached.

## Unit review U1, round 1 — 2026-12-12, reviewed at a6c64349 (Opus reviewer: Fable limit reached)

No findings.

## Unit review U3, round 1 — 2026-12-12, reviewed at e0f36ad0 (Opus)

No findings.

## Unit review U6, round 1 — 2026-12-12, reviewed at 4a82d329 (Opus)

No findings.

Envelope question, answered by the orchestrator (owner to confirm): the ZIP
import's photo placement racing a deletion of the same trip is outside this
plan's envelope. Only the owner can run a Replace import, so it is the owner
racing their own import; the placement code is not changed by this plan. It
is filed as a follow-up issue so the end state "no photo file that no row
names" can be extended to it later.

## Unit review U2, round 1 — 2026-12-12, reviewed at a47852af (Opus)

Triage approved by the orchestrator under the owner's delegation of
2026-12-12.

### U2R1-1 — No test pins the two lock orderings U2 depends on, so moving either one back reopens the R1-2 window and every test still passes
- Trigger: a maintainer moves create_journal's lock bump back to just before the commit, or reads the entries in the removal helper before its bump → the suite stays green → a companion saves an entry while the owner removes them and an entry of a non-member stays in the trip, readable and deletable by nobody
- Scores: trigger=plausible, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: two single-threaded regression tests that commit the competing write (the membership delete; a photo name and its file) in another session at the moment the bump runs, each shown to fail on the swapped order
- Override: —
- Outcome: guard added (d3d69a4f; test 2 also commits a new entry of the author, since a new photo alone could not tell the two orders apart)

## Unit review U5, round 1 — 2026-12-12, reviewed at 63cd5f79 (Opus)

Triage approved by the orchestrator under the owner's delegation of
2026-12-12.

### U5R1-1 — On a server that predates U5, the album-upgrade storage button opens a picker that marks no plan as current, treats a Free user as a subscriber and offers "Cancel subscription"
- Trigger: a mobile build with U5 talks to a server that does not send `storage.plan` / `storage.subscribed`; the user is over storage and taps "Upgrade your plan" → the picker marks no plan as current; a Free user sees "Cancel subscription", a Plus user "Choose Plus"
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a mobile build containing U5 is released while any server it talks to lacks `storage.plan`/`subscribed` in the album-upgrade summary, or a user reports the picker marking no plan as current or offering "Cancel subscription" on Free
- Guard: —
- Override: —
- Outcome: open

## Integrated review, round 1 — 2026-12-12, reviewed at e1a2118e (feat/726-journal-owner-storage against origin/main; Opus)

Triage approved by the orchestrator under the owner's delegation of
2026-12-12.

Envelope question, answered by the orchestrator: the deploy note of the
Definition of done is written in the pull request body; the orchestrator
checks it before merging.

### I1-1 — A companion leaving a trip at the moment the owner deletes it now gets a 500, because the removal helper reads the trip's owner with scalar_one before it takes the write lock
- Trigger: a companion leaves a trip while the owner deletes it → the trip deletion commits between the route's access check and the helper's owner read → the companion gets a 500 instead of a 204; the trip, the journal rows and the files are gone either way
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a NoResultFound 500 from remove_member or the owner's delete-journal route appears in the API logs or is reported, or the helper gets a caller that runs alongside trip deletion more often (a worker job or a bulk removal)
- Guard: —
- Override: —
- Outcome: open

## Delivery

Split not shown to the owner before dispatch: silent run (owner's delegation
of 2026-12-12). Reviews ran on Opus from U1 on: the Fable limit was reached.

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Journal photos stored and counted in the trip owner's folder | Opus | S5 | 1 (relaunched after Docker went down) | no | yes | — |
| U2 | A companion's journal goes when they leave or are removed; owner delete-journal route | Opus | S4 | 1 (relaunched after Docker went down) | no | yes | U2R1-1 (guard), I1-1 (deferred) |
| U3 | Album upgrade writes a journal photo's upgrade to the owner's folder | Opus | S5 | 1 (relaunched after Docker went down) | no | yes | — |
| U4 | Companions list says what leaving deletes; owner's delete-journal action | Sonnet | — | 1 | no | yes | — |
| U5 | Album-upgrade screen says why replacing stopped (#727) | Sonnet | — | 1 | no | yes | U5R1-1 (deferred) |
| U6 | Deleting a trip removes its photo files | Opus | S5 | 1 (relaunched after Docker went down) | no | yes | — |

U5 lives on its own branch (unit/726-u5) and ships as a separate pull
request for #727, after this one.

Checks on the integrated branch (e1a2118e, main merged in): full Python suite
9585 passed, 41 skipped; `flutter analyze` clean; `flutter test` 3459 passed.
