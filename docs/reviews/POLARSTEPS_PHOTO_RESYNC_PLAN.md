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

## Integrated review, round 1 — 2026-12-07, reviewed at 6dfac8e6 (diff from origin/main)

Decisions applied without an approval stop, as the owner asked for this delivery.

### I1-1 — After "Re-sync photos" the trip view can keep the old photo order, because the photo poll only applies a change in photo count
- Trigger: an editor or owner runs "Re-sync photos" on a memory whose photos are all present but in the wrong order, then goes back to the trip → the memory still shows the old order until the trip is next fully reloaded
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/shared, confidence=verified (triager)
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (1d5f41ea: the poll swaps an item in when its ordered photo ids differ; test `project_notifier_photo_reorder_test.dart`)

### I1-2 — A failed download during "Re-sync photos" moves that photo behind all the others on a memory without ranks, with nothing shown in the app
- Trigger: Polarsteps fails to serve one photo of a step while its owner runs "Re-sync photos" on a memory without ranks → every other photo is ranked and moves ahead, `[p0,p1,p2]` becomes `[p0,p2,p1]`; the runbook sent exactly the memories whose download keeps failing to this action
- Scores: trigger=concrete (triager, from plausible), impact=wrong-visible, detect=logged, later=cheap, fix=M/local, confidence=verified (triager)
- Decision: Fix now (D6), by the runbook; the one-off failure during an in-app re-sync is deferred (D10)
- Revisit when: a user reports a re-synced memory in the wrong order; an all-or-nothing re-sync per run on the server is the durable fix
- Guard: —
- Override: —
- Outcome: fixed (86d765ef, 77466e94: `docs/RELEASING.md` sends a download that keeps failing to the script and not to "Re-sync photos", and states the limit); the one-off case is open

### I1-3 — Leaving the import screen while a re-sync or replace is in flight skips the trip reload, so the trip view keeps the deleted photos
- Trigger: the owner confirms "Replace all photos…" and presses Back while the tile spinner is showing → the trip is not reloaded and no polling starts; the memory lists the deleted photos until the trip is reopened
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a user reports broken thumbnails after "Replace all photos…", or `_resync` is touched again
- Guard: —
- Override: Fix now, by the orchestrator: the fix is a few lines in the screen the I1-1 unit already had open, and the owner's standing instruction is to prefer the lasting fix. For the owner to confirm.
- Outcome: fixed (1d5f41ea: the reload and the polling run whether or not the screen is still mounted; screen test in `polarsteps_resync_test.dart`). A lost response to the prepare call still skips the reload.
