# Review ledger — Create video dialog: plan once, consent at Preview and Create

Subject: docs/plans/VIDEO_PLAN_ONCE_PLAN.md
Envelope: the plan's "Review envelope" section, plus REVIEW.md defaults

## Round 1 — 2026-12-07, reviewed at 3522a000 (plan uncommitted)

Envelope questions put to the owner (answered 2026-12-07: (a) no, outside the envelope; (b) yes,
transitional and acceptable): (a) is a selection of more than MAX_DAYS (1000) days
inside the envelope (decides R1-1); (b) is "new client against a server without
`both_scopes`" only the window between a store release and a server deploy, and is losing
the selection-only consent path there acceptable (D9 undoes review I1-1 on such servers).

### R1-1 — A selection the request model refuses fails the whole opening plan
- Trigger: a user with a trip longer than 1000 days has more than 1000 days selected on the map and opens Create video → the opening plan, which carries `selection_days`, is a 422 → the dialog shows an error, Try again repeats it, and no full-trip video can be made until the map selection is cleared.
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Reject (D1): the owner ruled a selection over MAX_DAYS outside the envelope; stated in the plan's envelope
- Revisit when: —
- Guard: —
- Override: —
- Outcome: open

### R1-2 — Older-server fallback does not say where figures come from, nor which plan loads send `days`
- Trigger: a user on a new store build against a server without `both_scopes` chooses Selection only, then Try again after a failed Create or a preview's consent refetch runs → that load sends `selection_days`, which the old server drops → the dialog shows the full trip's clip counts and real-time length while Create sends the selection's days.
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: —
- Guard: —
- Override: user: Fix now — cheap to specify now
- Outcome: fixed (plan D8, U2 Do 5 and acceptance)

### R1-3 — Convention 1 does not say whether overview options may accompany `selection_days`
- Trigger: a user on an encrypted trip picks Selection only, Overview and the faded switch, then Preview and accepts consent → the plan refetch sends the overview options with `selection_days` and no `days`, which the server refuses (422) → the refetch swallows it and the clip counts and skipped line never appear; from Try again the dialog stays in the error phase.
- Scores: trigger=concrete (triager, from plausible), impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan D2, Convention 1, U1 Do 1, U2 Do 2 and acceptance)

### R1-4 — D6's "in the background, options left on screen… already done" is not what the code does
- Trigger: a user on an encrypted trip scrolls to Preview or presses Create and answers the consent dialog → the options are replaced by a lone spinner during consent, decryption and the plan refetch, and come back scrolled to the top.
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Defer (D8)
- Revisit when: —
- Guard: —
- Override: user: Fix now — same symptom as the original report
- Outcome: fixed (plan D6, U2 Do 7, acceptance and Definition of done)

## Round 2 — 2026-12-07, reviewed at 3522a000 (plan uncommitted; the round-1 fixes only)

### R2-1 — D8's fallback starts only after an answer without `both_scopes`
- Trigger: a user on a new store build against a server without `both_scopes` opens Create video with a map selection; the opening plan fails; the user picks Selection only, then Try again → that first answered load sends `selection_days`, which the old server drops → the dialog shows the full trip's clip counts, day count and real-time length with Selection only on, while Create and Preview send the selection's days.
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified (triager, from inferred)
- Decision: Defer (D10)
- Revisit when: a store build with this change is released before the server that answers `both_scopes` is deployed
- Guard: —
- Override: —
- Outcome: open

### R2-2 — Convention 1 promises a 422 for `selection_days` with `trip_bounds` that no step adds
- Trigger: no client sends `trip_bounds` to the plan (D2); a hand-made request with `selection_days` and `trip_bounds` gets a 200 where the wire contract says 422.
- Scores: trigger=theoretical, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: open

After round 2 (2026-12-07) the owner approved the table as triaged and removed the
older-server fallback from the plan: D8 now only disables Selection only on a server
without `both_scopes`, and D9 also removes `_ConsentFor.plan`. This supersedes the R1-2
fix and takes R2-1's path away (Selection only cannot be on against such a server once a
plan has answered). Not reviewed as a plan change; covered by the integrated-diff review.

## Integrated diff, round 1 — 2026-12-07, reviewed at 68e5de5a

### I1-1 — Looking at a selection that cannot be made turns Real-time off for the full trip too
- Trigger: a user whose map selection has nothing to animate, or lies outside the trip, ticks Real-time on the full trip, taps Selection only, reads the error notice, taps Full trip again and presses Create → Real-time is now unticked and a fit-paced video of the chosen length is created and counted against the monthly quota.
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a user reports Real-time turned off after switching scope, or the next change to `setSelectionOnly`
- Guard: —
- Override: —
- Outcome: open

### I1-2 — The "not available" notice disappears during a preview's consent when it came from a 503
- Trigger: a user on an encrypted trip presses Create after the video worker went down since the plan was loaded (503, notice shown above the options), then presses Preview → while consent is asked, tracks are decrypted and the plan is fetched again, the notice is gone and the options sit one notice-height higher; it comes back when the step ends.
- Scores: trigger=plausible, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: the video worker has outages often enough that users hit 503s on Create, or the next change to how the busy phases of `_body` choose their notice
- Guard: —
- Override: —
- Outcome: open

## Delivery

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Plan answers both scopes and never asks consent | Opus | S4 | 1 | — | yes | — |
| U2 | Dialog options are local; consent at Preview and Create | Opus | S5 | 1 | — | yes | I1-1, I1-2 |
| U3 | Documents describe the new consent moment | Opus | S3 | 1 | — | yes | — |

U3's Scope was widened by the orchestrator to `docs/plans/README.md`: the plan was missing
from the index and `tests/test_docs_layout.py` failed on the integrated wave 1.
