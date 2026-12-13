# Review ledger — Retire the share links' raster tiles (#768)

Subject: docs/plans/RETIRE_SHARE_TILES_PLAN.md
Envelope: the plan's "Review envelope" section (REVIEW.md defaults)

## Round 1 — 2026-12-13, reviewed at 047f66cb (Opus reviewer and triager)

Triage approved by the owner on 2026-12-13.

### R1-1 — U1's Scope and acceptance miss four tests that use removed names, so U1 can pass while the full suite fails
- Trigger: the U1 implementer renames queue_share_tiles_refresh and deletes _refresh_share_tiles → tests/test_jobs_never_call_strava.py:249 still asserts "_refresh_share_tiles" is queued, and test_activity_encrypted_edit.py, test_activity_encrypted_split.py and test_activity_shared_rows.py patch "queue_share_tiles_refresh" by name → the suite fails outside U1's checks; the edit/split ("tiles", trip) assertions are the #735 check that an encrypted track leaves the share link and must become eviction assertions, not be deleted
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U1 Scope, Do 8, Acceptance)

### R1-2 — The share /geo loses single-flight; "as the owner's own map already can" does not hold for a public many-viewer link
- Trigger: a shared long trip is edited → several viewers open the link at once and some call the full /geo → each cold request builds the full-resolution features itself, where today one build per token and stamp is shared
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=M/shared, confidence=inferred
- Decision: Guard (D9)
- Revisit when: —
- Guard: shared_project_geo counts builds in flight per (project_id, False); a build starting while another runs for the same key logs one WARNING with the trip id and the count (never the token); a build over 5 s logs its duration
- Override: —
- Outcome: guard added (plan: Decision 2, U1 Do 2, test (h))

### R1-3 — RQ jobs queued at deploy name the removed _refresh_share_tiles and fail on the upgraded worker
- Trigger: with a broker, an owner edits a shared trip just before the deploy → the old API enqueues _refresh_share_tiles → the new worker cannot resolve it, the job fails, is retried and lands in the failed registry
- Scores: trigger=plausible, impact=cosmetic, detect=logged, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: failed RQ jobs raise alerts, or the deploy runbook needs an empty failed registry after an upgrade (then keep a no-op stub for one release, or drain the queue before deploying)
- Guard: —
- Override: —
- Outcome: open

### R1-4 — Decision 6 says the startup cleanup runs in a thread, but empty_tile_cache runs synchronously
- Trigger: the implementer follows Decision 6 and moves the removal to a background thread → test (f) asserts right after start while the thread is still deleting → it passes or fails by timing; Do 6 says "same placement as today", which is synchronous
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 6, U1 Do 6)

## Round 2 — 2026-12-13, reviewed at d61b0ab3 (fixes only; Opus reviewer and triager)

Triage approved by the owner on 2026-12-13.

### R2-1 — The R1-1 rewrite asks for a share /geo check inside harnesses that stub bust_geo_cache, so the check either proves nothing or fails for a reason unrelated to the change
- Trigger: the U1 implementer follows Do 8 and adds a share /geo plaintext check to the encrypted edit/split tests → both fixtures replace bust_geo_cache with a recorder → fetched after the edit only, the check passes regardless; warmed before, it fails on the stubbed bust and pushes the implementer to bend the fixture
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified (triager corrected trigger from plausible and confidence from inferred)
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U1 Do 8)

## Round 3 — 2026-12-13, reviewed at f670617d (fixes only; Opus reviewer)

No findings: the R2-1 fix holds.

## Unit review U1, round 1 — 2026-12-13, reviewed at 21e41b36 (unit/768-u1 against 7f72fabd; Fable)

No findings.

## Integrated review, round 1 — 2026-12-13, reviewed at dfa37bad (feat/768-retire-share-tiles against origin/main e7196ea1; Fable reviewer, Opus triager)

### I1-1 — .env.example still lists "share tiles" as a background job; no unit had the file in scope

- Location: .env.example:372
- Trigger: A self-hoster reads the REDIS_URL section of .env.example to decide whether to run workers -> the comment lists "route resolution, poster rendering, share tiles, stats" -> they size or debug the queue for a job that no longer exists.
- Scores: concrete · cosmetic · user-visible · cheap · S · local · verified
- Decision: Fix now — D7
- Reason: Confirmed live-tense mention. The fix is one comment, and the plan's Conventions already require it. No ledger entry matches.
- Approved by: orchestrator under the owner's silent delegation (2026-12-13), strictly by REVIEW.md.
- Outcome: pending
