# Poster across the 180th meridian — Plan for #749

## Problem

A trip whose route crosses the 180th meridian (Fiji → Samoa, a Pacific crossing, Alaska's Aleutians) cannot be made into a poster that shows the crossing.

- **The app cannot frame it.** The frame picker sends the map's `camera.visibleBounds`. flutter_map builds those with `LatLngBounds.worldSafe`, which clips the box at ±180°. A viewport centred on the date line is sent as one side only (e.g. 170..180), and the other side is cut off the poster.
- **The server cannot draw it.** The tile math in `src/poster/tile_stitcher.py` assumes `west < east` inside ±180°. It clamps tile x indices to the world instead of wrapping them. A box past ±180° gets the wrong tiles, and one with `west > east` raises "empty tile range": the full render fails, and the preview falls back to a flat colour.
- **The route and pins are projected raw.** `_Projector.project` and `_project_route` in `src/poster/poster_renderer.py` take each longitude as is. A leg from 178° to −172° is drawn the long way, as a streak across the whole poster. A pin at −172° on a frame centred on 180° lands off the canvas.

Issue #749 found this while fixing the share preview card (#737). Its other half, the share tiles, went away with #768.

## Current state

- **Client:**
  - `flutter_client/lib/src/projects/map_panel.dart`: `FramePickerOverlay._confirm` (around line 3060) reads `camera.visibleBounds`.
  - `posterBoundsFromLatLngBounds` (around line 2988) copies north, south, east and west unchanged.
  - `app_screen.dart` passes those bounds to the preview widget and to the job submission (`poster_job_notifier.dart`, `'bounds': bounds`).
- **API:** `api/poster.py` `BoundsIn` is four bare floats, with no validation.
- **Tile math:** `src/poster/tile_stitcher.py`:
  - `lonlat_to_pixel` gives `x = (lon + 180) / 360 * world_px`, with no wrapping.
  - `zoom_for_target_size`, `tile_range_for_bounds` (which clamps x to `[0, n-1]`), `crop_rect_for_bounds` and `render_basemap` (`for tx in range(x_min, x_max + 1)`, `fetcher(zoom, tx, ty)`).
- **Projection:** `src/poster/poster_renderer.py`:
  - `_Projector` mirrors that tile math.
  - `_project_route` projects every coordinate of `api.geo._build_full_geo_features(project, encoded=False)`.
  - Memory pins are projected at around line 1002.
  - `card_placement.py`, `perimeter_placement.py` and `route_index.py` see only pixels.
- **Examples elsewhere:**
  - The trip video unwraps longitudes with `src/video/legs.py` `unwrap_lons` (shift each longitude by whole turns to lie within 180° of the previous one).
  - It stitches a basemap past ±180° in `src/video/basemap_bands.py` (`Sheet.pieces`, one box per world copy, each shifted back into the world).
  - The share preview card (#737) unwraps each line and shifts it by whole turns: `src/share_preview.py` `_projected`.
- **Tests:**
  - `tests/test_tile_stitcher.py` has fake fetchers: `_solid_png`, and `_ramp_fetcher`, which encodes the tile id as a colour.
  - `tests/test_poster_renderer.py` has `_fake_tile_fetcher` and the `project_id` fixture.
  - `tests/test_poster_api.py` stubs `render_basemap`.
  - No test goes near ±180°.

## Decisions

1. **One bounds representation: continuous longitudes, `west < east`, `east − west ≤ 360`.** Either edge may lie outside ±180°: a box centred on the date line is `west 170, east 190`.
   - Today's bounds are a subset of this, so every request an existing app sends means what it meant before.
   - *Ruled out:* `west > east` as the crossing form (GeoJSON's convention). It makes every width and range computation branch, and the client has a continuous camera, not a wrapped one.
   - The server still **accepts** `west > east` from an API caller and reads it as crossing (`east += 360`), so that form is never an error.

2. **The server normalises the box once, on the way in.** It shifts both edges by the same whole number of turns so that `west` lies in `[−180, 180)`. It refuses (422) a box that is invalid once normalised:
   - a latitude outside `[−90, 90]`, or `south ≥ north`;
   - `west == east`;
   - a width over 360°.

   Today such a box fails deep in the render instead. *Ruled out:* normalising in the renderer only, which would leave the job's stored request ambiguous.

3. **Tiles wrap east–west.**
   - `tile_range_for_bounds` stops clamping x. Its range may run below 0 or past `2**zoom − 1` for a normalised box past 180°.
   - `render_basemap` fetches `fetcher(zoom, tx % n, ty)` and pastes each tile at its unwrapped position, so the stitched canvas is continuous across the date line.
   - y is still clamped (the Mercator limit).
   - `zoom_for_target_size` and `crop_rect_for_bounds` need no change: they already work on continuous pixels.
   - *Ruled out:* the video's per-world-copy pieces. They exist because the video plans sheets across many frames. One poster box is a single stitch, and `tx % n` is the smaller change for the same tiles.
   - The video calls `tile_range_for_bounds` only with boxes already inside the world, so its numbers do not change.

4. **Projection by whole turns, relative to the frame's centre.**
   - **A point (pin, card anchor):** shifted to the copy nearest the frame's centre longitude, `lon − 360·round((lon − centre)/360)`.
   - **A route line:** unwrapped point to point, as `unwrap_lons` does. The whole line is then shifted by the one whole number of turns that brings its longitude midpoint `(min + max)/2` nearest the centre.

   A line keeps its shape, so a leg across the date line is drawn the short way, as one stroke. *Ruled out:* shifting each route point on its own to the copy nearest the centre, which tears a line that runs out of the frame.

5. **The app sends the frame it shows.**
   - `_confirm` builds the bounds from the camera: centre longitude ± half the visible width in degrees, from the zoom and the map's size. It no longer uses `visibleBounds`, whose `worldSafe` clipping is the cause.
   - The width is capped at 360°.
   - North and south still come from `visibleBounds`: latitude never wraps.

6. **The trip map's own fit stays as it is.** That fit is in five places in `map_panel.dart` and `image_export.dart`: a date-line trip still opens framed around the whole world. The user pans to the Pacific before framing the poster, which the map allows: it repeats east–west. Changing the fit is its own change, with its own tests, filed as a follow-up issue. *Ruled out:* folding it into this plan, which would double its client scope.

## Review envelope

REVIEW.md defaults apply. Nothing new crosses a trust boundary: the bounds come from an authenticated user's own request, as today. The new 422 is input validation on an existing route. No new service, concurrency or client.

## Boundaries crossed

- **API contract (F4).** `POST /api/projects/{trip_id}/poster` and its preview take `bounds` whose `east` may exceed 180° or whose `west` may be below −180°. `west > east` is read as crossing.
  - **Old apps:** they never send any of these, so their requests mean what they did. They stay unable to frame across the date line, as today.
  - **New 422:** a box with south ≥ north, west == east, a latitude outside ±90° or a width over 360°. Today those fail inside the render: as a job error for the full poster, and as a 500 or a flat preview. No valid request from any app version is refused.
- **Stored data.** The poster job's stored `request_json` holds the normalised bounds for new jobs. Jobs already stored are read as before: their bounds are inside ±180° with `west < east`, which normalisation leaves unchanged.
- **Schema, exports:** none.

## Conventions

- The normalisation lives in one function, `normalise_bounds(bounds) -> dict`, in `src/poster/tile_stitcher.py`. The API calls it, and so does the renderer, as a guard for jobs stored before this change. Nothing else re-implements it.
- Longitude shifts are always by whole turns (`360 * k`), never a clamp.

## Open decisions

None. The trip map's fit (Decision 6) is a follow-up issue, filed when this plan is delivered.

## Execution units

### Wave 1

#### U1 — Server: normalise, wrap tiles, project by whole turns

- **Goal:** a poster whose bounds cross the 180th meridian renders the right basemap, route and pins.
- **Scope:**
  - `src/poster/tile_stitcher.py`, `src/poster/poster_renderer.py` and `api/poster.py`;
  - tests: `tests/test_tile_stitcher.py`, `tests/test_poster_renderer.py`, `tests/test_poster_api.py`, and a new `tests/test_poster_antimeridian.py`.
- **Context:**
  - Read Decisions 1–4 and Boundaries crossed.
  - Examples to follow: `src/video/legs.py` `unwrap_lons` for the line unwrap, and `src/share_preview.py` `_projected` for shifting a whole line by whole turns.
  - `tests/test_tile_stitcher.py` `_ramp_fetcher` shows how to assert which tile landed where.
- **Do:**
  1. Add `normalise_bounds` (Decision 2, Conventions). It raises `ValueError` with a message saying which rule failed.
  2. `api/poster.py`: validate `BoundsIn` through `normalise_bounds` (a pydantic model validator, so the error is a 422), and store the normalised box in the job request and in the preview's render call.
  3. `tile_range_for_bounds`: stop clamping x (Decision 3), and update its docstring.
  4. `render_basemap`: fetch `fetcher(zoom, tx % n, ty)` while placing the tile at its unwrapped position. Keep the `max_tiles` count on the unwrapped range.
  5. `poster_renderer.py`:
     - `render_poster` and `render_poster_preview` call `normalise_bounds` on the request's bounds first, as the guard for older stored jobs.
     - `_Projector` gains the frame's centre longitude.
     - `project` shifts a point to the copy nearest it (Decision 4).
     - A new `project_line` unwraps a line and shifts it whole; `_project_route` uses it.
     - Pins and card anchors go through `project`.
- **Acceptance:** new tests in `tests/test_poster_antimeridian.py`, each failing on main:
  - `normalise_bounds` maps `{west: -190, east: -170}` and `{west: 170, east: -170}` both to `{west: 170, east: 190}`. It leaves a box already inside ±180° unchanged, and raises for `south >= north`, `west == east`, `|lat| > 90` and a width over 360.
  - `tile_range_for_bounds({west: 170, east: 190, ...}, z)` gives an x range that runs past `2**z − 1`.
  - `render_basemap` on that box asks the fetcher only for x in `[0, 2**z)`. Using the `_ramp_fetcher` pattern, the tile left of the date line is on the canvas's left half and the tile right of it on the right half.
  - `_Projector` on `{west: 170, east: 190}`: a pin at lon −175 projects inside the canvas, right of the pin at 175. A line `[(178, -17), (-172, -14)]` projects to two points closer together than a fifth of the canvas width.
  - A poster rendered with the fake fetcher for a trip whose track crosses the date line has no route pixel in the canvas's outer fifths. The box is 170..190 and the route runs 175..185.
  - API: posting a crossing box gives 202 or 200, and the stored `request_json` has the normalised bounds. Each invalid box gives 422.
  - `tests/test_tile_stitcher.py`, `tests/test_poster_renderer.py` and `tests/test_poster_api.py` pass unchanged, apart from the docstring assertion if one pins the old clamping.
  - `pytest --collect-only -q` over the whole suite passes.
- **Out of scope:** the client; the trip video; route styling; any change to how the frame's aspect is chosen.
- **Latitude:** local design. The shape of `project_line` and how the centre longitude is held are the implementer's, each listed in the report.
- **Escalate if:**
  - a file outside Scope is needed (X3);
  - an existing test asserts the old clamping in a way that is not just a docstring;
  - the video's `basemap_bands` turns out to call `tile_range_for_bounds` with a box outside the world.
- **Depends on:** nothing.

#### U2 — App: send the frame the poster picker shows

- **Goal:** confirming the frame picker over the date line sends a continuous box past ±180°.
- **Scope:** `flutter_client/lib/src/projects/map_panel.dart` (`FramePickerOverlay._confirm`, `posterBoundsFromLatLngBounds` or a new sibling); the `onNext` call sites in `flutter_client/lib/src/projects/app_screen.dart`; a new `flutter_client/test/poster_frame_bounds_test.dart`.
- **Context:**
  - Read Decisions 1 and 5.
  - Example to follow: `flutter_client/test/map_panel_fit_bounds_test.dart`, for pumping a `FlutterMap` with a controller and reading its camera.
- **Do:**
  1. Add a pure function `posterBoundsFromCamera(MapCamera camera) -> Map<String, double>`. It returns north and south from `visibleBounds`, and west and east as the centre longitude ± half the visible width in degrees (`width_px / (256 · 2^zoom) · 360`), with the width capped at 360.
  2. `_confirm` uses it. `onNext`'s signature changes from `LatLngBounds` to the map, and its two callers in `app_screen.dart` follow.
- **Acceptance:**
  - Unit tests: a camera centred at (−17, 180) at a zoom showing 20° gives west 170 and east 190. A camera centred at (48, 2) gives the same west and east as `visibleBounds`. A camera zoomed out past one world gives a width of exactly 360.
  - `flutter analyze` is clean, and `flutter test` passes.
- **Out of scope:** the trip map's fit (Decision 6); the preview widget's rendering.
- **Latitude:** local design for where the function lives and how the callers adapt.
- **Escalate if:**
  - flutter_map 8.4's `MapCamera` gives no unclipped centre or size;
  - a file other than `map_panel.dart`, `app_screen.dart` or the new test is needed.
- **Depends on:** nothing. It can be merged before U1: a box past 180 sent to an unpatched server fails, as today's crossing boxes already do.

## Definition of done

- A poster of a Fiji → Samoa trip, framed over the date line in the app, shows the basemap on both sides, the leg drawn the short way, and every pin in the frame in place.
- A box past ±180° or with `west > east` is accepted by the API and stored normalised. The four invalid shapes get 422.
- Existing posters render exactly as before: the existing poster tests pass unchanged.
- A follow-up issue exists for the trip map's fit across the date line (Decision 6).
- Issue #749 is closed by the PR, with a note that its tile half went with #768.
