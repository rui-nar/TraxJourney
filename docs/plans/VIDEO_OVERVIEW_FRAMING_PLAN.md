# Overview framing and faded trip for selection videos

## Problem

A trip video with the **Overview** camera and **Selection only** frames the selected days
alone: the camera fits their route, and nothing else of the trip is drawn. The owner wants
the selection to be able to play in the context of the whole journey (2026-12-04). For
example, a week in Lisbon shown on the map of the whole Iberia trip. They asked for two
options, both for Overview with Selection only:

1. **Framing:** fit the camera to the selection (today) or to the whole trip.
2. **Rest of the trip:** draw nothing outside the selection (today), or draw the rest of
   the trip faded. This works with both framings.

## Current state

- **Overview camera** (`src/video/camera.py:384`): `overview(timeline, size)` fits the
  world-unit bbox of `timeline.legs` into `OVERVIEW_FILL` (0.85) of the frame. In
  `"overview"` mode `_path` (lru-cached per timeline, fps, size, mode) returns that one shot
  for every frame, the cards included. The other modes also use `overview()` for their
  title and end cards.
- **Selection** (VIDEO_LENGTH_OPTIONS_PLAN D7): `days` in the request; `build_legs(project,
  geometry, days)` keeps only the items on those days (`src/video/legs.py:320`), and their
  longitudes are unwrapped from the selection's own first leg (`unwrap_lons`). A full-trip
  `build_legs` unwraps from the trip's first leg, so the same leg can differ by 360° between
  the two (only on a trip that crosses ±180°).
- **One builder** (D10): `timeline_for_options(project, options, geometry, fps)` in
  `src/video/options.py`, called by the API (`api/video.py:_timeline`), `render_video`,
  `render_preview`, the bench and the CLI. `VideoOptions` holds length, pacing,
  seconds per day and days; `to_request()` is what `request_json` stores.
  `Timeline` (`src/video/timeline.py:175`) is a plain class hashed by identity.
