# Review ledger — Video length options plan

Subject: docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md
Envelope: the plan's "Review envelope" section, REVIEW.md defaults, and the envelopes of TRIP_VIDEO_PLAN, VIDEO_CAMERA_QUALITY_PLAN and VIDEO_PREVIEW_PLAN

## Round 1 — 2026-12-03, reviewed at ad67c3e5

Envelope questions raised: (a) MAX_TILES 3000 vs ~4,500 tiles for a 180 s video — owner: scale the cap over 90 s (plan D13); (b) 180 s previews holding a `default` consumer for ~2 min — owner: previews render only the first 90 s (plan D11).

### R1-1 — Consent geometry outside the selection is sent and written to the job's geometry.json
- Trigger: owner of an encrypted trip consents on Full trip, switches to Selection only, creates → every decrypted line is posted and kept in geometry.json for the job's life, though only the selected days are drawn
- Scores: trigger=concrete, impact=security, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in plan)

### R1-2 — buildDayIndex's rule misstated (only activities advance the carried date); fixture lacks the distinguishing case; existing-video ticker change unlisted
- Trigger: activity 1 May, segment dated 2 May, undated segment; selecting 2 May → a port of the plan's prose draws the undated segment, the map puts it on 1 May; a faithful port moves the existing 30/60/90 ticker for that segment
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in plan)

### R1-3 — Selection videos number days from the first selected day when the trip has no trip_start
- Trigger: trip without trip_start, select days 10–16, make a video → ticker reads Day 1–7 while the app shows Day 10–16
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in plan)

### R1-4 — Real-time pacing undefined for legs not in date order
- Trigger: user drag-reorders items out of date order, ticks Real-time → ticker runs backwards, rest spans misplaced, or a 500
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: a user reports a backwards ticker or failed real-time video on a reordered trip, or U3 cannot build the day axis without defining it
- Guard: —
- Override: user: Fix now — cheap to define now (legs in day order in real-time)
- Outcome: fixed (in plan)

### R1-5 — U5 makes the plan endpoint return 422 video_too_long, contradicting D6
- Trigger: 18-day trip at 10 s/day ticks Real-time → plan request 422, dialog shows an error instead of "Too long" and loses real_time_lengths
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in plan)

### R1-6 — Day axis undefined for a trip with no dated leg
- Trigger: trip of only undated segments opens the dialog → plan request fails, 30/60/90 videos lost
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: such a trip appears in prod or a user report, or U3/U5 compute the axis in a way that raises without a dated leg
- Guard: —
- Override: user: Fix now — define days: 0 / no_dates now
- Outcome: fixed (in plan)

### R1-7 — 180 s videos planned against MAX_TILES 3000 → coarser basemap / lower fixed zoom
- Trigger: user makes a 120–180 s real-time video → plan_bands lowers the top band, fixed modes pick a lower zoom than at 90 s
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/shared, confidence=verified
- Decision: Defer (D8) — depends on envelope question (a)
- Revisit when: the owner answers (a), or G1 / the owner sees a coarser basemap on a long video
- Guard: —
- Override: user: Fix now — envelope (a) answered: scale the tile cap for videos over 90 s (D13)
- Outcome: fixed (in plan)
