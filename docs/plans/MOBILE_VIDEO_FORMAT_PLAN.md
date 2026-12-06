# Mobile (9:16) trip video format — Plan for #621

## Problem

The trip video is always 16:9: 1280×720 for 720p, 1920×1080 for 1080p
(TRIP_VIDEO_PLAN D8, D10). On a phone held upright, and in vertical feeds
(Reels, Stories, TikTok, Shorts, WhatsApp status), a landscape video plays as
a thin strip with black bars, or is cropped by the app. People share these
videos mostly from phones, so the default format is wrong for the place they
go. #621 asks for a **Mobile** format, 9:16 portrait at 720×1280 or 1080×1920,
next to the current **Wide**, which stays the default.

## Current state

- **API** (`api/video.py`): `HEIGHTS = (720, 1080)` and
  `WIDTH_FOR_HEIGHT = {720: 1280, 1080: 1920}` (l. 121–123) are the only place
  width is derived. `VideoRequest.height` (l. 215–220) is both the quality
  tier and the frame height. `create_video_job` (l. 715–717) and
  `create_video_preview_job` (l. 820–822) store
  `{..., "height": h, "width": WIDTH_FOR_HEIGHT[h], "camera": ...}` in
  `DBVideoJob.request_json`. The 1080p paywall `_ensure_height` (l. 310–317)
  compares the request's `height` with the plan's `max_video_height`.
  Pydantic ignores unknown body fields.
- **Renderer** (`src/video/renderer.py`): reads `size = (request["width"],
  request["height"])` (l. 486) and passes it on. ffmpeg takes `-s WxH`; both
  portrait sizes are even, as yuv420p needs.
- **Camera and basemap** (`camera.py`, `basemap_bands.py`): fits, bounds,
  leash, pan speeds, tile planning and the tile estimate use both axes or the
  frame area. `_fly` (l. 222–240) and `fixed_floor` (l. 604–611) use the
  width on purpose: the floor keeps a frame from spanning more than 180° of
  longitude, which is a width property, and a narrower `_fly` viewport only
  makes the pull-out more conservative.
- **Overlay** (`src/video/overlay.py`): every size comes from the frame
  height `h` (l. 445–452: line widths, marker, margin, HUD fonts). The title
  card's title and the end card's heading are fitted to `0.85 w`; the
  title-card subtitle (l. 865) and the end-card rows and footer (l. 876–894)
  are not, and rows are centred with `(w - tw) / 2`. HUD panels sit in
  corners (`_panel_rect`, l. 713–719; default `("tl", "bl", "br")`); nothing
  checks that two panels on one edge do not overlap. The overview camera's
  layout search (`_overview_hud`, l. 789–847) picks corners.
- **Preview** (`renderer.py` l. 498–528, 571–574): built at the target size,
  drawn at the fixed `PREVIEW_SIZE = (320, 180)`, zoom lowered by
  `log2(target width / 320)`.
- **Bench** (`src/video/bench.py` l. 59–61, 94): 16:9 from `--height`.
- **Client**: `video_config_dialog.dart` has the Length and Resolution
  `SegmentedButton`s (l. 305–345) and wraps the preview in
  `AspectRatio(16 / 9)` (l. 470–471). `video_job_notifier.dart` holds
  `height` (l. 291, 622–630), and `VideoPreviewSettings` (l. 198–207,
  459–477) decides when the preview is out of date. `video_api.dart`
  (l. 402–460) sends `height`.

## Decisions

- **D1 — `format` is a new request field; `height` stays the tier.**
  `VideoPlanRequest` and `VideoRequest` get
  `format: Literal["wide", "mobile"] = "wide"`. `height` keeps meaning the
  quality tier, 720 or 1080, which is the frame's **short side** in both
  formats. The API derives the frame: wide is `(WIDTH_FOR_HEIGHT[h], h)`,
  mobile is `(h, WIDTH_FOR_HEIGHT[h])`. The stored request gains
  `"format"` next to the real `width` and `height` in pixels.
  *Why:* the paywall (`_ensure_height`), the plan's `resolutions`, the
  `max_video_height` limit and its pricing bullet ("· 1080p") all keep
  working unchanged, because they all speak about the tier.
  *Ruled out:* sending width and height from the client (the client could
  ask for any size); making `height` the literal frame height (a free 720p
  portrait video would be "1280p" and refused).
