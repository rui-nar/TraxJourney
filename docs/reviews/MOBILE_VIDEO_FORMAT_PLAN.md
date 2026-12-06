# Review ledger — Mobile (9:16) trip video format (#621)

Subject: docs/plans/MOBILE_VIDEO_FORMAT_PLAN.md
Envelope: the plan's `## Review envelope` plus REVIEW.md defaults

## Round 1 — 2026-12-06, reviewed at d159c3f4

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.

Envelope questions raised, answered with orchestrator defaults, owner to
confirm:
- Q1: is a new client talking to an older server inside the envelope? Yes,
  as VIDEO_OVERVIEW_FRAMING_PLAN D8 treated it.
- Q2: does the feed safe area protect the route and marker too, or only
  TraxJourney's own overlays? Only the overlays (HUD and cards).

### R1-1 — No capability signal for `format`, so a new client against an older server spends a quota video on Wide without saying so
- Trigger: a client with the Format control talks to a server that predates it → the user picks Mobile, the server ignores the field, renders 1280×720 and counts a video; nothing says so.
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=expensive, fix=S/local, confidence=verified
- Decision: Fix now (D5, floor F4)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: `VideoPlanOut.formats`; the client offers Mobile only when listed)

### R1-2 — Portrait frames run past the Mercator poles on long-haul trips and show black bands
- Trigger: a user makes a Mobile video of a trip with a long-haul flight (Paris–Tokyo, London–Los Angeles) → during the flight clip, and on the cards of a trip spanning over ~125° of longitude, the top or bottom of the frame is black.
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/shared, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: D6 portrait-only clamp; new unit U6)

### R1-3 — U1 cannot both store `format` on every row and leave existing assertions unmodified
- Trigger: the U1 implementer stores `"format": "wide"` → the exact-dict request assertions fail → the unit escalates on its first run.
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: `format` stored for mobile only)

### R1-4 — Preview box takes the selected format instead of the shown preview's, and a full-width 9:16 box is ~675 px tall
- Trigger: a user makes a Wide preview then taps Mobile → the dimmed 16:9 image is letterboxed in a 9:16 box and the dialog grows by hundreds of pixels; a real Mobile preview is drawn ~380×675.
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified (corrected from inferred)
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: aspect from the preview's settings, portrait box capped at 360 px)

### R1-5 — The overlap rule's stated triggers do not exist in the HUD, and its test cannot be written from real input
- Trigger: the U2 implementer looks for a place name to lengthen → the HUD has none → stacking code goes into shared panel placement for an unreachable case.
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local (corrected from shared), confidence=verified (corrected from inferred)
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: no stacking; a no-overlap test with the widest realistic HUD content)

### R1-6 — The safe area moves the HUD and cards but not the route
- Trigger: a Mobile overview video of a north–south trip is posted to a vertical feed → the route's southern end sits in the bottom 20 % the feed's UI covers.
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=M/shared, confidence=inferred
- Decision: Reject (D1)
- Revisit when: the owner widens Q2 to cover the route and marker.
- Guard: —
- Override: —
- Outcome: —

### R1-7 — Units miss fields DELIVERY.md §1 requires
- Trigger: deliver-plan routes the units → U3 and U5 name no example (S2 fails), and U2–U5 lack the X3 escalation clause.
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended)

## Round 2 — 2026-12-06, reviewed at 1823f2f5 (fixes since d159c3f4)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
No floor applies. No envelope questions.

Orchestrator default, owner to confirm (R2-2): in portrait, the overview (the
overview camera's held shot and the title and end cards) keeps the whole route
and accepts black bands for trips spanning more than ~172° of longitude; the
moving cameras keep the zoom floor and never show black.

### R2-1 — The overview HUD layout search keeps using the unclamped overview shot, so in portrait it picks panel corners against a route drawn elsewhere
- Trigger: a Mobile overview-camera video of a trip spanning ~125°+ of longitude (Paris–Tokyo) → the drawn frame is shifted by the clamp, but the HUD footprint is computed from the unclamped shot → a panel can sit on the route or marker although a clear corner existed.
- Scores: trigger=concrete (corrected from plausible), impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local (corrected from shared), confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: the clamp is applied inside `overview()`, which the overlay calls; U6 tests that they agree)

