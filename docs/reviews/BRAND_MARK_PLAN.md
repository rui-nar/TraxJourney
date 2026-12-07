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