- **D2 — The renderer keys on the frame, not on `format`.** Everything below
  the API reads `request["width"]` and `request["height"]` as today. A
  portrait frame is one where `width < height`. `format` in the stored
  request is for logs and for the preview's size (D5); old rows without it
  are wide.
- **D3 — Overlay sizes scale with the short side.** Replace `h` with
  `s = min(w, h)` in every size in `Overlay.__init__` and in the title and
  end cards. For a wide frame `s == h`, so wide output is unchanged pixel for
  pixel. In portrait, a 720×1280 frame gets the same line widths, marker,
  fonts and margins as a 1280×720 one.
  *Ruled out:* scaling with the height (everything 1.78× too large on a
  720 px-wide frame); with the diagonal (changes wide output).
- **D4 — Nothing leaves the frame, and portrait keeps clear of feed UI.**
  - Every text line on the title and end cards is fitted to `0.85 w`, as the
    title already is (the title-card subtitle, the end-card rows and the
    footer included). A wide video is unaffected whenever its text already
    fits, which is every current golden.
  - Two HUD panels on one edge never overlap. When the default corners
    would overlap (a narrow frame, a long place name), the panel that would
    collide stacks on the same side above or below the other, inside the
    frame. Wide frames keep today's corners whenever they do not overlap,
    which is every current golden.
  - **Safe area, portrait only.** *Orchestrator default under the owner's
    delegation of 2026-12-06, owner to confirm.* Vertical feeds draw their
    own UI over the top and bottom of a video (account name and caption,
    like and share buttons). In a portrait frame the HUD and the cards keep
    out of the top 10 % and the bottom 20 % of the height, and the right
    12 % of the width at the bottom right. Wide frames have no safe area,
    as today.
  - The overview camera's corner search (`_overview_hud`) runs on the
    same panel rectangles, so it inherits both rules.
- **D5 — The preview follows the format.** `PREVIEW_SIZE` becomes a function
  of the target size: `(320, 180)` for wide, `(180, 320)` for portrait. The
  zoom offset stays `log2(target width / preview width)`: 1280/320 and
  720/180 are both 4×, so the preview still shows the video's area. The
  client's preview box takes the format's aspect ratio.
- **D6 — Camera and basemap stay as they are.** They are already symmetric
  where it matters (Current state); `fixed_floor` stays width-based because
  the 180° rule is about longitude. A portrait route that runs east–west is
  framed by `_fit_box` on both axes, so it fits, smaller. That is the honest
  frame for that route; no special fit.
- **D7 — Client: a Format control.** A `SegmentedButton<String>` "Wide /
  Mobile" in the video dialog, next to Resolution, following the design
  system's SegmentedButton rules (`design_tokens.dart`). Wide is the default
  every time the dialog opens. Resolution labels stay "720p / 1080p". The
  format is part of `VideoPreviewSettings`, so changing it marks the preview
  out of date.
  *Ruled out:* remembering the last format per user (a preference the issue
  does not ask for).
- **D8 — Same budgets.** A portrait frame has the same pixel count as its
  wide twin, and tile planning is area-based. Memory and render-time budgets
  (VIDEO_CAMERA_QUALITY_PLAN D8, docs/VIDEO.md) are unchanged; the 1080p
  benchmarks gain a portrait twin that must meet the same gates.

## Review envelope

REVIEW.md defaults apply. No new trust boundary, service or concurrency: the
new field is a two-value enum validated by Pydantic, and the size is derived
on the server from it.

## Boundaries crossed

- **API contract:** additive. `format` is optional with default `"wide"` on
  `POST /video/plan`, `POST /video` and the preview route. An old client
  sends no `format` and gets wide, as today. A new client talking to an old
  server has its `format` ignored and gets wide; the client cannot tell, and
  that is accepted for the deploy window (server and client ship together).
  No response field changes.
- **Stored data:** `DBVideoJob.request_json` gains a `"format"` key on new
  rows. No migration: it is a JSON string column, and rows without the key
  are wide (D2).
- **Schema:** none. **Export format:** none.

## Conventions

- Wide output must not change. Every existing video test and golden passes
  unmodified, except where a test pins the old height-only rule by name
  (`test_the_marker_is_3_75_percent_of_the_frame_height`), which is renamed
  to the short side and keeps its wide cases.
- Server tests that render use the existing small sizes; the portrait twin of
  `SMALL = (320, 180)` is `(180, 320)`.
