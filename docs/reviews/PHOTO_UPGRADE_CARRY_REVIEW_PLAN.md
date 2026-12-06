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
