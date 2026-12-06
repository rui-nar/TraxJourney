# Review ledger — Carry the review into a new photo-upgrade scan (#657)

Subject: docs/plans/PHOTO_UPGRADE_CARRY_REVIEW_PLAN.md
Envelope: the plan's `## Review envelope` plus REVIEW.md defaults

## Round 1 — 2026-12-06, reviewed at 51ca9b42

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
No envelope questions.

### R1-1 — A carried pick or unread match is dropped whenever the photo has any other rejected asset, because the carry skips every row the existing code turned `rejected`
- Trigger: a person turns down proposed album photo A′, uses "Choose another" on that row to pick B, then rescans → the matcher finds nothing but A′, the new row reads "You turned this one down" with A′, and the pick of B is gone. Same for C2: A′ rejected on scan 1, scan 2 proposes A, scan 3 cannot read A → the row shows rejected A′.
- Scores: trigger=concrete, impact=wrong-visible, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: D4 and U2 step 2 test the pair, not the row's state; two tests added to U2)

### R1-2 — C3 carries `selected` even when it was only the matcher's default, so a default tick lands on a row the new scan rates low
- Trigger: a person scans while Immich fails on and off, so a burst twin of album photo A is unread → the trip photo is proposed A `high` and ticked by default, untouched; the rescan reads the twin and proposes the same A as `low` → C3 keeps the tick, and Apply replaces the trip photo with a frame the matcher is no longer sure of.
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3, floor F3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: D3 "whose tick it is" rule, carried only when it differs from the row's default; test added to U2)

## Round 2 — 2026-12-06, reviewed at 5da8efe6 (fixes since 51ca9b42)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
No envelope questions.

### R2-1 — A carried untick stops being readable as the person's once a rescan rates the row low, so a later rescan that rates it high ticks it again
- Trigger: a person unticks a confident match; rescan 2 rates the same asset `low`, so the carried untick equals the default; rescan 3 rates it `high` → the row reads as untouched and arrives ticked, and Apply replaces a trip photo the person had unticked.
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=expensive, fix=M/local, confidence=verified
- Decision: Fix now (D3, floors F3 and F4)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: D2 adds `selected_by_person`, set by every API write of `selected` and carried with the tick; D3 reads the tick's origin from it; U1 adds the column and its writers; U2 adds a three-scan test)

### R2-2 — Boundaries crossed still says a pre-deploy pick's tick survives a rescan that proposes the same asset, which the new tick rule contradicts
- Trigger: an implementer or test author works from Boundaries crossed (in U1's Context) → expects a pre-deploy pick's tick to survive, the opposite of D3.
- Scores: trigger=plausible, impact=maintainability (corrected from degraded-ux), detect=logged (corrected from user-visible), later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: R2-1's fix lands without rewriting the Schema paragraph, or an implementer cites it against D3.
- Guard: —
- Override: —
- Outcome: resolved by the R2-1 fix, which rewrote the Schema paragraph

## Round 3 — 2026-12-06, reviewed at 0cfca821 (fixes since 5da8efe6)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
Both findings are floor F3 with a plausible trigger, so D3 decides them
without a triager pass. No envelope questions.

This is the last plan round REVIEW.md §6 allows. The round-3 fixes are not
re-reviewed as a plan; the integrated review of the delivered diff checks
them in the code, with the three-scan, bulk and unreject tests U1 and U2 now
require.

### R3-1 — Bulk "Select all confident" stamps every confident row as the person's tick, so the R1-2 failure returns after one button press
- Trigger: a person presses "Select all confident", then rescans while Immich fails on and off, so the same asset is proposed as `low` → the row arrives ticked because it is `selected_by_person`, and Apply replaces the trip photo with a frame the matcher is unsure of.
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3, floor F3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: `confident` clears the flag on the rows it ticks; `none` stamps every proposed row; tests added)

### R3-2 — D2 and U1 contradict each other on whether a reject sets `selected_by_person`; under the test's reading an unrejected row is ticked again by the next rescan
- Trigger: a person turns down a confident match, then unrejects it and leaves it unticked; a rescan proposes the same asset as `high` → the row arrives ticked.
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3, floor F3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: every PATCH that changes a row sets the flag, reject and unreject included; C2 uses the same tick rule; test added)

## Unit review — U1 — 2026-12-06, reviewed at c08d0376 (df849a1a..c08d0376)

DELIVERY.md §5 point 3: U1 adds a migration and changes stored data.
Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
Floor F3 with a plausible trigger, so D3 decides it. No envelope questions.

### U1-R1-1 — Bulk "Retry failed" stamps selected_by_person on ticks it never changed
- Trigger: a person applies while Immich fails on and off, so default-ticked confident rows end `failed`; they press "Retry failed", then rescan, and the rescan proposes the same asset as `low` → the row arrives ticked because it is `selected_by_person`, and Apply replaces the trip photo with a frame the matcher is unsure of.
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3, floor F3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (3cd585ad, unit F1); narrowed, see U1-R2-1

