# Video length options — 10 s, real-time pacing, selection only

## Problem

The trip video dialog offers three lengths (30, 60, 90 s) and always animates the whole
trip, with clip time shared by √(real duration) (TRIP_VIDEO_PLAN D4). The owner wants
three changes (2026-12-03):

1. **A 10 s length**, for a short social clip.
2. **Real-time pacing:** a "Real-time" checkbox with a seconds-per-day field. Every day
   gets the same screen time, so a 30-day trip at 1 s/day is 30 s of trip. Today a quiet
   week and a busy one get very different time, and long trips are squeezed into 90 s.
3. **Full trip / Selection only:** a video of just the days selected in the trip view,
   for example one week of a long trip.

## Current state

- **Lengths:** `LENGTHS = (30, 60, 90)` and `VideoLength = Literal[30, 60, 90]`
  (`api/video.py:93`, `:99`), `kVideoLengths` (`flutter_client/lib/src/api/video_api.dart:31`).
  `length_s` is not a DB column; it lives in `videojob.request_json`, which the runner
  passes to `render_video` / `render_preview` (`src/video/job_runner.py:241`).
- **Cards and budget** (`src/video/pacing.py:17-42`): fixed `TITLE_S = 2.5`, `END_S = 3.0`,
  so `clip_budget_s = total − 5.5` and `max_clips = floor(budget / 1.5)` (30→16, 60→36,
  90→56). At 10 s that would leave 4.5 s and 3 clips. `Timeline` stores `title_s`/`end_s`
  but `sample()` still tests the module `TITLE_S` (`timeline.py:223`). The overlay fades the
  cards from the timeline's attributes (`overlay.py:823`, `CARD_FADE_S = 0.5`).
- **Pacing:** `group_clips(legs, n_max)` merges legs into at most `n_max` clips; a
  `PacingPolicy` (`SqrtBudgetPolicy`) gives each clip its time; inside a clip,
  `Timeline._time_subs` shares it by √(real_s) and `ease_clock` eases each clip's start and
  end. The camera's clips are the timeline's clips (`camera.py`): cuts and fly-tos at clip
  boundaries, `FOLLOW_MIN_S = 1.0`, `TRANSITION_S = 0.6`, fixed-zoom pan speeds per sub-leg.