- Python tests that need osmium or ffmpeg run in the `vlo-pytest` container
  (`/venv/bin/python -m pytest -p no:cacheprovider`); Flutter tests run in
  the `traxjourney-flutter-3.50.1-tests` container.
- The commit that adds the client control carries
  `Release-Note: Trip videos can now be made in a Mobile format (9:16 portrait, 720×1280 or 1080×1920) for phones and vertical feeds, next to the usual Wide format.`

## Open decisions

None blocking. D4's safe-area figures are an orchestrator default for the
owner to confirm; changing them later is a constant edit.

## Execution units

### Wave 1

#### U1 — API: the format field

- **Goal:** a video, plan or preview request carries `format`, and the
  stored request has the right frame size for it (D1, D2).
- **Scope:** `api/video.py`, `tests/test_video_api.py`,
  `tests/test_video_preview_api.py`.
- **Context:** D1, D2, Boundaries crossed. `_OptionsBody`, `VideoRequest`,
  `VideoPlanRequest` (l. 185–220); `create_video_job` (l. 700–720);
  `create_video_preview_job` (l. 805–825). Example to follow: how
  `camera` is declared and stored.
- **Do:**
  1. Add `VideoFormat = Literal["wide", "mobile"]` and
     `format: VideoFormat = "wide"` to the request models (on the shared
     base if every route takes it).
  2. Add `frame_size(height, format) -> (width, height)` next to
     `WIDTH_FOR_HEIGHT`, and use it in both create routes. Store
     `"format"` in the request dict.
  3. Leave `_ensure_height`, `_max_height` and `resolutions` alone: they
     speak about the tier.
  4. Tests: default is wide (stored `width 1280, height 720, format wide`);
     mobile 720 stores `720×1280`; mobile 1080 stores `1080×1920`; mobile
     1080 on the free plan is 402 like wide 1080, and mobile 720 on free is
     accepted; an unknown format is 422; the preview route stores the same
     sizes.
- **Acceptance:** `pytest tests/test_video_api.py tests/test_video_preview_api.py tests/test_video_quota.py -q`
  passes, existing assertions unmodified.
- **Out of scope:** the renderer, the client.
- **Latitude:** local design.
- **Escalate if:** an existing test must change; a file outside Scope must
  change (X3).
- **Depends on:** —

#### U2 — Overlay: short side, fit, no overlap, safe area

- **Goal:** the overlay draws a portrait frame at the same visual size as its
  wide twin, keeps every text and panel inside the frame and clear of each
  other, and keeps portrait HUD and cards out of the feed UI (D3, D4).
- **Scope:** `src/video/overlay.py`, `tests/test_video_overlay.py`.
- **Context:** D3, D4. `Overlay.__init__` (l. 434–460), `_panel_size` /
  `_panel_rect` / `_panel` (l. 702–736), `_overview_hud` (l. 789–847),
  `_title_card` (l. 858–870), `_end_card` (l. 872–895). Example to follow:
  the title's existing `_fit_stack(..., w * 0.85)`.
- **Do:**
  1. Sizes from `s = min(w, h)` (D3).
  2. Fit every card line to `0.85 w` (D4).
  3. A content rectangle: the full frame minus `margin` for wide; for
     portrait, also minus the safe area (D4). `_panel_rect` and the cards
     place inside it.
  4. Resolve overlapping panels on one edge by stacking, and make
     `_overview_hud` use the resolved rectangles.
  5. Tests:
     - Wide output is byte-identical: the existing overlay tests and
       goldens pass unmodified (the marker test renamed per Conventions).
     - At 720×1280 and 1080×1920: line widths, marker and fonts equal those
       at 1280×720 and 1920×1080.
     - At 720×1280 with long texts (a 40-character place name, a long trip
       title and subtitle, end-card rows with large numbers): every panel
       and text line is inside the content rectangle and no two panels
       overlap.
     - Portrait panels and cards avoid the safe area; wide ones are where
       they were.
- **Acceptance:** `pytest tests/test_video_overlay.py tests/test_video_overview_framing.py tests/test_video_renderer.py -q`
  passes in the vlo-pytest container.
