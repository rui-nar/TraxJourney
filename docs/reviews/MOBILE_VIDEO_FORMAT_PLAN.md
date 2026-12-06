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