## Unit review — U1 — round 2 — 2026-12-06, reviewed at 3cd585ad (fixes since c08d0376)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
Floor F3 with a plausible trigger, so D3 decides it. No envelope questions.

F2 escalated: two tests on main and the client pin "Retry failed" re-ticking
rows, so instead it keeps the re-tick and clears selected_by_person on the
rows it puts back. No product default needed.

### U1-R2-1 — "Retry failed" still re-ticks rows the person unticked after the apply, and they keep selected_by_person
- Trigger: a person applies while Immich fails on and off; they press "Clear" (or untick a failed row), then "Retry failed", then rescan, and the rescan proposes the same asset as `low` → the row arrives ticked as the person's, and Apply replaces the trip photo with a frame the matcher is unsure of.
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D3, floor F3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in 64fff552 (Retry failed keeps its re-tick, clears selected_by_person)

## Unit review — U1 — round 3 — 2026-12-06, reviewed at 64fff552 (fixes since 3cd585ad)

No findings, no envelope questions. U1 unit review closed.

## Integrated review — round 1 — 2026-12-06, reviewed at 8e7382c3+d447cc7b (branch against origin/main)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
One floor finding (F3, plausible) → Fix now by D3. No envelope questions.

| id | title | decision | rule | reason |
|---|---|---|---|---|
| I1-1 | C2 keeps a stale `high` and its default tick when the rescan reads a rival | Fix now | D3 (F3) | silent-wrong, plausible; not covered by R1-2, R3-2, U1-R1-1, U1-R2-1 |

### I1-1 — C2 keeps a stale `high` and its default tick on an unread album photo even when this scan's match proposes a rival frame it did read
- Trigger: a person scans while Immich fails on and off, so burst frame B is unread and its twin A is proposed `high`, ticked by default and never touched; they rescan, A is unread and B is read, the matcher proposes B → the row is A, `high`, ticked, and Apply replaces the photo with a frame the matcher would rate `low` had it read both.
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified (traced)
- Evidence: scan_job.py C2 branch sets the earlier confidence before comparing with the match's own proposal; `_carried_tick` ticks a `high` default; matching.py rates rivals within AMBIGUITY_MARGIN `low`.
- Decision: Fix now (D3, floor F3). Fix: when the tick was not the person's and the new match proposes another asset, carry A as `low`, unticked, B first among the alternatives (plan D3 C2 amended; orchestrator default, owner to confirm).
- Outcome: fixed in ff80e669; widened, see I2-1

## Integrated review — round 2 — 2026-12-06, reviewed at ff80e669 (fixes since 963a90ba)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
Floor F3 with a plausible trigger: Fix now by D3 whatever the triage, so the
decision is the floor's. No envelope questions.

| id | title | decision | rule | reason |
|---|---|---|---|---|
| I2-1 | The I1-1 rule misses a rival the rescan read but rejected or rated `already_original` | Fix now | D3 (F3) | silent-wrong, plausible; contradicts matching rule 5 |

### I2-1 — The I1-1 rule only sees a rival the match proposes and that is not rejected
- Trigger: scan 1 cannot read A, proposes twin B, the person turns B down; scan 2 cannot read B, proposes A `high`, ticked by default; scan 3 cannot read A and reads B → B is excluded, the match is `no_match`, C2 carries A `high` and ticked. Variants: B rejected during the match (`late`), or B rated `already_original`.
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified (traced)
- Evidence: scan_job.py's I1-1 condition needs `s.state == PROPOSED` and `(key, B)` not barred; matching.py rule 5 rates a proposal `low` when a rejected frame scores within the margin, pinned by an existing test.
- Decision: Fix now (D3, floor F3). Fix: any rival B the scan read for that photo (proposed, `already_original`, or a rejected pair with B read) downgrades a non-person C2 carry to `low`, unticked (plan D3 C2 amended).
- Outcome: fixed in 9d73ad2d; superseded, see I3-1

## Integrated review — round 3 — 2026-12-06, reviewed at 9d73ad2d (fixes since 4a8881bf)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
Floor F3 with a plausible trigger: Fix now by D3. No envelope questions.

Third variant of the same class (I1-1, I2-1): detecting a rival case by case
keeps missing ones the match result does not name. The fix changes the rule
instead: an unread carry whose tick was the matcher's always arrives `low`
and unticked (plan D3 C2 amended; orchestrator default, owner to confirm).

**Round cap.** This is round 3 of the integrated review; the fix gets a round
4, past REVIEW.md §6's cap. The owner's 2026-12-06 delegation asked for silent
work, so the orchestrator proceeds and flags it in the final report rather
than stopping to ask.