- **Out of scope:** camera; preview; the API.
- **Latitude:** local design (the stacking rule's details).
- **Escalate if:** a wide golden or existing test changes; the overview
  layout search needs a different objective to stay clear of the route.
- **Depends on:** —

#### U3 — Renderer: preview size and bench

- **Goal:** previews and the bench follow the frame's orientation (D5, D8).
- **Scope:** `src/video/renderer.py`, `src/video/bench.py`,
  `tests/test_video_preview_render.py`, `tests/test_video_bench.py`,
  `tests/test_video_renderer.py`, `tests/test_video_memory.py`.
- **Context:** D5, D8. `PREVIEW_SIZE`, `preview_zoom_offset`,
  `render_preview` (l. 498–655); `bench.py` `_frame_size` and `--height`
  (l. 59–94); `test_benchmark_1080p_60s` (test_video_renderer.py
  l. 1012–1030); `test_video_memory.py` l. 157–175.
- **Do:**
  1. `preview_size(target) -> (320, 180)` or `(180, 320)` by orientation;
     use it where `PREVIEW_SIZE` was, keeping the constant for wide.
  2. `bench.py --format wide|mobile` (default wide).
  3. Tests: a portrait preview renders at 180×320 with the same zoom offset
     as its wide twin; a small portrait video (180×320) renders end to end
     and ffprobe reports 180×320; a portrait twin of the 1080p benchmark
     (gated by `VIDEO_BENCH=1` like the original) and of the one-frame
     memory test at 1080×1920, with the same limits.
- **Acceptance:** `pytest tests/test_video_preview_render.py tests/test_video_bench.py tests/test_video_renderer.py tests/test_video_memory.py -q`
  passes in the vlo-pytest container, wide assertions unmodified.
- **Out of scope:** overlay; API.
- **Latitude:** local design.
- **Escalate if:** the portrait memory test exceeds the wide limit.
- **Depends on:** —

#### U4 — Client: the Format control

- **Goal:** the video dialog offers Wide / Mobile and sends it; the preview
  box follows it (D5, D7).
- **Scope:** `flutter_client/lib/src/api/video_api.dart`,
  `flutter_client/lib/src/projects/video_job_notifier.dart`,
  `flutter_client/lib/src/projects/video_config_dialog.dart`,
  `flutter_client/test/video_config_dialog_test.dart`,
  `flutter_client/test/video_job_notifier_test.dart`.
- **Context:** D5, D7, the API contract in D1. The Resolution control
  (`video_config_dialog.dart` l. 329–345) and `setHeight` / the preview
  settings in the notifier are the example to follow.
- **Do:**
  1. `video_api.dart`: `createVideoJob`, `createVideoPreview` and the plan
     call send `'format'` (`'wide'` or `'mobile'`).
  2. Notifier: a `format` field, default wide, `setFormat`, included in
     `VideoPreviewSettings`, sent by `submit` and `preview`.
  3. Dialog: a "Format" `SegmentedButton` with "Wide" and "Mobile", next to
     Resolution; the preview `AspectRatio` is `16 / 9` or `9 / 16`.
  4. Tests: default wide is sent; choosing Mobile sends mobile; changing
     format marks the preview out of date; the preview box is 9:16 in
     Mobile.
- **Acceptance:** `flutter analyze` clean; `flutter test` passes in the
  container.
- **Out of scope:** server; remembering the choice.
- **Latitude:** local design.
- **Escalate if:** the dialog's 380 px width cannot fit the control.
- **Depends on:** — (codes against D1's contract)

### Wave 2

#### U5 — Docs

- **Goal:** the docs describe the two formats.
- **Scope:** `docs/VIDEO.md`, `docs/plans/README.md`.
- **Context:** this plan; docs/VIDEO.md's format, preview and benchmark
  sections.
- **Do:** describe Wide and Mobile, the tier as the short side, the
  short-side overlay rule and the portrait safe area, the preview size per
  format, and the portrait benchmark; add this plan to the index.
- **Acceptance:** the doc names both formats and their sizes; links work.
- **Out of scope:** code.
- **Latitude:** wording.
- **Escalate if:** —
- **Depends on:** U1–U4.

## Definition of done

- A Mobile video is 720×1280 (free) or 1080×1920 (paid), with overlays at the
  same visual size as Wide, nothing outside the frame, and portrait HUD and
  cards out of the feed safe area.
- Wide output is unchanged: every existing video test and golden passes
  unmodified.
- The paywall, plan resolutions and pricing bullet are unchanged.
- The preview matches the format, on the server and in the dialog.
- Old clients get Wide; no migration.
- Tests above added and passing; full suite and CI green; graphify updated
  after merge.
