# Review ledger — fix/653-stale-sweep-port

Subject: branch fix/653-stale-sweep-port (port of PR #375's unmerged review-round fixes onto main, issue #653)
Envelope: REVIEW.md defaults

The five ported commits were reviewed twice as part of #375 (rounds recorded in
their commit messages; that ledger was never merged). This ledger reviews the
port: the five commits as they apply to current main, plus the adaptation
commit for #345's ferry/bus local path.

## Round 1 — 2026-12-06, reviewed at dd5db88e

Triage approved by the owner, 2026-12-06.

### R1-1 — Stuck-pending sweep claims the segment on status alone; a user re-trigger in the window is superseded and the old train number written back
- Trigger: user re-triggers resolve-route (or edits train_number) after the :30 sweep read its candidates → sweep's compare-and-set passes on status "pending" alone, supersedes the user's job, and its resolve writes the stale params' train_number over the user's edit
- Scores: trigger=plausible, impact=data-loss (triage corrected from degraded-ux: api/segments.py:273-274 writes params["train_number"] back), detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3, F2)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R1-2 — Stuck-pending sweep has no segment_type filter
- Trigger: user changes a stuck-pending train to "flight" → sweep queues it → _compute_segment_geometry raises ValueError → job row stays "running" until the startup sweep marks it failed
- Scores: trigger=plausible, impact=degraded-ux, detect=logged, later=cheap, fix=S/local, confidence=verified (triage corrected from inferred)
- Decision: Defer (D10)
- Revisit when: a "Route resolution only supported for train, boat, and bus segments" exception appears in resolve logs, or a client lets a pending segment change type more easily
- Guard: —
- Override: —
- Outcome: open

### R1-3 — Comments claim the new sweep recovers a failed enqueue; the code leaves it to the startup sweep
- Trigger: maintainer reads api/router.py:245-252 / route_jobs.py:120-128, 476-477 → believes a lost queued job is recovered at :30 → it is not (non-terminal job rows are skipped)
- Scores: trigger=concrete (triage corrected), impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R1-4 — route_strategy vocabulary still documented with the old ferry/bus values
- Trigger: maintainer queries route_strategy using the values listed in src/models/project.py:190-192 / overpass_service.py:59 → misses every mode-qualified row written after this change
- Scores: trigger=concrete (triage corrected), impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

## Round 2 — 2026-12-06, reviewed at fc2b7648 (fixes only)

No findings.
