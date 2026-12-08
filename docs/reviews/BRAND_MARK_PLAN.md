# Review ledger — Brand mark on posters, videos and share images (#713)

Subject: docs/plans/BRAND_MARK_PLAN.md
Envelope: the plan's "Review envelope" section, plus REVIEW.md defaults

## Round 1 — 2026-12-08, reviewed at 02869238

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.

Envelope questions, answered by the orchestrator:

- *Does a trial (#718) count as a paid plan for removing the mark?* No. The
  owner's decision was "removable on paid plans"; every new account starts
  in a trial, which is when first exports are made. Written into Decision 2
  as an orchestrator default for the owner to confirm.
- *Do `© Mapbox © OpenStreetMap` and `© Esri` satisfy the providers for
  satellite imagery?* Not answerable from the repository; it is the owner's
  reading of the providers' terms. Recorded in the plan's Open decision O2;
  the wording is two constants.

### R1-1 — The poster title card can be placed exactly where the footer mark and map credit go
- Trigger: a Free user drags the title card to the bottom-right corner and generates the poster → title card and footer share a rectangle; one covers the other by an unstated draw order
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 9 — the footer is drawn last and an intersecting title card is moved up; U2 acceptance covers `{x: 1, y: 1}`)

### R1-2 — The share-image strip at the bottom of the canvas lands on the elevation chart's axis labels
- Trigger: any user exports a PNG with the elevation chart on (its default) → the band with the mark and the credit is painted over the chart's bottom axis
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 9 and U5 — the strip sits at the bottom of the map area; the composite function takes the map height and a test checks the rows below it are untouched)

### R1-3 — U5 cannot carry the toggle to the render inside its scope; U4 Do 1 edits files outside its scope
- Trigger: the U5 implementer wires the share modal's toggle to the exporter → must change `ShareAssetSource.renderMapImage` in an out-of-scope file; the unit breaks scope or leaves the toggle unconnected
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U5 scope gains `share_interfaces.dart` and its fakes, and names the path the value travels; U4 no longer touches the hand-written host strings)

### R1-4 — U2 and U3, in one wave, are both told to add `MAP_CREDIT` to `tile_stitcher.py`
- Trigger: the orchestrator runs U2 and U3 in parallel and merges both → duplicate definitions or a conflict
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified (triager: the scope gap is visible in the plan)
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U1 owns the constant; U2 and U3 import it)

## Round 2 — 2026-12-08, reviewed at 70bbe3de (fixes only)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Two findings, both decided by the orchestrator straight from the
REVIEW.md §5 table, with no triager run.

### R2-1 — Decision 2's rule refuses a paying subscriber whose trial outranks the plan they bought
- Trigger: a new account buys Tier 1 during its Tier 2 trial and opens the poster or video dialog → `from_trial` is true, the mark cannot be removed although the Tier 1 card advertises it, until the trial ends
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 2 tests `subscribed_plan`, or the override's plan; U1 acceptance pins the Tier 1-in-Tier 2-trial case)

### R2-2 — The title-card move states neither its order relative to card placement nor a bound at the top margin
- Trigger: a user drags the title card into the bottom-right corner above a pinned memory and the implementer moves it at draw time → placement avoided the un-moved rectangle and the moved title covers the edge of a card; a very tall title card is pushed above the top margin
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 9 — the move happens where the rectangle is resolved, before placement, bounded by the top margin; U2 acceptance covers both)

## Round 3 — 2026-12-08, reviewed at 8f073f7a (fixes only)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07; decided straight from the REVIEW.md §5 table, with no triager
run. No Fix now decision: the plan review stops here (§6).

### R3-1 — Decision 2 reads the override from `plan_state`, which does not expose it; no acceptance case covers an override to Free
- Trigger: the U1 implementer approximates the rule from `PlanState`'s four fields → an account an administrator set to Free over a live subscription can remove the mark; every acceptance case still passes
- Scores: trigger=plausible, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: U1 acceptance gains "override to Free on an account with a live paid subscription → False"; Decision 2 states the rule in `PlanState`'s own fields
- Override: —
- Outcome: guard added (plan)

## Integrated review I1 — 2026-12-08, reviewed at 26ee51d7 (feat/713-brand-mark against origin/main)

No findings.

## Delivery

Split not shown to the owner before dispatch: silent run (owner's instruction of 2026-12-07).

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | The brand constants and the rule for who may remove the mark | Sonnet | — | 1 | no | yes | — |
| U2 | The mark on the poster | Opus | S4 | 1 | no | yes | — |
| U3 | The mark on the trip video | Opus | S4 | 1 (+ one commit after the escalation) | once to the orchestrator (a test stand-in with a fixed signature outside Scope; Scope extended to `tests/test_video_preview_render.py`) | yes | — |
| U4 | Client: the poster and video toggles | Sonnet | — | 1 | no | yes | — |
| U5 | Client: the mark and the map credit on the share image | Opus | S2 | 1 | no | yes; two paths read but not tested (the billing lookup failing, the hand-off between share classes) | — |
| U6 | Documentation and launch checks | Sonnet | — | 1 | no | yes | — |

Checks on the integrated branch (26ee51d7): full Python suite 9214 passed,
39 skipped; `flutter analyze` clean; `flutter test` 3335 passed.
