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

## Round 2 — 2026-12-03, reviewed at 636f89d7 (fixes since ad67c3e5)

### R2-1 — Map date rule + real-time day sort: undated segment after a dated segment dates backwards
- Owner choice: change the map too — a dated segment advances the carried date (plan D8)
- Trigger: ride 1 May, train segment dated 3 May, undated transfer, ride 4 May → fit ticker 1, 3, 1, 4 (today 1, 3, 3, 4); real-time plays the transfer before the train
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/shared, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in plan)

### R2-3 — trip_day_one is not the app's day 1 and silently changes Day N in fit videos
- Trigger: trip without trip_start, journal entry the day before the first ride, selection of app Day 10–16 → ticker Day 9–15
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in plan)

### R2-2 — A leg can end up with no date under corrected D8
- Trigger: segments-only trip whose last segment is undated after dated segments → blank ticker; real-time sort on None
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: the approved R2-1 fix still leaves a leg undated on a trip with a dated leg, or a user reports a blank ticker / failed real-time video on a segments-only trip
- Guard: —
- Override: —
- Outcome: open (expected to vanish with the R2-1 fix: every leg is dated whenever one is)

### R2-4 — U4 makes camera.py import from basemap_bands.py: import cycle, breaks the no-Pillow test
- Trigger: U4 implementer follows step 4 → ImportError, or test_camera_imports_no_framework fails
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in plan)

### R2-5 — U5 calls max_tiles_for, which U4 creates in the same wave
- Trigger: deliver-plan runs U4 and U5 in parallel → U5 lacks the function or writes a colliding copy
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in plan)

## Round 3 — 2026-12-03, reviewed at ddbda946 (fixes since 636f89d7)

### R3-1 — D8 changes only buildDayIndex; the day list, effectiveSegmentDate and the day-share export keep the old rule
- Trigger: ride 1 May, train segment dated 3 May, undated transfer, ride 4 May; tap the 1 May header → the list files the transfer under 1 May, the map no longer highlights it, a 1 May selection video leaves it out
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/shared, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in plan)

### R3-2 — trip_span omits encounter dates, so day 1 still differs from the app's
- Trigger: no trip_start, encounter dated the day before the first ride → app Day 2, video Day 1
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in plan)

### R3-3 — trip_span in src/billing/trip_days.py pulls sqlmodel into the video core
- Trigger: U2/U3 implementer imports trip_day_one from legs.py or timeline.py → test_camera_imports_no_framework fails
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in plan)

Owner 2026-12-03: no fourth round; the integrated review at delivery covers these fixes.

## Unit review U5 — round 1 — 2026-12-04, reviewed at f76441f2 (77db6460..f76441f2)

Triage approved by the orchestrator under the owner's delegation of 2026-12-03 (no floor applies).

### U5R1-1 — The full-trip day axis builds every calendar day before the 180 s cap is checked
- Trigger: segments dated 0001-01-01 and 9999-12-31, then repeated parallel POST /video/plan → each request holds ~3.65M dates (~150 MB) in memory
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: the guard's warning fires (comes back as concrete with that evidence)
- Guard: day_axis computes the span from ordinals before building the list and logs a WARNING (span, first and last date) when it exceeds 1,000 days
- Override: —
- Outcome: open (guarded); triager notes the real fix (count = max−min+1, cap before the list) is also S/local if the owner overrides

## Unit review U6 — round 1 — 2026-12-04, reviewed at e12dd95c (6ec7bd2a..e12dd95c)

Triage approved by the orchestrator under the owner's delegation of 2026-12-03.

Envelope questions raised: (a) is a new client against a server without U5 (store build released before the deploy, or an older self-hosted server via "Self-hosting?") in the envelope? — provisionally **yes** (orchestrator, conservative reading), pending owner; U6R1-4 becomes D1 reject if the owner answers no. (b) a single selected activity gives its whole day (D7) — settled by the owner's earlier answer "whole days, like the map".

