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