| id | title | decision | rule | reason |
|---|---|---|---|---|
| I3-1 | The widened rival rule misses rivals the match result does not name | Fix now | D3 (F3) | silent-wrong, plausible; same class as I1-1, I2-1 |

### I3-1 — The widened rival rule still misses a rival the rescan read but the match names only as an alternative, or not at all
- Trigger: A unread, untouched `high` and ticked; on the rescan B is read but scores just over MAX_SCORE within AMBIGUITY_MARGIN (or was given to another trip photo) → `no_match` with no asset, neither arm fires, A arrives `high` and ticked; Apply replaces the photo with a frame the matcher would rate `low` had it read both.
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/shared, confidence=verified (traced)
- Evidence: matching.py returns NO_MATCH with no asset for a unit with no pick; matching rule 5 counts a frame just over MAX_SCORE as a rival.
- Decision: Fix now (D3, floor F3). Fix: drop the rival detection; a C2 carry whose tick was not the person's is always `low`, unticked.
- Outcome: fixed in 3716feba; widened, see I4-1

## Integrated review — round 4 — 2026-12-06, reviewed at 3716feba (fixes since 7f92a0ad)

Past REVIEW.md §6's 3-round cap, under the owner's silent-run delegation of
2026-12-06 (flagged in the final report). Triage approved by the orchestrator.
Floor F3 with a plausible trigger: Fix now by D3. No envelope questions.

| id | title | decision | rule | reason |
|---|---|---|---|---|
| I4-1 | A person's untick keeps a stale `high`, which "Select all confident" re-ticks | Fix now | D3 (F3) | silent-wrong, plausible; the person's-tick branch I3-1 left alone |
| I4-2 | The I3-1 test does not assert the near-twin goes unnamed | Reject | D11 | theoretical, maintainability |

### I4-1 — An unread carry the person unticked keeps its stale `high`, so "Select all confident" re-ticks it as the matcher's default
- Trigger: a person unticks a confident A (scan 1 could not read twin B), rescans while Immich fails on and off (A unread, B read), presses "Select all confident" → A is ticked as a confident default and Apply replaces the photo with a frame the matcher would rate `low` had it read both.
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified (traced)
- Decision: Fix now (D3, floor F3). Fix: C2 always carries `low`; only the person's `selected` is kept (plan D3 C2 amended; orchestrator default, owner to confirm).
- Outcome: fixed in bcc4bd32

### I4-2 — The new I3-1 test never asserts that the near-twin is unnamed by the match
- Trigger: theoretical — a later change to hashing or MAX_SCORE makes the near-twin score under MAX_SCORE and the test silently repeats the I1-1 case.
- Scores: trigger=theoretical, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Reject (D11).
- Outcome: rejected

## Integrated review — round 5 — 2026-12-06, reviewed at bcc4bd32 (fixes since e00d43f9)

Past the 3-round cap under the owner's silent-run delegation (flagged).
No findings, no envelope questions. Review closed.

## Delivery — 2026-12-06

Delivered under the owner's delegation of 2026-12-06 (silent run; the
orchestrator approved the split and every triage by the rules).

| unit | goal | route | attempts | verdict | commit |
|---|---|---|---|---|---|
| U1 | record picks and who ticked (`chosen`, `selected_by_person`, migration) | Opus | 1 | pass (unit review: 3 rounds) | c08d0376 |
| F1 | U1-R1-1: "Retry failed" and the flag | Sonnet | 1 | pass, then narrowed by U1-R2-1 | 3cd585ad |
| F2 | U1-R2-1 | Sonnet | 2 (first attempt escalated: two main tests pin the re-tick; plan revised) | pass | 64fff552 |
| U2 | carry ticks, picks and unread matches into a new scan | Opus | 1 | pass | d447cc7b |
| F3–F6 | integrated I1-1, I2-1, I3-1, I4-1 (the C2 rule) | Sonnet | 1 each | pass | ff80e669, 9d73ad2d, 3716feba, bcc4bd32 |

- Escalations: F2's first attempt (X1), resolved by a plan revision.
- Integrated review: 5 rounds, past REVIEW.md §6's cap of 3 under the silent
  run. Rounds 1–4 each found one variant of the same class (a stale `high`
  and its default tick surviving an unread rescan); the rule ended simple:
  an unread carry is always `low`, and only the person's tick or untick is
  kept. I4-2 rejected.
- Orchestrator defaults, owner to confirm: D1 option 2; "Retry failed" keeps
  its re-tick and marks it as the default; C2 always `low`.
- Owner: deploy (the migration adds two columns with defaults; existing rows
  read as the matcher's ticks, nothing chosen); check a rescan on validation;
  graphify update after merge.