### U6R1-1 — Real-time disabled as "nothing here is dated" when the plan could not be computed (encrypted trip, no quota or no worker)
- Trigger: free-plan owner of an encrypted dated trip with no videos left opens the dialog → server answers days=0, legs=0 without geometry → subtitle says the trip is undated
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (86ceedda)

### U6R1-2 — Declining consent for the rest of the trip after Selection only → Full trip closes the dialog and drops the session
- Trigger: consent a selection, preview, tap Full trip, answer No → dialog pops, selection geometry and preview lost
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (86ceedda)

### U6R1-3 — Consent prompt loops when the server's scope has an encrypted activity the client's day index lacks
- Trigger: encrypted activity added or re-dated on another device after the trip loaded; Selection only → accept → same 409 again
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a user reports repeated consent prompts on a selection video; the server's and the client's in-scope encrypted sets differ on fresh data; the owner confirms envelope question (a) or a store build ships before the U5 server deploy (I2-1 is a second route); fix together with I2-1 (one check in _fail)
- Guard: —
- Override: —
- Outcome: open

### U6R1-4 — Against a server without U5, "Selection only" silently makes and charges a full-trip video; 10 s is a 422
- Trigger: store build pointed at an older (self-hosted or not-yet-deployed) server → `days` dropped by Pydantic, full-trip video charged
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3, floor F3) — on the provisional answer to envelope question (a)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (86ceedda)

U6R1-1, U6R1-2, U6R1-4 fixed in 86ceedda (fixtures default to a current server in 42604f6c); each new test fails with its fix reverted.

## Unit review U6 — round 2 — 2026-12-04, reviewed at 42604f6c (e12dd95c..42604f6c)

Triage approved by the orchestrator under the owner's delegation of 2026-12-03.

### U6R2-1 — "Try again" after a failed scope switch loses the scope-switch kind; declining then closes the dialog
- Trigger: Selection only preview → Full trip → plan or track fetch fails → Try again → consent → No → dialog closes, geometry and preview lost
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a user reports the video dialog closing after "Try again", or the consent/retry routing in video_job_notifier.dart is changed again (then fold in: loadPlan passes scopeSwitch while _beforeScopeSwitch is set, cleared on a successful plan)
- Guard: —
- Override: —
- Outcome: open

## Integrated review — round 1 — 2026-12-04, reviewed at c0f0a55a (da25257e..c0f0a55a)

Triage approved by the orchestrator under the owner's delegation of 2026-12-03.

Envelope questions raised: the seconds-per-day steps, the 180 s cap and the 90 s preview cap are compiled into the client — should store builds read them from the server? Provisionally **no** (orchestrator, triager agrees): a frozen contract; a later server change to them must handle E5 itself. Pending owner.

### I1-1 — On an encrypted trip the dialog asks consent for the whole trip before Selection only can be chosen
- Trigger: owner of an encrypted trip selects two days, opens Create video → the first (full-trip) plan asks consent for every encrypted track; No closes the dialog; an undecryptable track outside the selection makes the selection unreachable
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (984f8936)

### I1-2 — Poster summary period now follows trip_span (day notes and encounters), unlisted in Boundaries crossed
- Trigger: trip without trip_end, a day note after the last activity → poster period "1 May – 20 May" instead of "1 May – 12 May"
- Scores: trigger=concrete, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local (corrected from shared), confidence=verified
- Decision: Fix now (D7) — record the change (plan, release note, pinning test), keep the one rule
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (27558d4b)

### I1-3 — No test pins that the strict float seconds_per_day accepts a JSON integer (Flutter web sends 1.0 as 1)
- Trigger: none found — pydantic v2 strict float accepts an int (checked in the test venv: `{"s": 1}` → 1.0)
- Scores: trigger=theoretical, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11)
- Revisit when: a pydantic upgrade changes strict float, or G2's web run gets a 422 on an integer seconds_per_day
- Guard: —
- Override: —
- Outcome: rejected

## Integrated review — round 2 — 2026-12-04, reviewed at 822e8872 (67561463..822e8872)