- **Overlay** (`src/video/overlay.py`): `_Route(timeline)` holds the legs in world units,
  decimated per zoom level; `_draw_route` draws the faint white line of every leg
  (`_FAINT_ALPHA = 96`) and the travelled part in mode colours, clipped to the frame
  (#523). In overview mode `_overview_hud` places the three HUD panels once, in the corners
  covering least of the route and marker at the overview shot.
- **Consent** (`api/video.py:_consent`): the 409 `consent_required` lists the encrypted
  activities without geometry, in scope only for a selection; geometry for anything outside
  the scope is validated, then dropped (D9). Geometry goes only to the job's
  `geometry.json` (`src/video/paths.py`), mode 0600, deleted on every terminal path and by
  the sweep (`stray_geometry_files`).
- **Client**: `VideoRequestNotifier` (`flutter_client/lib/src/projects/video_job_notifier.dart`)
  sends `days` and geometry restricted to `selection.activityIds` (`_scopedGeometry`); a scope
  switch re-plans, and declining its consent reverts it (`_beforeScopeSwitch`). The dialog
  (`video_config_dialog.dart`) shows the camera radio list (`_cameras`) and the scope.
  `VideoPlan.lengthOptions` detects an older server by missing response keys.

## Decisions

| # | Decision | Reason | Rules out |
|---|---|---|---|
| D1 | **Two request fields**, `overview_framing` (`"selection"` default \| `"trip"`) and `overview_context` (`"none"` default \| `"faded"`). Both are accepted only with `camera = "overview"` and `days`; a non-default value otherwise is a 422. Each is stored in `request_json` only when not the default. | Owner: only Overview gets them; with the full trip they mean nothing. A refusal stops a client from sending options the server would silently ignore. | Applying them to Follow/Fixed; ignoring them silently. |
| D2 | **"The whole trip" means what a full-trip video would draw**: the legs of `build_legs(project, geometry)` with no `days`, plus, on an encrypted trip without that geometry, the client's `trip_bounds` (D5). | One definition, the one users see when they render the full trip. | A trip_start/trip_end date span; memories or photos in the bbox. |
| D3 | **The timeline carries both new options**, so no render call site changes: `timeline_for_options` sets `Timeline.frame_box` (a world-unit bbox, or None) and `Timeline.context` (a tuple of legs, empty by default). `camera.overview()` fits `frame_box` when set, else the legs as today. **One unwrapping for everything (review R1-2):** with either new option, the full-trip legset is built once, and every selection leg takes the coordinates of its full-trip copy (found by kind and ref): the same points, unwrapped along the whole trip rather than from the previous *selected* leg. Then the selection, the context and the box agree even when the selected days are far apart on a trip that goes round the world, where no single offset could align them. The context legs are the full trip's legs whose item is not in the selection, as they come. `frame_box` is the union of the selection legs, the context legs and the shifted `trip_bounds`. With framing `"selection"` it stays None; with context `"none"` `context` stays empty, and the full-trip legs are dropped once the box is computed. | The API, worker, preview, bench and CLI already share one builder (D10 of the length plan). Putting the result on the timeline keeps the camera's lru cache key and every renderer signature as they are. | New parameters threaded through `camera_path`, `FrameRenderer`, `Overlay` and the preview path. |
| D4 | **The faded trip is a static layer, drawn under the route.** In overview mode the shot never changes during a video (a preview's shot is different but also fixed), so the overlay draws `timeline.context` once per distinct shot into an RGBA layer and pastes it before the selection's route on every frame, the cards included. Style: the faint route's white, at `faint_w`, alpha `_CONTEXT_ALPHA = 64` (raised from 48 at gate G1), so the selection's untravelled line (96) stays distinguishable. The look is checked at gate G1. The context reuses `_Route`'s per-level decimation (`_Route` takes legs instead of a timeline). The overview HUD layout ranks layouts by (selection route + marker coverage, then context coverage, then panels moved): the selection is never covered to spare the faded trip. | The rest of the trip doesn't animate, so drawing it once costs one paste per frame. `_draw_route`'s clipping and pixel-exact rules (#523, VIDEO_ROUTE_DRAWING_PLAN) stay untouched. | Adding context legs to `_draw_route`; mode colours for the faded trip (they would read as travelled). |
| D5 | **Encrypted trips, framing only** (owner: bounding box): with `overview_framing = "trip"` and context `"none"`, the encrypted activities outside the selection are not sent as tracks. The 409 `consent_required` lists, besides `consent_required` (selection activities, as today), `bounds_required`: the encrypted activities outside the selection. The client decrypts them on the device, computes one box over all their points, and sends `trip_bounds: {west, south, east, north}` (degrees). Longitudes are unwrapped along the points in item order with `unwrap_lons`' rule, so `west ≤ east`. A box wider than one world (a round-the-world trip) is clamped by the client to `east = west + 360` before sending (owner, round 1 envelope question), so `east − west ≤ 360` always holds. The server needs `trip_bounds` while any `bounds_required` activity has no geometry, and ignores it otherwise. It is validated (finite, latitudes within ±90, south ≤ north, west ≤ east, span ≤ 360°, longitudes within ±540), then shifted by the multiple of 360° nearest the selection box's centre. | Four numbers reveal much less than the tracks, and the owner chose that. The server can't check that the box is right (E6), but it only frames the requester's own video. | Per-activity boxes (they reveal more); asking consent for whole tracks to frame. |
| D6 | **Encrypted trips, faded trip** (owner: full-trip consent): with `overview_context = "faded"`, every encrypted activity of the trip needs geometry. `consent_required` lists the missing ones across the whole trip, and the D9 drop keeps geometry for the whole trip (not only the selection) in `geometry.json`. `trip_bounds` is not needed then. | Drawing the faded route needs the lines. | Faded only for plaintext activities. |
| D7 | **`trip_bounds` never reaches the database or the logs.** Like consent geometry it goes to a job file, `bounds.json` beside `geometry.json` (mode 0600, written only when used). `delete_job_geometry` and the sweep cover both files. The worker reads it and passes it to `timeline_for_options(…, trip_bounds=…)`. It is never in `request_json`, an error detail or a log line. | It is derived from encrypted data: the same E6 exception as consent geometry, with the same lifetime. A separate file leaves `geometry.json`'s format alone, so an old worker during a deploy reads the geometry it knows. | Storing it in `request_json` (the row outlives the render); a new shape for `geometry.json`. |
| D8 | **Capability signal**: the plan response gains `overview_options: true`. A client that doesn't see it (older server) hides both options, as it hides Selection only today. | Same pattern as `lengthOptions`; an older server would drop the fields and render the selection framing without saying so. | Version negotiation. |
| D9 | **Dialog**: when the camera is Overview and the scope is Selection only (and the server says D8), two controls appear under the camera list: "Frame" with a segmented choice "Selection" / "Whole trip", and a switch "Show the rest of the trip, faded". Defaults: Selection, off. A change that widens consent re-plans, and declining that consent reverts the change, as the scope switch does. *(Superseded by VIDEO_PLAN_ONCE_PLAN D3: nothing re-plans; consent is asked at Preview and Create.)* Any change to the camera, scope, framing or faded switch that changes what is *sent* marks the preview out of date. Values are kept while the controls are hidden, and not sent then. | Owner. The re-plan finds the consent the new options need before the user presses Create. | Showing them disabled for other cameras; auto-preview. |
| D10 | **Consent dialog wording** gains the bounds case. Tracks only: today's text. Bounds only: title "Send your trip's extent?", body saying the device decrypts the activities outside the selection and sends only the rectangle that contains them, never the tracks, deleted after the render. Both: the two sentences together. The client builds the box with the same decryption as consent geometry (`buildConsentGeometry`) and sends only the box. **Lines decrypted for a box are never added to the consented geometry (review R1-1):** the box is computed and the lines dropped at once; only the box is kept for the dialog session. Turning on the faded trip or switching to Full trip afterwards therefore still meets a 409 and asks consent for the tracks. If the client already holds *consented tracks* for every `bounds_required` id (for example after the faded switch was on), it computes the box from them without asking again: the user already agreed to send more than that. | Say exactly what leaves the device. | One generic wording for both. |

## Review envelope

REVIEW.md defaults and the trip-video envelopes (TRIP_VIDEO_PLAN, VIDEO_CAMERA_QUALITY_PLAN,
VIDEO_PREVIEW_PLAN, VIDEO_LENGTH_OPTIONS_PLAN, including E6's consented-geometry exception)
apply. New points:

- **`trip_bounds` is untrusted input** (E2) that only changes the framing of the requester's
  own video. A wrong but valid box gives a badly framed video and is not a defect. A box
  that would break the camera (NaN, inverted, wider than the world) is.
- **E6 exception widened, with consent**: a bounding box of encrypted activities may reach
  the server, under the same rules as consent geometry (D7).
- **Memory:** a faded or whole-trip framing on a selection builds the full trip's legs, so
  it costs what a full-trip video of the same trip costs. The context layer adds one
  frame-size RGBA image. No new bound.
- **Antimeridian:** trips whose own extent spans more than 180° of longitude are outside
  the envelope for `trip_bounds` alignment (D5): the box is shifted to the nearest copy and
  clamped to one world width, which may frame such a trip imperfectly. Plaintext selection
  and context legs share one unwrapping and are aligned exactly (D3).
- **Deploy-order window (accepted, as before):** an old worker may take a new job. It
  ignores `overview_framing`/`overview_context`, renders today's selection framing, and
  leaves `bounds.json` for the job directory's expiry cleanup instead of deleting it at the
  end. The user can make the video again.

## Boundaries crossed

- **API (additive):** `VideoPlanRequest` and `VideoRequest` gain optional `overview_framing`,
  `overview_context` and `trip_bounds`. New 422s for the D1 combinations and for an invalid
  `trip_bounds`. The 409 `consent_required` body gains `bounds_required` (a list, empty when
  nothing is needed); older clients never trigger it because they never send the new fields.
  The plan response gains `overview_options: true`. Old clients send none of the new fields
  and get today's behaviour.
- **Stored data:** `request_json` gains two optional keys; existing rows without them read as
  the defaults. No schema change, no migration.
- **Job files:** a new transient `bounds.json` beside `geometry.json` (D7).
- **Rendering of existing settings:** unchanged. Every video without the new fields renders
  byte-identically (goldens).
- **No deployment change, no Upgrade-Note.**

## Conventions

1. **Existing output never changes:** `git diff --stat -- tests/golden` stays empty in every
   unit; no tolerance is loosened. Without the new fields, `timeline_for_options` returns a
   timeline with `frame_box is None` and `context == ()`.
2. **Consent data rules (E6):** neither `trip_bounds` nor any coordinate derived from encrypted
   data is ever logged, stored in a row, or echoed in an error detail.
3. **Release notes:** commits a user would notice carry a `Release-Note:` trailer in English
   (docs/RELEASING.md).

## Open decisions

None blocking. Checked by the owner at G1: the faded trip's alpha (D4, `_CONTEXT_ALPHA`) and
the whole-trip framing look right; a wrong look is a constant change in a fix unit before
wave 3.

## Execution units

### Wave 1 — core (U1, then U2)

**U1 — Options, frame box and context legs (D1–D3, D5's box handling)**
- **Goal:** `timeline_for_options` builds the whole-trip frame box and the aligned context legs for the new options, and `overview()` fits that box.
- **Scope:** `src/video/options.py`, `src/video/timeline.py` (two attributes on `Timeline`), `src/video/camera.py` (`overview` only); new `tests/test_video_overview_framing.py`; `tests/test_video_options.py`.
- **Context:** `timeline_for_options` and `VideoOptions` (`options.py`); `build_legs` and `unwrap_lons` (`legs.py`); `overview`, `_fit`, `_fit_box`, `_bbox`, `_world_points` (`camera.py`). Follow the shape of `days` in `VideoOptions` (`__post_init__` validation, `from_request`/`to_request`) and `tests/test_video_options.py` as the test example.
- **Do:**
  1. `VideoOptions` gains `framing: str = "selection"` and `context: str = "none"`. Validation: each in its allowed values; a non-default value without `days` is a `ValueError`. `to_request()` writes `overview_framing`/`overview_context` only when not the default; `from_request` reads them, missing = default.
  2. `TripBounds` (frozen dataclass west/south/east/north) with `TripBounds.parse(mapping)` doing D5's validation (`ValueError` with a message that names the field only, never a value).
  3. `Timeline` gets `frame_box: Optional[Tuple[float, float, float, float]] = None` and `context: Tuple[Leg, ...] = ()` (set after construction by the builder; class defaults).
  4. `timeline_for_options(project, options, geometry=None, fps=…, trip_bounds=None)`: when framing is `"trip"` or context is `"faded"`, build the full-trip legset once; replace each selection leg's coordinates with its full-trip copy's, found by (kind, ref) (D3, review R1-2), before the timeline is built. Context = the full-trip legs not in the selection when `"faded"`. Frame box when `"trip"` = the world-unit bbox of the selection legs, the shifted legs and `trip_bounds` shifted by 360° k to the nearest of the selection box's centre. Without the new options, the code path is unchanged (Convention 1).
  5. `camera.overview(timeline, size)` fits `timeline.frame_box` when set (`_fit_box(box, size, OVERVIEW_FILL)`).
- **Acceptance:** `pytest tests/test_video_overview_framing.py tests/test_video_options.py` and, in the Linux image (CI=1), `pytest tests/test_video_*.py` pass with goldens unchanged. New tests: options round-trip with and without the new keys; a non-default framing/context without days is refused; `TripBounds.parse` refuses NaN, south > north, west > east, span > 360, latitude out of range; with framing `"trip"` on a two-cluster synthetic trip the overview zoom is lower than with `"selection"` and the box contains every full-trip point; `"faded"` gives context = exactly the legs not on the selected days; on a trip crossing ±180° with a selection that starts after the crossing, the context legs lie within 180° of the selection's longitudes; on a round-the-world trip (Sydney → Singapore → London → New York) with the Sydney and New York days selected, every selection leg's coordinates equal its full-trip copy's, the faded route meets the New York legs, and the box is narrower than one world (review R1-2); `trip_bounds` widens the box only when given, and a box given 360° off is shifted back; without new options the timeline equals today's sample for sample and `frame_box is None`, `context == ()`; the `"overview"` camera path for a framing `"trip"` timeline is one shot containing the whole trip.
- **Out of scope:** drawing the context (U2), API and consent (U3), client.
- **Latitude:** local design
- **Escalate if:** X3; aligning the context needs changes in `legs.py`; any golden changes.
- **Depends on:** —

**U2 — Faded trip layer and HUD ranking (D4)**
- **Goal:** In overview mode the overlay draws `timeline.context` as a static faded layer under the route, and the HUD layout never covers the selection to spare the context.
- **Scope:** `src/video/overlay.py`; `tests/test_video_overlay.py`.
- **Context:** `_Route`, `_draw_route`, `draw`, `_overview_hud`, `overview_shot`; the existing overview HUD tests in `tests/test_video_overlay.py` are the example. VIDEO_ROUTE_DRAWING_PLAN for why `_draw_route` must stay pixel-identical. A test can build a `Timeline` and set `context` by hand.
- **Do:**
  1. `_Route.__init__` takes legs (`_Route(timeline.legs)`); every caller updated.
  2. With `timeline.context` not empty: a `_Route` for the context, and a cached RGBA layer for the last shot drawn. It is built at that shot's zoom level, decimated as the route is, white at `faint_w` and `_CONTEXT_ALPHA = 64`, supersampled `ROUTE_SS` like the route, so its edges match. It is pasted first in `draw()` on every frame kind.
  3. `_overview_hud` ranks by (selection coverage, context coverage, panels moved).
- **Acceptance:** in the Linux image, `pytest tests/test_video_*.py` passes, goldens unchanged. New tests: with an empty context, frames are byte-identical to today's (draw a frame with and without the code path); with a context, a pixel on a context leg away from the selection is lighter than the basemap and less opaque than the faint route; the layer is built once over a video's frames (count builds); the HUD picks the corner free of the selection even when it holds context, and avoids context when a corner is free of both.
- **Out of scope:** the camera, options, API.
- **Latitude:** local design
- **Escalate if:** X3; `_draw_route` would need to change to keep the layer under the route.
- **Depends on:** U1 (its `Timeline` attributes)

### Wave 2 — API, worker, consent

**U3 — Request fields, consent, bounds file, renderer, bench and docs (D1, D5–D8)**
- **Goal:** Plan, create and preview accept the new options, ask for exactly the consent they need, keep `trip_bounds` out of the row, and the worker renders what the API built.
- **Scope:** `api/video.py`; `src/video/paths.py`; `src/video/job_runner.py`; `src/video/renderer.py`; `src/video/__main__.py` and `src/video/bench.py` (flags `--framing`, `--context`); `docs/VIDEO.md` (a short "Overview framing and the rest of the trip" section); `tests/test_video_api.py`, `tests/test_video_preview_api.py`, `tests/test_video_runner.py`, `tests/test_video_renderer.py`, `tests/test_video_bench.py`.
- **Context:** the handlers' order (503 → 402 → quota → consent → timeline → lock → insert); `_options`, `_consent`, `_encrypted_activities`; `paths.write_job_geometry`/`read_job_geometry`/`delete_job_geometry`/`stray_geometry_files` and the runner's terminal paths; the `days` handling added by VIDEO_LENGTH_OPTIONS_PLAN U5 is the example to follow throughout.
- **Do:**
  1. Models: `overview_framing: Literal["selection","trip"] = "selection"`, `overview_context: Literal["none","faded"] = "none"`, `trip_bounds: Optional[TripBoundsBody]` on `_OptionsBody`; `_options` refuses a non-default value with `camera != "overview"` (422, D1) and builds the `VideoOptions`; `trip_bounds` goes through `TripBounds.parse` (422 on error, detail without values).
  2. `_consent`: the geometry scope is the whole trip when context is `"faded"`, else the selection (D6). With framing `"trip"` and context `"none"`, `bounds_required` = encrypted activities outside the selection without geometry. A 409 when any are needed and `trip_bounds` is absent; the 409 body always carries `bounds_required` (possibly empty). `trip_bounds` is passed on only when needed (D5).
  3. `_timeline` passes `trip_bounds`. Create and preview write `bounds.json` (new `paths.write_job_bounds`/`read_job_bounds`, mode 0600) only when used; `delete_job_geometry` deletes both files; `stray_geometry_files` yields both; the runner passes the bounds to `render_video`/`render_preview`, which pass them to `timeline_for_options`.
  4. Plan response: `overview_options: true`.
  5. CLI and bench: `--framing`, `--context` (and `--trip-bounds W,S,E,N` for the CLI only, for testing).
  6. docs/VIDEO.md section.
- **Acceptance:** `pytest tests/test_video_api.py tests/test_video_preview_api.py tests/test_video_runner.py` and, in the Linux image, `tests/test_video_*.py` pass. New tests: the new fields with camera `variable` or without days ⇒ 422; a stored request carries `overview_framing`/`overview_context` and never `trip_bounds`; on an encrypted trip, framing `"trip"` without bounds ⇒ 409 with `bounds_required` = the out-of-selection encrypted ids and `consent_required` = the selection's; with `trip_bounds` ⇒ 201 and `bounds.json` exists, mode 0600, and neither the row nor any log record (caplog) contains the numbers; faded ⇒ 409 lists the whole trip's encrypted activities, and with them `geometry.json` holds every one; invalid `trip_bounds` ⇒ 422 whose detail holds no coordinate; the job's terminal paths and the sweep delete `bounds.json`; the worker's timeline equals the API's (same `frame_box` and context length); the plan response has `overview_options`; an old-shape request gives today's `request_json` exactly.
- **Out of scope:** client.
- **Latitude:** local design
- **Escalate if:** X3; the consent change could let a request draw an encrypted activity without its geometry; `bounds.json` can't be covered by every path that deletes `geometry.json`.
- **Depends on:** U1, U2

**Gate G1 (owner, after wave 2):** push to `validation`, then on val render with the bench
(or the CLI) a selection of a few days of a long trip in overview at 1080p, in the four
combinations. Look at the faded trip's alpha and the whole-trip framing. Paste the summary
lines: setup and per-frame time stay in line with a full-trip overview render of the same trip.

### Wave 3 — client

**U4 — Dialog, notifier, consent for bounds (D8–D10)**
- **Goal:** The dialog offers the framing and faded options for Overview + Selection only, sends them, and handles the bounds consent.
- **Scope:** `flutter_client/lib/src/api/video_api.dart`, `flutter_client/lib/src/projects/video_job_notifier.dart`, `flutter_client/lib/src/projects/video_config_dialog.dart`, `flutter_client/lib/src/projects/video_consent_dialog.dart`; `flutter_client/test/video_job_notifier_test.dart`, `flutter_client/test/video_config_dialog_test.dart`; new `flutter_client/test/video_trip_bounds_test.dart`.
- **Context:** the scope switch in the notifier (`setSelectionOnly`, `_beforeScopeSwitch`, `declineConsent`), `_scopedGeometry`, `VideoPreviewSettings`, `VideoConsentRequired.fromApiException`, `VideoPlan.lengthOptions`; the dialog's `_scope` and `fixedZoomOut` switch as the widget examples; the widget-test traps (pump fixed frames while a spinner shows, swap the global `api`, a 360 dp phone test).
- **Do:**
  1. `video_api.dart`: request fields `overview_framing`, `overview_context`, `trip_bounds`, sent only when not the default; `VideoPlan.overviewOptions` from the response key; `VideoConsentRequired.boundsIds` from `bounds_required` (empty when absent); a pure `tripBoundsOf(List<String> polylines)` doing D5's unwrapped box.
  2. Notifier: `overviewFramingTrip`, `overviewFaded` state. The fields are sent only when `camera == 'overview'`, Selection only is on and `plan.overviewOptions` is true. Geometry sent = whole trip's decrypted lines when faded is sent, else the selection's (`_scopedGeometry`). `trip_bounds` is computed for the 409's `boundsIds` from consented tracks when all are held, else from lines decrypted for the box alone, which are dropped as soon as the box is computed and never enter `_geometry` (D10, review R1-1). A change in what is sent that widens consent re-plans, and declining reverts it (as `_beforeScopeSwitch`). Consent flow: `consentIds` are decrypted into `_geometry` as today, and `boundsIds` only into the box. The bounds consent is not asked when consented tracks already cover those ids (D10). The preview settings include the two sent values.
  3. Dialog: D9 controls under the camera list.
  4. Consent dialog: `boundsCount` parameter and the D10 wordings.
- **Acceptance:** `flutter analyze` clean; in the container the video tests and then the full suite pass. New tests: the fields are absent unless camera is overview, Selection only is on and the server says `overview_options`; an older server's plan hides the controls; faded sends the whole trip's geometry, otherwise only the selection's; a 409 with `bounds_required` leads to one consent, then a request with `trip_bounds` and no geometry for those ids; with consented tracks already held, no second consent; **after a bounds-only consent, turning on faded or switching to Full trip sends no track for the bounds ids and meets a 409 that asks consent for the tracks** (review R1-1); `tripBoundsOf` clamps a box wider than 360° to one world; declining a widening change reverts it; `tripBoundsOf` over a line crossing ±180° gives `east − west < 180`; the preview goes out of date on each option; the three consent wordings; the dialog fits at 360 dp with both controls shown.
- **Out of scope:** server; the map's selection.
- **Latitude:** local design
- **Escalate if:** X3; the consent flow needs a new `VideoRequestPhase`.
- **Depends on:** U3

**Gate G2 (owner, after wave 3):** on val, on the web and on Android: a selection preview and
video in the four combinations on a plaintext trip, and framing "Whole trip" and faded on
an encrypted trip (check the consent wordings).

## Definition of done

- With Overview + Selection only, the dialog offers "Frame: Selection / Whole trip" and
  "Show the rest of the trip, faded"; defaults reproduce today's video byte for byte.
- "Whole trip" frames everything a full-trip video would draw while only the selected days
  animate; on encrypted trips it needs only a consented bounding box, never stored in the
  database or logs and deleted with the job's consent files.
- "Faded" draws the rest of the trip under the selection, in both framings; on encrypted
  trips it asks consent for the whole trip's tracks.
- The options are hidden for other cameras, the full trip, and older servers; the server
  refuses them in those cases.
- docs/VIDEO.md describes both options.
