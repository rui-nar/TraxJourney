# Review ledger — Poster across the 180th meridian (#749)

## Round 1 — 2026-12-14, reviewed at 19465d9b (Fable reviewer, Opus triager)

Envelope question, answered by the orchestrator under the owner's silent delegation (owner to confirm): a new app against an older server is outside the envelope. One tag ships both, and the server is deployed right after tagging (docs/RELEASING.md). U2 now depends on U1, and the plan says so.

### R1-1 — A whole-world frame can be refused with 422 because the 360° width check has no float tolerance
- Scores: concrete (triager corrected from plausible) · wrong-visible · user-visible · cheap · S · local · inferred
- Decision: Fix now — D6
- Reason: Most frames have a non-integer centre, so a width the app capped at 360 lands one float step over it about half the time.
- Outcome: fixed (Decision 2: width measured before the shift and snapped within 1e-6; acceptance test with a non-integer centre)

### R1-2 — A route line is drawn in one world copy only, so on a wide frame the part belonging to the other copy is missing
- Scores: concrete (triager corrected from plausible) · wrong-visible · user-visible · cheap · S · local · inferred
- Decision: Fix now — D6
- Reason: A round-the-world trip on a whole-world poster loses part of its Pacific leg.
- Outcome: fixed (Decision 4: one copy per whole turn whose extent overlaps the frame; acceptance test Sydney → Los Angeles)

### R1-3 — U2 cannot pass its own acceptance inside its Scope
- Scores: concrete · maintainability · user-visible · cheap · S · local · verified
- Decision: Fix now — D7
- Outcome: fixed (U2 Scope names the app_screen.dart chain and both existing test files, as edited)

### R1-4 — U1's API acceptance names status codes the create endpoint never returns
- Scores: concrete · maintainability · user-visible · cheap · S · local · verified
- Decision: Fix now — D7
- Outcome: fixed (201 for the job, 200 for the preview; stub run_poster_job before reading the stored bounds)

### R1-5 — Unclamping x changes the video's tile numbers at band 16 on the 180° edge
- Scores: plausible · degraded-ux · silent · cheap · S · shared · verified (triager corrected from inferred)
- Decision: Guard — D9
- Reason: A sheet piece ending at east = 180.0 at zoom ≥ 15 gives x_max = 2**z without the clamp.
- Outcome: guard added (the x_max clamp is kept for east ≤ 180; a WARNING fires if a box inside the world yields x_max ≥ 2**z; Decision 3 corrected). Round 2 (R2-2) showed the WARNING can only fire on the benign east = 180.0 case, so the clamp is the real protection and the WARNING is no signal.

### R1-6 — normalise_bounds has no rule for non-finite or huge longitudes
- Scores: plausible (triager corrected from theoretical: E2 hostile client) · degraded-ux · logged · cheap · S · local · inferred
- Decision: Defer — D10
- Reason: Hurts only the caller's own job.
- Revisit when: a 500 or a poster job failure shows non-finite or huge bounds in the logs, or poster bounds become reachable from an unauthenticated route.

All decisions approved by the orchestrator under the owner's silent delegation, strictly by REVIEW.md.

## Round 2 — 2026-12-14, reviewed at b73c90f3 (fixes only; Fable reviewer, Opus triager)

R1-1 to R1-4 are resolved.

### R2-1 — U2's "Escalate if" still names "the new test", contradicting the corrected Scope
- Scores: concrete · maintainability · user-visible · cheap · S · local · verified
- Decision: Fix now — D7
- Outcome: fixed (the Escalate bullet lists the four files in Scope)

### R2-2 — The R1-5 WARNING can only fire on the case the plan already calls benign
- Scores: plausible · cosmetic · logged · cheap · S · local · verified (triager corrected from inferred)
- Decision: Defer — D10
- Reason: The only in-world box that trips it is a video sheet piece ending at east = 180.0 at zoom ≥ 15, which the kept clamp already answers correctly. The result is log noise.
- Revisit when: the WARNING appears in production logs, WARNING lines feed an alert, or the clamp condition changes so that a box inside the world could get past it.

Approved by the orchestrator under the owner's silent delegation, strictly by REVIEW.md.

## Round 3 — 2026-12-14, reviewed at 5ff00dea (fixes only; Fable reviewer)

No findings. R2-1 is resolved. The review stops (§6).

## Integrated review, round 1 — 2026-12-14, reviewed at dba541b2 (fix/749-poster-antimeridian against cbdbe82d; Fable reviewer, Opus triager)

### I1-1 — A whole-world frame now needs one more tile column, which can push the preview over its 24-tile cap where the same view fitted before

- Location: flutter_client/lib/src/projects/map_panel.dart (posterBoundsFromCamera) with src/poster/tile_stitcher.py (tile_range_for_bounds, render_basemap cap) and src/poster/poster_renderer.py (_PREVIEW_MAX_TILES = 24)
- Trigger: A user on a very wide, short map viewport zooms out to the whole world, pans so the centre is off 0°, and confirms the frame picker -> the layout preview shows a flat colour with "Map imagery unavailable … exceeding the cap of 24", where the base commit showed the map. The full poster job (cap 4096) is unaffected.
- Scores: plausible · degraded-ux · user-visible · cheap · S · local · inferred
- Decision: Defer — D10
- Reason: Not a floor; the trigger needs an unusual viewport and only the preview falls back, with a visible warning.
- Revisit when: the preview's "exceeding the cap of 24" warning shows up for a whole-world frame in a report or the logs, or the preview tile cap or the app's whole-world bounds change.
- Approved by: orchestrator under the owner's silent delegation, strictly by REVIEW.md.

Round 1 produced no Fix now, so the review stops (§6).

## Delivery

- **Units:**
  - U1 (server) on Opus. Escalated once (X3-style acceptance question, below); verified first time after the ruling.
  - U2 (app) on Sonnet. Verified first time.
- **Escalation:** U1's acceptance said the line [(178,-17),(-172,-14)] on the frame 170..190 projects to two points "closer together than a fifth of the canvas width". That is a plan error: the points are 10° apart on a 20° frame, so the right gap is half the canvas. Orchestrator ruling: the test asserts one projected copy, both points on the canvas and a gap of half the width (within 1%), which still fails for a leg drawn the long way round.
- **Checks:**
  - U1: the 24 new tests failed on 45a99108; 350 poster, tile and video tests passed; collect-only 9728 (tests/test_shell_script_line_endings.py ignored: the container has no git).
  - U2: flutter analyze clean; flutter test 3468 run, one failure in test/project_load_retry_test.dart, which the diff does not touch and which passed 3 of 3 runs alone (timing flake).
  - Full pytest: on the PR's CI (host memory constrained, see #768's delivery).
- **Integrated review:** one round, I1-1 deferred.
- **Plan-review deferrals:** R1-6 and R2-2 remain deferred.
- **Follow-up:** #776, the trip map's fit across the date line (Decision 6).