- **Legs** (`src/video/legs.py:290`): every item of the trip in item order; a leg carries
  `date` only (activity `start_date_local.date()`, segment `date`), and `_fill_dates` gives
  an undated leg the previous *leg's* date, or the next one's. Activity dates and
  `moving_time` are plaintext even on encrypted trips (docs/ENCRYPTION.md, "What stays
  plaintext"). No way to restrict to a subset.
- **Plan endpoint** `POST …/video/plan` returns `clip_counts` for each of `LENGTHS`
  (`api/video.py:445`). Create and preview take `VideoRequest {length_s, height, camera,
  decrypted_geometry}` and store `{length_s, width, height, camera}`.
- **Consent:** the server's 409 lists every encrypted activity of the trip
  (`api/video.py:284`); the client decrypts exactly those (`buildConsentGeometry`).
- **Selection in the client:** `SelectionFacet` holds `selectedDay`, `selectedDays` and
  `filters`. Filters work **per day**: `ProjectFilterMixin._matchingDays` turns them into a
  set of day keys written to `selectedDays`. The map highlights whole days through
  `buildDayIndex(items, activityById)` (`map_panel.dart:209`): an activity's day is its
  `start_date_local` date, a segment's is its own `date`; an undated item takes the date
  of the last **activity** before it (only activities advance the carried date, line 219:
  a dated segment does not), and an undated item with no dated activity before it belongs
  to no day. `dayForSelection` (`map_panel.dart:249`) gives a selected activity's or segment's day
  by the same rule.
- **Measured** (VIDEO_RENDER_TIME_PLAN, val VPS): 90 s 1080p variable ≈ 138 ms/frame
  (372 s); 60 s preview ≈ 40 s variable; preview renderer ≈ 330–340 MB.
  `JOB_TIMEOUT_S = 1800`, `PREVIEW_JOB_TIMEOUT_S = 300`.

## Decisions

| # | Decision | Reason | Rules out |
|---|---|---|---|
| D1 | **Lengths 10, 30, 60, 90 s** in the default ("fit") pacing. | Owner. | Free-form lengths. |
| D2 | **Cards scale with the clip budget *B*:** title = `min(2.5, B / 7.5)`, end = `min(3.0, B / 5)`. A length *L* maps to the one *B* with `B + title(B) + end(B) = L`. 10 s ⇒ title 1.0 s, end 1.5 s, B = 7.5 s, `max_clips` = 5. 30/60/90 s are exactly as today (B = L − 5.5), so their timelines, camera paths and goldens don't change. `Timeline.sample` uses the timeline's own `title_s`. | Owner: shorten the cards at 10 s. One rule serves presets and real-time lengths. | Dropping the cards at 10 s; fixed 5.5 s of cards (4.5 s of trip). |
| D3 | **Real-time pacing** (`pacing = "per_day"`, `seconds_per_day` *s* ∈ {0.5, 1.0, …, 10.0}): the video's **day axis** is every calendar day from the first to the last leg day (full trip), or the selected days (D7). Each day on the axis gets exactly *s* seconds, so B = days × *s* and the total length is B plus the D2 cards. **In real-time, legs play in day order** (a stable sort by day, item order within a day), so a trip whose items were dragged out of date order still runs its ticker forward (review R1-4). **A trip with no dated leg has no day axis:** the plan returns `days: 0` and every `real_time_lengths` entry `null`, the checkbox is disabled, and a `per_day` create or preview is a 422 `no_dates`; fit videos work as today (review R1-6). | Owner. The 0.5 s step keeps the set of lengths finite (D6). | Free decimals; a total length chosen by the user; playing real-time legs in item order. |
| D4 | **Inside a day, legs share the day's *s* seconds in proportion to their real duration** (linear, not √). A day whose legs have no real duration shares it evenly. A leg belongs to its start day (legs only carry a date); a leg spanning midnight is shown on its start day. **Rest days** (days on the axis with no leg) are idle spans: the marker stays where it is, the date ticker shows that day, the speed badge is hidden. An idle span before the first leg holds the marker at the first leg's start. | Owner: rest days shown; true calendar pace. | Skipping rest days; √ shares inside a day. |
| D5 | **Real-time keeps the camera's clips separate from the day timing.** Legs are grouped by `group_clips(legs, max_clips(L))` as today; each clip's duration is the sum of its legs' and idle spans' times (an idle span belongs to the clip before it, or to clip 0 when it comes first); then any clip shorter than `MIN_CLIP_S` merges into its shorter neighbour until none is left or one clip remains. The clock is **linear, no easing**, so day *k* starts exactly at `title + k × s`. | One camera cut per 0.5 s day would be unwatchable; easing would move the day boundaries the user asked to be fixed. | One clip per day; eased clips in real-time. |
| D6 | **Cap 180 s total, still one video of quota.** A minimum too: B is at least 7.5 s (the 10 s video), so a short selection at a small *s* gives a 10 s video with each day stretched (the dialog says "10 s (minimum)"). The plan endpoint returns the total length for **every** allowed *s* (`real_time_lengths`), `null` when over 180 s, so the client never re-implements the formula. **Only create and preview** refuse over 180 s (422 `video_too_long`); the plan endpoint never does — it answers 200 with `null` lengths so the dialog can say "Too long" and offer a smaller *s* (review R1-5). | Owner. 180 s at 1080p ≈ 745 s of render on the VPS, inside the 1800 s timeout. | 300 s; a cap per plan tier. |
| D7 | **Selection = whole days, like the map** (owner): the client sends `days`, the set of day keys the map highlights — `selectedDays` when not empty (multi-select or filter-matched days), else `{selectedDay}`, else the day of the selected activity or segment (`dayForSelection`). The server keeps every item whose day is in `days`, by **one server function, `item_days(project)`, that ports `buildDayIndex`'s rule** (dates are plaintext). Days not in the set are jumped: non-consecutive days play back to back. "Day N" stays numbered from the trip's start: day 1 is the app's day 1 — `trip_start`, else the earliest dated thing in the whole trip (activities, memories, journal entries, encounters, segments and day notes; review R3-2), as `dayTripNumbering` counts it — never the first leg of the selection (reviews R1-3, R2-3). "Selection only" is disabled when there is no such day. | Owner: whole days, gaps jumped, filters respected (they already act as day sets). The server decides from plaintext dates, so nothing about the selection depends on encrypted fields, and one rule decides on both sides. | Item-level filtering; sending item ids (the server can't check a filter, and ids would duplicate the day rule's outcome without the days themselves, which real-time needs). |
| D8 | **One day rule for items, on the map and in the video** (reviews R1-2, R2-1; owner 2026-12-03): a dated item keeps its own date; an undated item takes the date of the last dated **item** before it — activity *or segment* (a skipped activity counts); with none, the next dated leg's (today's back-fill). The app's four copies of this rule — `buildDayIndex` (map), `_buildDisplayList` and `effectiveSegmentDate` (day list, `activity_panel.dart`) and `dayRoutePoints` (day share, `share_day_bounds.dart`) — each change by one line so a dated segment also advances the carried date (review R3-1); the server's `item_days` ports the result, and it decides leg dates everywhere, replacing `_fill_dates`' forward rule. | The date ticker, the day axis and the selection agree with the map, and dates never run backwards along the trip (a transfer after a train dated 3 May is on 3 May). Every leg is dated whenever one is. Visible changes (listed in Boundaries): on the map, an undated item after a dated segment is now highlighted on that segment's day; in videos, an undated segment after a skipped dated activity shows that activity's date. | Two date rules; the map's old rule, which dated a transfer before the train it follows. |
| D9 | **Consent, decryption and upload cover the included items only** (review R1-1). The 409 lists the encrypted activities among the items the request will draw. The client keeps the geometry it has decrypted in memory for the dialog session, but **sends only the ids in the current scope** (for a selection: the activity ids of the selected days through `buildDayIndex`). The server also **drops any geometry key outside the scope before writing `geometry.json`** (after validating it as today), so stray plaintext never reaches disk. Switching to the full trip after consenting to a selection asks consent for the rest. | Decrypt, send and keep only what the video shows. | One consent for the whole trip; storing out-of-scope geometry. |
| D10 | **One request model and one timeline builder for API and worker:** a new `src/video/options.py` holds `VideoOptions` (length, pacing, seconds per day, days) parsed from the request dict, and `timeline_for_options(project, options, geometry, fps)`. `request_json` stores `length_s` (the computed total), `pacing`, `seconds_per_day` and `days` (sorted, only when selection). The API's computed length and the worker's are the same code. | Today the API and the renderer each call `timeline_for_project(length_s)`; with two more inputs, a second copy would drift. | Recomputing in the renderer from different code. |
| D11 | **Preview honours all three options** through the same request, but **renders at most the first 90 s of video time** (owner, review round 1): for a longer video, preview frames stop at 90 s (720 frames at 8 fps) and the dialog's caption says "Preview shows the first 90 s". | It must show what the video will be, while a preview keeps today's bound on the shared `default` queue and memory. | 180 s previews holding a `default` worker ~2 min. |
| D13 | **Tile budget scales for long videos** (owner, review R1-7): `max_tiles_for(length_s) = 3000 × max(1, length_s / 90)`, used by `plan_bands` and `fixed_zoom`; 10–90 s keep 3,000, a 180 s video gets 6,000. | A long video keeps the basemap detail and fixed zoom of a 90 s one. | A coarser map on long videos. |
| D12 | **Dialog:** Length segments 10/30/60/90 with clip counts; a "Real-time" checkbox under them, which greys the segments and shows a seconds-per-day field (0.5–10, step 0.5, with − / + buttons) and the resulting length ("47 s", "10 s (minimum)", or "Too long — max 180 s" with Create and Preview disabled); a "Full trip / Selection only" segmented choice above Length, with the selected day count ("Selection only · 6 days"). Changing scope re-runs the plan request. The preview is marked out of date when any of the new settings change. | Owner. | Auto-preview. |

