# Review ledger — Overview framing and faded trip

Subject: docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md
Envelope: plan section "Review envelope" (plus REVIEW.md defaults and the trip-video plans' envelopes)

## Round 1 — 2026-12-04, reviewed at c947c158 (plan uncommitted)

Envelope question (to the owner): an encrypted round-the-world trip can give a client box wider than 360° after unwrapping, which D5 refuses with a 422 — refuse, or clamp to one world width on the client? Answer: clamp on the client (owner approved the recommendation with the table, 2026-12-04); D5 and the envelope updated.

### R1-1 — Tracks decrypted only to compute the bounding box are later sent as tracks, with no tracks consent
- Trigger: owner of an encrypted trip picks Overview + Selection only + Whole trip, accepts the bounds consent ("only the rectangle"), then turns on faded or switches to Full trip → the next request sends the out-of-selection decrypted tracks; the server sees nothing missing, so no tracks consent is shown.
- Scores: trigger=concrete, impact=security, detect=silent, later=expensive, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan D10, U4: box-only lines never enter consented geometry)

### R1-2 — Context legs and frame box misalign for a non-contiguous selection on a trip netting >180° of longitude between selected days
- Trigger: user multi-selects the Sydney day and the New York days of Sydney→Singapore→London→New York, picks Whole trip or faded → the faded route sits 360° away from the animated New York legs and the frame spans a full world width.
- Scores: trigger=concrete (triager raised from plausible), impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan D3, U1: selection legs take their full-trip copy's coordinates)

### R1-3 — A trip_bounds object with a missing key is echoed back by FastAPI's own 422
- Trigger: theoretical — an API caller posting a partial trip_bounds gets its own coordinates back in the 422.
- Scores: trigger=theoretical, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Reject (D11) — only the caller's own input, to that caller; nothing logged or stored
- Revisit when: —
- Guard: —
- Override: —
- Outcome: open

## Round 2 — 2026-12-04, fixes of round 1 only (plan uncommitted, base c947c158)

### R2-1 — The client clamp fixes the box's width but not its position, so a westward multi-loop encrypted trip still gets a 422
- Trigger: owner of an encrypted trip whose out-of-selection encrypted activities wind westward more than 360° + (180° + first longitude) (e.g. from Hawaii, west round the world and 25° more) picks Overview + Selection only + Whole trip → the unwrapped west edge is below −540, the server's ±540 check refuses it → 422, Whole trip unusable on that trip.
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: an owner reports, or the server logs, a 422 from the trip_bounds longitude check; or U4 is edited again for another reason (the fix is a few lines in tripBoundsOf: shift the clamped box so west lies in [−180, 180)).
- Guard: —
- Override: —
- Outcome: open

## Unit review U3 — round 1 — 2026-12-04, reviewed at 9d130c16 (5cd4cead..9d130c16)

No findings, no envelope questions. Clean: the unit review stops (REVIEW.md §6).

## Gates

G1 — 2026-12-04: owner judged the faded trip too faded → G1-1: `_CONTEXT_ALPHA` 48 → 64. Framing and timing not reported yet.

## Unit review U4 — round 1 — 2026-12-05, reviewed at 12676b50 (be18c425..12676b50)

### U4R1-1 — The one-world clamp in tripBoundsOf can produce a box a hair wider than 360 in doubles, which the server refuses
- Trigger: owner of an encrypted trip whose out-of-selection encrypted activities wind eastward more than 360°, with the unwrapped west edge roughly between 64°E and 180°, picks Overview + Selection only + Whole trip and accepts the extent consent → for some west values fl(west + 360) − west rounds to 360 + 2^-44, the server's `> 360` check answers 422, and Whole trip can't be used on that trip.
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: R2-1's triggers (a 422 from either trip_bounds check reported or logged, or U4 edited again); fix both together in tripBoundsOf — shift the clamped box so west lies in [−180, 180), then step east down until east − west ≤ 360 in doubles (or give the server's width check a tolerance); tests with west near 170 and −175.
- Guard: —
- Override: —
- Outcome: open

No Fix now decision: the unit review stops (REVIEW.md §6).