Triage approved by the orchestrator under the owner's delegation of 2026-12-03. Flagged to the owner: I2-1 and U6R1-3 share one S/local fix in `_fail`; an override to Fix now would start round 3 (the last before the cap).

### I2-1 — Against an older server, Selection only from fullTripDeclined (or the error view) loops on consent for an encrypted trip
- Trigger: store build against a server without U5, encrypted trip, decline the full-trip consent, choose Selection only → old server ignores days, 409 lists activities outside the selection; the client never sends them (D9), so every accept gets the same 409
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: the owner confirms envelope question (a), or a store build ships before the U5 server deploy; any report of repeated consent prompts on a selection video; whenever U6R1-3 is fixed (same change)
- Guard: —
- Override: —
- Outcome: open

## Delivery

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | 10 s cards and budget | Sonnet | — | 1 | X3 (fixture length) → X1 → Opus (U1b) | no | — |
| U1b | Route-clip fixtures for 10 s | Opus | X1 | 1 | — | yes | — |
| U2 | One day rule (item_days, trip_span) client and server | Opus | S3 | 1 | — | yes | I1-2 |
| U3 | Options, per-day timeline and pacing | Opus | S4 | 1 | — | yes | U5R1-1 |
| U4 | Camera and overlay on rest days, tile budget | Opus | — (owner override from Sonnet) | 1 | — | yes | — |
| U5 | API, renderer, bench, docs | Opus | S4 | 1 | — | yes | U5R1-1 |
| U5g | Guard for U5R1-1 | Sonnet | — | 1 | — | yes | — |
| U6 | Dialog: 10 s, Real-time, Full trip / Selection only | Opus | S5 | 1 | — | yes | U6R1-1, U6R1-2, U6R1-3, U6R1-4, U6R2-1, I1-1, I2-1 |
| U6f | Fixes U6R1-1/2/4 | Opus | S5 | 1 | — | yes | U6R2-1 |
| I1a | Fix I1-1 (consent order) | Opus | S5 | 1 | — | yes | I2-1 |
| I1b | Record I1-2 (poster period) | Sonnet | — | 1 | — | yes | — |

## Gates

**G1 — passed 2026-12-04**, on val at v0.55.0 (bench, 1080p, "Trip 2026 - test", 174 days at
1 s/day = 179.5 s, 5385 frames):

| Camera | elapsed_s | setup_s | ms/frame | tiles | peak RSS renderer / ffmpeg | prefetch misses |
|---|---|---|---|---|---|---|
| variable | 847.42 | 5.93 | 157.4 | 3405 | 546 / 329 MB | 0 |
| fixed | 789.62 | 18.82 | 146.6 | 5305 | 533 / 449 MB | 0 |

Both under half the 1800 s timeout and within `max_tiles_for(180)` = 6000. A 10 s video
rendered in 40.7 s (300 frames, 175 tiles). Owner's eyes: the fixed video's map as sharp as
the variable one's (no band visibly lowered), the 10 s title card readable, rest days hold
the marker still while the date ticks.

Found on the way:
- **G1-1 (fixed, PR #672, v0.55.1):** a selection's days got screen time even outside the
  trip. A bench day list starting two months before day one rendered 59 empty days from
  "Day -58". The app can't send such days; the API and the bench took them. Owner decision:
  refuse with 422 `days_outside_trip` naming the days. Plan E2 note narrowed to match.
  Traces to U3 (`day_axis` takes the selection as given) and the plan's E2 note ("unknown days
  are allowed").
- **G1-2 (open, owner deciding):** `--camera fixed` looks like variable zoom on a real-time
  video. By design (VIDEO_CAMERA_QUALITY_PLAN D3): `fixed` pulls out to the clip's fit for a
  leg faster than 1.5 frame widths/s, and at 1 s/day nearly every day's leg is that fast.
  `fixed_strict` (the dialog's switch off) holds one zoom. Options put to the owner: accept;
  raise the pan limit in real-time mode only; a day-based zoom (needs a plan).

**G2 — passed 2026-12-04**, on val, web and Android: a selection-only real-time preview and
video over non-consecutive days, and a 10 s video.