## Review envelope

REVIEW.md defaults and the trip-video envelopes (TRIP_VIDEO_PLAN, VIDEO_CAMERA_QUALITY_PLAN,
VIDEO_PREVIEW_PLAN, including E6's consented-geometry exception) apply. New points:

- **Longer renders:** videos up to 180 s (was 90 s) on the same 2-vCPU VPS shared by
  prod and val; the 1800 s timeout must hold at 1080p (measured at G1). Previews stay
  bounded at 90 s of video time (D11), so their queue time and memory are as today.
- **Mapbox tiles** grow with length: up to 6,000 per 180 s video (D13). Accepted.
- **`days` is untrusted input** (E2): at most 1,000 entries, each an ISO date; duplicates
  collapse. A day inside the trip with nothing on it is a rest day; a day outside the trip
  (before day one or after its last day, `trip_span` widened to every item's day) is
  refused with 422 `days_outside_trip` naming those days (owner, 2026-12-04, after the
  G1 bench rendered "Day -58").
- **Deploy-order window (accepted, as in #518/#519):** during `docker compose up -d` an old
  worker may take a new job; it ignores `pacing`/`days` and renders the full trip at the
  stored `length_s`. The user can make it again.

## Boundaries crossed

- **API (additive):** `VideoLength` gains 10. `VideoPlanRequest` and `VideoRequest` gain
  optional `pacing` (`"fit"` default | `"per_day"`), `seconds_per_day` (required with
  `per_day`, else refused), `days` (optional list of dates; absent = full trip). The plan
  response gains `days` (day-axis length for the scope, 0 without dates),
  `real_time_lengths` (`{"0.5": 12.0, …, "10.0": null}`) and `clip_counts["10"]`. New 422
  details `video_too_long` and `no_dates` (create and preview only). Old clients send none of the new fields and get today's behaviour; old
  clients never see 10 s.
- **Stored data:** `request_json` gains keys; no schema change, no migration. Existing
  rows (no `pacing` key) read as fit, full trip.
- **Rendering of existing settings:** 30/60/90 s full-trip fit videos are unchanged
  (goldens byte-identical), except: D8's date ticker (an undated segment after a skipped
  dated activity shows that activity's date; same-date clip merging follows it), and
  "Day N" on trips without `trip_start`, which now counts from the app's day 1 (D7) — it
  shifts when a memory, journal entry, day note or skipped activity comes before the first
  drawn leg.
- **Map, day list and day share (D8):** an undated item after a dated segment is now on
  that segment's day everywhere — map highlight, day headers, segment date shown in the
  list, and the day-share image (it was on the previous activity's day); `dayForSelection`
  follows. Posters count day 1 with the same shared helper, so a poster's "Day N" on a trip
  without `trip_start` whose earliest date is a day note shifts too.
- **Poster summary period (review I1-2):** on a poster of a trip without `trip_end` (or
  `trip_start`), the summary card's period end (or start) now reaches the latest (or
  earliest) day note or encounter, the same span the app counts days over.
- **No deployment change, no Upgrade-Note.**

## Conventions

1. **30/60/90 fit full-trip output never changes:** `git diff --stat -- tests/golden` stays
   empty in every unit; no tolerance is loosened.
2. **One rule per concept:** the card sizes (D2), the day of an item (D8) and the
   real-time length (D6) each have one function, used by API, worker, bench and plan
   response. The client reads lengths from the plan response and never computes them.
3. **Release notes:** commits a user would notice carry a `Release-Note:` trailer in
   English (docs/RELEASING.md).

## Open decisions

None blocking. Checked by the owner's eyes at G1: the 1.0 s title card is readable at
10 s, and real-time without easing looks right (D5). If either looks wrong, it comes back
as a fix unit before wave 5.

## Execution units

### Wave 1 — pacing core (disjoint)

**U1 — Scaled cards and the 10 s length (D1, D2)**
- **Goal:** Any video length gets the D2 cards and clip budget, and 10 s gives 1.0 + 1.5 s of cards and 5 clips.
- **Scope:** `src/video/pacing.py`, `src/video/timeline.py`; `tests/test_video_timeline.py`.
- **Context:** `clip_budget_s`, `max_clips`, `FIXED_S` and every importer (`grep -rn "TITLE_S\|END_S\|FIXED_S\|clip_budget_s" src tests`); `Timeline.__init__` / `sample`; the existing `test_video_timeline.py` length tests are the example to follow.
- **Do:** 1. Add `card_times(budget_s) -> (title_s, end_s)` and `budget_for_length(total_s)` (the inverse, exact for every *L* ≥ 10). 2. `clip_budget_s(total)` returns `budget_for_length(total)`; `max_clips` uses it. 3. `Timeline` takes its title and end times from `card_times`, and `sample()` uses `self.title_s` (and `self.end_s`). 4. `build_timeline` refuses lengths under 10 s with `ValueError`. Keep `TITLE_S`/`END_S` as the 30 s+ values for callers that need them.
- **Acceptance:** in the Linux image (CI=1), `pytest tests/test_video_*.py` passes with goldens unchanged (Convention 1). New tests: `card_times`/`budget_for_length` give 10 → (1.0, 1.5, 7.5) and 30/60/90 → (2.5, 3.0, L − 5.5); `budget + title + end == L` for L in 10..180 step 0.5; `max_clips(10) == 5` and `[16, 36, 56]` still hold; a 10 s timeline samples `title` before 1.0 s, a clip at 1.0 s and `end` from 8.5 s.
- **Out of scope:** real-time pacing, API, overlay layout of the cards.
- **Latitude:** local design
- **Escalate if:** X3; any golden changes; the camera or overlay reads `TITLE_S` directly in a way that breaks at 10 s.
- **Depends on:** —

**U2 — Item days and the selection filter in `build_legs` (D7, D8)**
- **Goal:** The server knows each item's day by the map's rule and can build the legs of a set of days only.
- **Scope:** `src/video/legs.py`; `flutter_client/lib/src/projects/map_panel.dart` (`buildDayIndex`), `flutter_client/lib/src/projects/activity_panel.dart` (`_buildDisplayList`, `effectiveSegmentDate`), `flutter_client/lib/src/share/share_day_bounds.dart` (`dayRoutePoints`) — one line each: a dated segment sets the carried date (review R3-1); new framework-free `src/utils/trip_span.py` (`trip_span(project)`, `trip_day_one(project)`, and the pure `bounds`/`normalise` helpers moved from `src/billing/trip_days.py`, which re-imports them; review R3-3); `src/billing/trip_days.py`; `src/poster/poster_renderer.py` (calls `trip_span` instead of `_trip_span`); new `tests/test_video_legs_days.py`; a shared fixture `tests/fixtures/day_index_cases.json`; `flutter_client/test/day_index_cases_test.dart` (reads the same fixture through `buildDayIndex`, `effectiveSegmentDate` and `dayRoutePoints`); `flutter_client/test/activity_panel_effective_date_test.dart` and `flutter_client/test/share/share_day_bounds_test.dart` (updated to the new rule); the existing poster tests.
- **Context:** `buildDayIndex` in `flutter_client/lib/src/projects/map_panel.dart:209` (the rule to port, after its one-line change); `dayTripNumbering` (`project_notifier.dart:105`) and `_trip_span` (`src/poster/poster_renderer.py:351`) for day 1; `build_legs` and `_fill_dates`; `tests/test_video_legs.py` as the example.
- **Do:** 0. In `buildDayIndex`, `_buildDisplayList`, `effectiveSegmentDate` and `dayRoutePoints`: a dated segment sets the carried date (D8, review R3-1). 1. `item_days(project) -> Dict[(kind, ref), date]` porting the changed `buildDayIndex` exactly (over all items, skipped ones included; a dated item keeps its date; an undated item takes the last dated item's date, activity or segment; none before ⇒ no day). 1b. `trip_span(project)` in the new `src/utils/trip_span.py`, which imports no framework (no sqlmodel, no Pillow; review R3-3): `_trip_span`'s rule plus dated encounter items and the `day_meta` keys, as `dayTripNumbering` counts them (review R3-2); the poster calls it; `trip_day_one(project)` = its start (reviews R1-3, R2-3). 2. `build_legs(project, geometry, days: Optional[Set[date]] = None)`: with `days`, keep only items whose `item_days` day is in it. 3. Undated legs take their `item_days` day, else today's back-fill from the next dated leg (D8); remove `_fill_dates`' forward rule. 4. The fixture holds ≥ 7 cases (dated, undated-after-skipped-activity, **undated after a dated segment ⇒ the segment's date** (reviews R1-2, R2-1), leading undated, segment-only day, two items same day, empty) with the expected day per item; both test files assert against it.
- **Acceptance:** `pytest tests/test_video_legs_days.py tests/test_video_legs.py` and, in the Linux image, `tests/test_video_*.py` pass with goldens unchanged; `flutter test test/day_index_cases_test.dart` passes in the container. The fixture test is shown to fail if the Python port uses `_fill_dates`' old forward rule (which carries a skipped activity's date differently), and on the map's old rule (a dated segment not advancing). `trip_day_one` tests: a journal entry the day before the first ride ⇒ that ride is Day 2; so does an encounter (review R3-2); a day note earlier still moves day 1 to it; `trip_start` wins over all. `tests/test_video_camera.py::test_camera_imports_no_framework` stays green (review R3-3). The updated Dart tests assert the new rule and are shown to fail on the old one. The poster's existing day-number tests pass unchanged.
- **Out of scope:** pacing, API, client changes beyond `buildDayIndex`.
- **Latitude:** local design
- **Escalate if:** X3; `buildDayIndex`'s rule can't be matched from plaintext fields; a test other than the two named in Scope pins the old rule.
- **Depends on:** —

### Wave 2 — real-time timeline

**U3 — Per-day pacing and idle spans (D3, D4, D5, D6)**
- **Goal:** A timeline can be built for a day axis at *s* seconds per day, with rest days as idle spans and camera clips merged to at least `MIN_CLIP_S`.
- **Scope:** `src/video/pacing.py`, `src/video/timeline.py`; new `src/video/options.py`; new `tests/test_video_per_day.py`, `tests/test_video_options.py`.
- **Context:** U1's `card_times`/`budget_for_length`; U2's `build_legs(days=…)`; `build_timeline`, `TimedLeg`, `Timeline._time_subs`, `FrameState`, `ease_clock`; `SqrtBudgetPolicy` as the example of a policy object.
- **Do:**
  1. `options.py`: `VideoOptions(length_s, pacing, seconds_per_day, days)` with `from_request(dict)` (missing keys ⇒ fit, full trip), `to_request()`; `real_time_length(day_count, s)` (D3 + D6 minimum); `REAL_TIME_STEPS`, `MAX_LENGTH_S = 180`; `timeline_for_options(project, options, geometry, fps)` — the one builder the API and the renderer will call (D10). For fit it equals today's `timeline_for_project`.
  2. The day axis: full trip = first..last leg day inclusive; selection = sorted `days`; no dated leg ⇒ no axis (`NoDates`, D3). Day 1 for the ticker comes from `trip_day_one(project)` in every mode (review R1-3). In per-day mode legs are stably sorted by day (D3, review R1-4).
  3. Per-day timing (D4): each leg's time = `s × real_s / day_real_s`; idle spans for rest days; clips from `group_clips(legs, max_clips(L))`, each clip's duration = its legs plus its idle spans, then the `MIN_CLIP_S` merge (D5). Linear clock in per-day mode, `ease_clock` kept for fit.
  4. `FrameState` gains `idle: bool`; during an idle span the state holds the marker at the previous leg's end (or the first leg's start), `date`/`day` = the rest day, `speed_kmh = 0`.
  5. Below B = 7.5 s the days stretch evenly to fill 7.5 s.
- **Acceptance:** `pytest tests/test_video_per_day.py tests/test_video_options.py` and, in the Linux image, `tests/test_video_*.py` pass, goldens unchanged. New tests: a 30-day trip at 1 s/day has total `30 + cards(30)`; day *k* (0-based) starts at `title_s + k` within one frame; a rest day shows its own date, `idle`, a fixed marker and 0 km travelled during it; two legs of 1 h and 3 h on one day get 25%/75% of the day; a selection `{d1, d3}` skips d2 and keeps "Day 3" numbering; **on a trip with no `trip_start`, a selection of days 10–16 is numbered Day 10–16, including when a journal entry precedes the first ride** (reviews R1-3, R2-3); a trip whose items are out of date order plays its days in ascending order in per-day mode (review R1-4); a trip with no dated leg raises `NoDates` in per-day mode and builds as today in fit (review R1-6); no clip is shorter than `MIN_CLIP_S` unless there is one clip; at 0.5 s/day over 2 days the length is 10 s; `real_time_length` > 180 returns over the cap; fit timelines from `timeline_for_options` equal `timeline_for_project`'s sample for sample.
- **Out of scope:** camera and overlay changes (U4), API (U5).
- **Latitude:** local design (including how idle spans are represented inside a clip, listed in the report)
- **Escalate if:** X3; an idle representation would need camera or overlay changes in this unit to keep existing tests green.
- **Depends on:** U1, U2

### Wave 3 — camera and overlay

**U4 — Camera and overlay on idle spans and short videos**
- **Goal:** Every camera mode and the overlay behave on rest days, real-time clips and 10 s videos.
- **Scope:** `src/video/camera.py`, `src/video/overlay.py`, `src/video/basemap_bands.py`; `tests/test_video_camera.py`, `tests/test_video_overlay.py` (the `max_tiles_for` and band tests go in `tests/test_video_camera.py`, beside the existing `plan_bands` tests).
- **Context:** `_follow`, `_clip_aims`, `is_followed`, `_pan_speeds`, `fixed_zoom`; the overlay HUD speed badge and `_card_alpha`; the existing camera tests on the synthetic trip are the example.
- **Do:** 1. Idle spans: no movement in `_pan_speeds` / fixed modes, the follow camera holds, no cut inside an idle span. 2. Overlay hides the speed badge when `state.idle`. 3. Cards at 10 s: the 0.5 s fades fit the 1.0 s title (the title is fully opaque for at least 0.5 s). 4. D13: `max_tiles_for(length_s)` defined in `camera.py` beside `MAX_TILES` (the Pillow-free module; review R2-4); `basemap_bands.py` imports it from `camera`, as it does `TILE_SIZE`; `fixed_zoom` / `plan_bands` take the budget for the timeline's length. `test_camera_imports_no_framework` and the constant-equality test stay green.
- **Acceptance:** in the Linux image, `pytest tests/test_video_*.py` passes, goldens unchanged. New tests, for all four camera modes: a per-day timeline with two rest days yields a camera path whose centre doesn't move during them and respects the pan bound (1.5 frame widths/s, both axes) throughout; a 10 s video in each mode renders all frames; a rest-day frame has no speed badge and shows the rest day's date; `max_tiles_for` gives 3000 for 10–90 s and 6000 for 180 s, and a 180 s fixed-zoom path picks the same zoom as the same trip at 90 s when the tile count allows it.
- **Out of scope:** pacing, API.
- **Latitude:** local design
- **Escalate if:** X3; the pan bound can't hold on 0.5 s days without changing D5.
- **Depends on:** U3

### Wave 4 — API and renderer

**U5 — API, renderer, bench and docs**
- **Goal:** Plan, create and preview accept the new options, store them, and the worker renders exactly what the API planned.
- **Scope:** `api/video.py`; `src/video/renderer.py`; `src/video/bench.py`; `src/video/__main__.py`; `docs/VIDEO.md` (a "Lengths, pacing and selection" section); `tests/test_video_api.py`, `tests/test_video_preview_api.py`, `tests/test_video_renderer.py`, `tests/test_video_bench.py`.
- **Context:** the existing create/preview/plan handlers and their order (503 → 402 → quota → consent → timeline → lock → insert); `_consent`; `render_video`/`render_preview`; U3's `VideoOptions` and `timeline_for_options`.
- **Do:** 1. Models: `VideoLength` adds 10; `pacing`, `seconds_per_day` (one of `REAL_TIME_STEPS`, required with `per_day`, refused with fit), `days` (≤ 1000 ISO dates). 2. Every handler builds a `VideoOptions` and calls `timeline_for_options`. **Create and preview only:** real-time over 180 s ⇒ 422 `video_too_long`, no dated leg ⇒ 422 `no_dates`, both before any row is written; the plan handler answers 200 with `null` lengths / `days: 0` (review R1-5, R1-6). 3. `_consent` lists only encrypted activities among the scope's items, and create/preview drop geometry keys outside the scope before writing `geometry.json` (D9, review R1-1). 3b. `render_preview` stops at 90 s of video time (D11); both renderers pass `max_tiles_for(length_s)` from `src.video.camera` (D13). 4. Plan response: `clip_counts` for 10/30/60/90 in the request's scope, `days`, `real_time_lengths`. 5. `request_json` = `VideoOptions.to_request()` plus size and camera; renderers read it through `VideoOptions.from_request`. 6. Bench and CLI: `--length 10`, `--seconds-per-day`, `--days`. 7. docs/VIDEO.md section.
- **Acceptance:** `pytest tests/test_video_api.py tests/test_video_preview_api.py` and, in the Linux image, `tests/test_video_*.py` pass. New tests: 10 s create and preview; per-day create stores the computed length and options, and the renderer's timeline equals the API's; 181 s ⇒ 422 with nothing written and no quota used; `seconds_per_day` off-step, missing with `per_day`, or present with fit ⇒ 422; `days` over 1000 or malformed ⇒ 422; a selection on an encrypted trip asks consent only for the selected days' encrypted activities, and geometry sent for others is validated, not drawn, and **absent from the job's `geometry.json`** (review R1-1); a plan request over the cap or on an undated trip answers 200 with `null` lengths (review R1-5, R1-6); a preview of a 180 s video has 720 frames; selection with no leg ⇒ 422 nothing to animate; a stored row without `pacing` renders as today; old-shape requests produce the same `request_json` keys as before plus defaults.
- **Out of scope:** client.
- **Latitude:** local design
- **Escalate if:** X3; the consent change would let a request draw an encrypted activity without its geometry.
- **Depends on:** U3, U4 (review R2-5)

**Gate G1 (owner, after wave 4):** push to `validation`, then on val run the bench for a
180 s real-time video at 1080p (variable and fixed) and paste the summary lines: the
render must finish well under 1800 s, and the tile count must stay within
`max_tiles_for(180)` without lowering a band. Look at a 10 s video and a real-time video with rest days (title card
readable, day rhythm right). Failures come back as fix units before wave 5.

### Wave 5 — client

**U6 — Dialog: 10 s, Real-time, Full trip / Selection only**
- **Goal:** The video dialog offers the new options, shows the resulting length, and sends them with plan, create and preview.
- **Scope:** `flutter_client/lib/src/api/video_api.dart`, `flutter_client/lib/src/projects/video_job_notifier.dart`, `flutter_client/lib/src/projects/video_config_dialog.dart`, `flutter_client/lib/src/projects/app_screen.dart` (`_showVideoDialog` passes the selection days); new `flutter_client/lib/src/projects/video_selection.dart` (the D7 day set from the selection facet, through `buildDayIndex`/`dayForSelection`); `flutter_client/test/video_job_notifier_test.dart`, `flutter_client/test/video_config_dialog_test.dart`, new `flutter_client/test/video_selection_test.dart`.
- **Context:** the existing length segments, camera radio list and preview settings record (`VideoPreviewSettings`) as the example; `SelectionFacet`; the widget-test traps (pump fixed frames while a spinner shows, swap the global `api`, a 360 dp phone test).
- **Do:** 1. `kVideoLengths = [10, 30, 60, 90]`. 2. Notifier state: `realTime`, `secondsPerDay` (default 1.0), `selectionOnly`, `selectionDays` (given by the caller); all go into plan, create and preview bodies, and into `VideoPreviewSettings`. 3. Scope or real-time change re-runs the plan; consent merges new ids with the geometry already held, and requests carry geometry **only for the scope's activity ids** (D9, review R1-1). 3b. Real-time is disabled when the plan says `days: 0`; the preview caption reads "Preview shows the first 90 s" when the length is over 90 s (D11). 4. Dialog per D12: scope choice with day count (disabled with no selection), real-time checkbox + stepper field + length line from `plan.realTimeLengths`, Create and Preview disabled when the length is null (too long).
- **Acceptance:** `flutter analyze` clean; in the container the video tests and then the full suite pass. New tests: request bodies carry `pacing`/`seconds_per_day`/`days` only when chosen; the selection day set for a multi-day selection, a single day, a selected activity, a filter, and nothing selected (option disabled); the length line for a normal, minimum and too-long value; switching scope after consent asks only for the new ids; a selection request carries no geometry for activities outside the selected days (review R1-1); real-time disabled on an undated trip; the 90 s preview caption; the preview goes out of date on each new setting; the dialog fits at 360 dp.
- **Out of scope:** server; the map's selection behaviour.
- **Latitude:** local design
- **Escalate if:** X3; the selection facet can't give the day set without changing map code.
- **Depends on:** U5

**Gate G2 (owner, after wave 5):** on val, make a selection-only real-time preview and
video of a few non-consecutive days, and a 10 s video, on the web and on Android.

## Definition of done

- The dialog offers 10/30/60/90 s; 10 s videos have 1.0 s + 1.5 s cards and up to 5 clips;
  30/60/90 s full-trip videos are unchanged (goldens).
- "Real-time" gives every day on the axis exactly *s* seconds (0.5–10, step 0.5), rest days
  included with the marker still and the date ticking; the dialog shows the length, the
  10 s minimum, and refuses over 180 s; the server refuses it too (422). One video of quota.
- "Selection only" animates exactly the days the map highlights, gaps jumped, trip day
  numbers kept; disabled with no selection; consent asked only for what is drawn.
- Preview reflects all three options and shows at most the first 90 s.
- A 180 s 1080p video fits its timeout on the VPS with the scaled tile budget (G1).
- Real-time works on reordered trips (days ascend) and is unavailable on trips without dates.
- docs/VIDEO.md describes lengths, pacing and selection.