### R2-2 — With the zoom floor, a Mobile overview of a trip spanning more than 202.5° of longitude never shows part of the route, and the marker leaves the frame
- Trigger: a round-the-world trip, Mobile, overview camera → about 44 % of a 360° route is never shown and the marker travels out of frame; the cards crop the same way.
- Scores: trigger=concrete (corrected from plausible), impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: the overview gets the y clamp only; the zoom floor applies to the moving cameras; U6 test added)

## Round 3 — 2026-12-06, reviewed at 0b0b5bf7 (fixes since 1823f2f5)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
No floor applies; decided by the table. No envelope questions.

This is the last plan round REVIEW.md §6 allows. The R3-1 fix is not
re-reviewed as a plan; the integrated review of the delivered diff checks it
in the code, with the U6 tests that now pin it.

The R2-2 orchestrator default is narrowed by R3-1: only the overview camera's
held shot goes without the zoom floor; in the variable and fixed modes the
cards are floored like the rest of the path.

### R3-1 — D6 says the cards get no zoom floor, but in the variable and fixed modes the card frames are part of the floored path
- Trigger: a Mobile video with the variable or fixed camera of a trip spanning more than ~172° → the card frames come from `_follow`'s `home = overview()` and are floored, against D6; exempting them instead fails U6's own test and steps the zoom at the hand-off.
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended: only the overview camera's held shot is unfloored; the whole moving path, cards included, is floored; U6 test pins continuity)

### R3-2 — In a Mobile preview the overlay's overview shot is computed at 180×320 and hits MIN_ZOOM from ~108° of longitude, so the HUD corner search disagrees with the drawn frame
- Trigger: a user previews a Mobile overview-camera video of a Paris–Tokyo trip → the preview's HUD corners are chosen against a footprint ~1.27× larger and shifted, so the preview can show panels on the route, or in other corners than the final video.
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=M/shared, confidence=inferred
- Decision: Defer (D8)
- Revisit when: a preview's HUD corners are seen to differ from the video's, or the preview's overlay is next reworked. The same mismatch exists today for wide previews of trips over ~191°.
- Guard: —
- Override: —
- Outcome: open

## Integrated review — round 1 — 2026-12-06, reviewed at 5710363b (branch against origin/main)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
No floor findings, no envelope questions.

| id | title | decision | rule | reason |
|---|---|---|---|---|
| I1-1 | Long trip title cropped on the Mobile preview's cards | Fix now | D7 | concrete (35-character names are ordinary), S/local; the preview misrepresents the video |
| I1-2 | docs/VIDEO.md gives `python -m src.video` flags it does not take | Fix now | D7 | verified, concrete, S/local, in docs this branch adds |

### I1-1 — A long trip title is cropped by the frame edges on the Mobile preview's title and end cards
- Trigger: a user whose trip name is longer than about 35 characters picks Mobile and taps Preview → on the 180 px wide preview the title and the end card heading run past both frame edges; the 720/1080 px video fits them.
- Scores: trigger=concrete, impact=degraded-ux (triager raised from cosmetic), detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Evidence: `_fit_stack` (src/video/overlay.py) returns at 8 px whether or not the text fits; at 180 px the fit width is 153 px; no test at preview size.
- Decision: Fix now (D7)
- Outcome: fixed in a28da0f9

### I1-2 — docs/VIDEO.md says `python -m src.video` takes --format and --height; it takes neither
- Trigger: a maintainer runs `python -m src.video ... --format mobile` per the doc → argparse exits 2.
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Evidence: src/video/__main__.py has no --format or --height; only bench.py has --format.
- Decision: Fix now (D7)
- Outcome: fixed in a28da0f9

## Integrated review — round 2 — 2026-12-06, reviewed at a28da0f9 (fixes since a4d0a71b)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
No floor findings, no envelope questions.

| id | title | decision | rule | reason |
|---|---|---|---|---|
| I2-2 | The card test does not reach the end-card row ellipsis | Fix now | D7 | concrete test gap, S/local |
| I2-1 | `_ellipsize` is quadratic in the name length | Guard | D9 | plausible, silent, degraded-ux, no floor |
| I2-3 | The cut can split a flag or a VS16 emoji | Defer | D10 | plausible, cosmetic, user-visible |

