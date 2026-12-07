# Review ledger — Re-sync a memory's photos from Polarsteps (#565)

Subject: docs/plans/POLARSTEPS_PHOTO_RESYNC_PLAN.md
Envelope: the plan's `## Review envelope` section plus REVIEW.md defaults

Owner, 2026-12-07: this delivery runs without stopping at each triage table.
Decisions are applied as the policy gives them (Fix now and Guard done, Defer
and Reject recorded); every default taken is listed under Delivery for the
owner to confirm.

## Round 1 — 2026-12-07, reviewed at 0e70c965

Envelope questions (answered by the orchestrator as defaults, for the owner to confirm):
- Polarsteps serving different bytes than at import stays outside the envelope; the runbook sends those memories to "Replace all photos…" only (see R1-4).
- Replace refuses up front when it can tell the photos would not come back (no photos, owner at or over quota); a single photo failing after the delete is accepted.

### R1-1 — "Replace all photos" on a step with no downloadable image deletes every photo and restores none
- Trigger: the owner confirms "Replace all photos…" on a step whose photo list is empty (photos removed from Polarsteps, or a video-only step) → every photo is deleted, none is queued
- Scores: trigger=plausible, impact=data-loss, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan D3: `photo_count` 0 is refused; the app disables the action)

### R1-2 — Replace deletes first, so an owner over their storage limit ends with an empty memory
- Trigger: an owner whose stored bytes exceed their plan's limit confirms "Replace all photos…" → files are deleted, every download is then declined by the quota check with only a log line
- Scores: trigger=plausible, impact=data-loss, detect=logged, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan D3: 402 before anything is deleted)

### R1-3 — Replace's directory sweep deletes the files of a hand upload that is then placed
- Trigger: an editor uploads a photo by hand while the owner runs "Replace all photos…" → the upload's files are swept, the upload is placed and answered 201 → a listed photo with no file
- Scores: trigger=plausible, impact=data-loss (triager, from wrong-visible), detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan D3 and U1: no sweep; only the listed photos' files are deleted)

### R1-4 — The runbook sends memories flagged "no photo matched" to "Re-sync photos", which doubles their photos
- Trigger: an admin follows the rewritten runbook for a memory flagged "no photo matched" or "only N/M matched" and its owner re-syncs → unmatched step photos are added beside the old copies
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan D7 and U4: those flags get "Replace all photos…" only)

### R1-5 — D4's remedy for a memory without a step id cannot be reached from the app
- Trigger: a user with a memory imported before step ids existed opens the import → the step shows "Already imported", no menu, and no way to adopt it
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Defer (D8)
- Revisit when: someone needs to re-sync a Polarsteps memory imported before step ids existed, or the #237 script flags memories whose `polarsteps_step_id` is NULL
- Guard: —
- Override: —
- Outcome: open (plan D4 now says these memories are not covered)

### R1-6 — Nothing reloads the trip after a re-sync or replace
- Trigger: the owner runs "Replace all photos…" and goes back to the trip → the memory still lists the deleted photos, whose thumbnails answer 404
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan U3 step 4: reload and photo polling, as the import does)

## Round 2 — 2026-12-07, reviewed at f4ae1e95 (diff from 0e70c965)

The reviewer confirmed the round 1 fixes hold against the code. No Fix now decision; the plan review stops here.

### R2-1 — The 402 refusal for replace does not say it applies only when quotas are enforced, and no test pins it
- Trigger: the U1 implementer builds the check from `storage_used` + `limits_for_user`, not `ensure_storage_quota`; on a deployment with billing on and quota enforcement off, an owner over their limit gets a 402 from "Replace all photos…" although no download would be declined
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Defer (D10)
- Revisit when: the U1 diff checks the storage limit without going through `ensure_storage_quota` / `quotas_enforced()`, or raises a hand-written 402 without the `quota_exceeded` body; or an owner reports a 402 from "Replace all photos…" where `BILLING_ENFORCE_QUOTAS` is off. The orchestrator checks the first two on the U1 diff.
- Guard: —
- Override: —
- Outcome: open

R2-1 revisit check on the U1 diff (d9ee3617): not met. The route checks the limit only through `ensure_storage_quota`, against the trip owner, and both the enforced and the not-enforced case are tested.

## Unit U1 review, round 1 — 2026-12-07, reviewed at d9ee3617 (diff from 9a4c2762)

Reviewed alone before integration (DELIVERY §5 point 3: the unit deletes stored photos). The reviewer read the refusal order, the delete after the commit, the lock, the epoch and the swap paths end to end and found no way to lose a photo. No Fix now decision; the unit review stops here.

### U1R1-1 — Replace's storage refusal also blocks an owner at the limit whose replace would itself free the space
- Trigger: with quotas enforced, a trip owner at or over the storage limit confirms "Replace all photos…" on a memory whose own photos hold more bytes than the step's downloads need → 402, although the downloads after the delete would have been accepted
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: an owner reports a 402 from "Replace all photos…" while at or over the limit and the memory's own photos would have freed enough space; or the server learns the step's download sizes before the delete, so the check can count net growth only, as `api/photo_replace.py` does
- Guard: —
- Override: —
- Outcome: open (nothing is deleted; the owner can delete photos by hand first)

### U1R1-2 — No test pins that a co-owner is refused replace
- Trigger: theoretical: a later change loosens `min_role` from "owner" to "co-owner" → the suite stays green
- Scores: trigger=theoretical, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: rejected
