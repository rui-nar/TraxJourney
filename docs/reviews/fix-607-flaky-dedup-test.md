# Review ledger — Flaky concurrent photo dedup test (#607)

Subject: branch fix/607-flaky-dedup-test
Envelope: REVIEW.md defaults

## Round 1 — 2026-12-06, reviewed at fbce7562

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
No floor applies, so the decision follows the table. No envelope questions.

The reviewer confirmed the placement-time `has_hash` check under `photo_lock`
holds, the barrier still forces both downloads past the early check before
either places, and the new timeouts cannot let a broken run pass.

### R1-1 — The 5 s barrier diagnosis is shown to be possible, not shown to be the cause of the three reported failures
- Trigger: #607 is closed on this diff, then the loaded full suite fails again from a cause a longer timeout does not address (an exception inside one save, a swallowed usage write) → the issue is reopened.
- Scores: trigger=plausible, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: the test fails again. The diff makes any thread exception part of the failure message, so the next failure names its cause.
- Guard: —
- Override: —
- Outcome: open