### I2-1 — _ellipsize re-measures the whole string once per removed character, so an oversized trip name costs quadratic time when the cards are built
- Trigger: a user creates a trip whose name is thousands of characters long (no length limit on the name) and requests a preview or a video → each card build runs about len(name) full measurements, holding the single video worker.
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Guard (D9). Guard: count the loop passes in `_ellipsize`; past 64, log one warning with the original length, the final length and the elapsed ms.
- Outcome: guard added in ab2a6cda

### I2-2 — The new card test does not reach the end-card row ellipsis; it would pass with that line removed
- Trigger: a maintainer drops the row `_ellipsize` call in `_end_card` → the test still passes because every built-in row fits at 180 px.
- Scores: trigger=concrete, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D7). A row long enough to need it (a mode outside MODE_LABELS with a long name falls back to its title); if no real input reaches the line, say so instead.
- Outcome: fixed in ab2a6cda

### I2-3 — The ellipsis cut is per code point, so it can split a flag or a variation-selector emoji at the cut position
- Trigger: a trip name that overflows the Mobile preview card with a flag emoji exactly at the cut → a lone regional-indicator glyph before "…".
- Scores: trigger=plausible, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10). Revisit when a user reports a broken flag or emoji beside "…", or grapheme-aware cutting is added elsewhere in the overlay or poster code.
- Outcome: deferred

## Integrated review — round 3 — 2026-12-06, reviewed at ab2a6cda (fixes since 68f85c8a)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
No floor findings, no envelope questions, nothing to fix. Review closed.

| id | title | decision | rule | reason |
|---|---|---|---|---|
| I3-1 | No test pins the quiet side of the 64-pass threshold | Defer | D10 | plausible, logged, maintainability |

### I3-1 — No test pins the quiet side of the 64-pass threshold
- Trigger: a maintainer lowers `_ELLIPSIZE_SLOW_PASSES` or rewrites the condition → every 40–60 character title on a Mobile preview logs a warning per card build, and the suite stays green.
- Scores: trigger=plausible, impact=maintainability, detect=logged, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10). Revisit when a change touches `_ellipsize` or its threshold, or the warning appears in production for a title under about 100 characters: add a caplog no-records assertion to the existing 1–64 pass test.
- Outcome: deferred

## Delivery — 2026-12-06

Delivered under the owner's delegation of 2026-12-06 (silent run; the
orchestrator approved the split and every triage by the rules).

| unit | goal | route | attempts | verdict | commit |
|---|---|---|---|---|---|
| U1 | `format` field, frame sizes, plan lists formats | Opus | 1 | pass | 922cac72 |
| U6 | portrait camera frames stay inside the world | Sonnet | 1 | pass | bb040d52 |
| U2 | overlay from the short side, fitted cards, portrait safe area | Sonnet | 1 | pass | b41fc900 |
| U3 | preview size and bench follow the orientation | Sonnet | 1 | pass | d7ec86f8 |
| U4 | Wide / Mobile control in the video dialog | Opus | 1 | pass | 6d7e93b3 |
| U5 | docs | Sonnet | 2 (verifier: black-band threshold was 202°, is 172°) | pass | 904aa7f5, 4d54c85f |
| F1 | benchmark peak RSS measured in a fresh process | Sonnet | 1 | pass | a13be7d1 |
| F2 | integrated review I1-1, I1-2 | Sonnet | 1 | pass | a28da0f9 |
| F3 | integrated review I2-1 (guard), I2-2 | Sonnet | 1 | pass | ab2a6cda |

- Escalations: none.
- Benchmarks (VIDEO_BENCH=1, quiet container): Wide 1080p 94.3 ms/frame,
  peak 483 + 323 MB; Mobile 1080×1920 87.9 ms/frame, peak 479 + 326 MB.
  An earlier run at 156.6 ms/frame was CPU contention from parallel suites.
- Integrated review: 3 rounds; Fix now I1-1, I1-2, I2-2; Guard I2-1;
  Deferred I2-3, I3-1.
- Orchestrator defaults, owner to confirm: Q1/Q2 answers, the safe-area
  fractions (top 10 %, bottom 20 %, right 12 % for the bottom-right panel),
  the overview camera showing the whole route without the zoom floor, and
  shortening card text with "…" when it cannot fit at the floor size.
- Owner: check a Mobile preview and a Mobile render on validation after the
  deploy; graphify update after merge.
