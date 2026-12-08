# Brand mark on posters, videos and share images — Plan for #713

Silent run under the owner's instruction of 2026-12-07. Choices the owner has
not made are marked **orchestrator default, owner to confirm**.

## Problem

A poster, a trip video and a share image are the three things a traveller
shows to other people, and none of them says where it was made. The video's
end card prints the word "TraxJourney" with no address; the poster and the
share image carry nothing. For a product whose launch plan relies on
travellers showing their trips, every export is a missed introduction.

The owner decided (2026-12-07): the mark is shown on the Free plan and is
removable on paid plans.

The same three artefacts also print no credit for the map they are drawn on
(Mapbox and OpenStreetMap for posters and videos, Esri for share images). The
map providers' terms ask for it on static and printed maps. That is not a
plan feature and is not removable.

## Current state

- `src/brand.py:10` `APP_NAME`, `:12` `REPO_URL`; no site address.
  `flutter_client/lib/src/core/brand.dart:9` `kAppName`; no site address
  (`traxjourney.com` is hand-written in `plan_widgets.dart:419,427` and
  `welcome_screen.dart:683`).
- Poster: `api/poster.py` has no plan check. `PosterConfigIn` (`:80–101`) is
  the options object; fields inside `config` survive `scrub_request`
  (`src/poster/poster_job_runner.py:68`), new top-level fields do not.
  `_compose_poster_image` (`src/poster/poster_renderer.py:840–1033`) draws
  the map edge to edge; the legend is bottom-left (`_draw_legend`, `:679`);
  card placement takes `obstacles=[title_rect]` (`:984–989`). Text sizes are
  in points through `TypeScale(dpi)`; colours come from the theme.
- Video: `_end_card` (`src/video/overlay.py:929–961`) draws a literal
  `"TraxJourney"` footer (`:947`). Options travel as `VideoOptions`
  (`src/video/options.py:231–250`), stored in `request_json` **only when not
  the default**; tests compare `request_json` by exact equality
  (`tests/test_video_api.py:582`). `api/video.py` resolves the requester's
  plan for height and quota (`_max_height`, `:364`). `VideoPlanOut`
  (`:309–332`) carries capability flags the client feature-detects. Golden
  end-card images live in `tests/golden/video/` and are regenerated on Linux
  with `VIDEO_UPDATE_GOLDEN=1`.
- Share image: `performOffscreenExport`
  (`flutter_client/lib/src/projects/image_export.dart:123`) captures a map
  and re-composites it on a canvas (`:312–336`), where the optional title is
  painted. Two callers: the PNG export dialog (`ImageExportDialog`,
  `:30–88`) and the social share flow
  (`share_asset_source_impl.dart:33–58`, fixed options). No test covers it.
- The client has no shared billing state; widgets call
  `BillingService().status()` (`billing_service.dart:350`). With billing off
  the server reports the top plan, so `isPaid` is true on a self-hosted
  server.
- Plan cards: `features_for` (`src/billing/plans.py:316–343`) appends
  `_EXTRA_FEATURES`; `tests/test_plan_features_backed.py` requires every
  extra line to be listed in `_CODE_BACKED` with existing routes.

## Decisions

1. **One text, defined once per language.** The mark reads
   `Made with TraxJourney · traxjourney.com`. Python: `SITE_HOST =
   "traxjourney.com"` and `BRAND_MARK = f"Made with {APP_NAME} · {SITE_HOST}"`
   in `src/brand.py`. Dart: `kSiteHost` and `kBrandMark` in `brand.dart`.
   The address is the product's home, not the server's `FRONTEND_ORIGIN`: a
   self-hosted server's exports that keep the mark still point at the
   project. *Rules out* deriving it from the origin, which would print
   `localhost:5500` or a private host on a poster.
   *Orchestrator default, owner to confirm (wording).*

2. **Who may remove it: one server rule.**
   `entitlements.brand_mark_removable(sess, user_info_id) -> bool` is `True`
   when billing is off, or when the account has a paid plan **of its own,
   whatever a trial adds** — from #718's `plan_state(...)`:
   `plan != FREE and (not from_trial or subscribed_plan != FREE)`. That
   form needs nothing `PlanState` does not carry, and gives: an
   administrator's override to a paid plan → yes; an override to Free, even
   over a live subscription → no (R3-1); a trial alone → no; a subscriber
   whose trial outranks the plan they bought → yes (R2-1). The billing-off
   test comes first: `plan_state` reports `subscribed_plan == FREE` there.
   It does not look at `quotas_enforced()`: the mark is a plan feature, not a
   quota, and applies as soon as billing is on. *Rules out* tying it to quota
   enforcement, which would make "removable on paid plans" false on a server
   that sells plans but has not switched enforcement on.
   **A trial does not remove the mark.** The owner's words were "removable
   on paid plans"; under #718 every new account starts in a trial, which is
   when first exports are made, so counting the trial would switch the
   feature off for exactly the exports it exists for. *Orchestrator default,
   owner to confirm (round 1 envelope question).*

3. **Self-hosted servers may remove it.** Billing off means the top plan
   everywhere else in the product; the mark follows. *Orchestrator default,
   owner to confirm.*

4. **Shown by default, for everyone.** The option is `brand_mark`, default
   `true`. A paid account turns it off per export. Nothing remembers the
   choice between exports. *Rules out* default-off for paid plans, which
   would give away the introduction the feature exists for.
   *Orchestrator default, owner to confirm.*

5. **A Free account's opt-out is overridden, not refused.** When a request
   carries `brand_mark: false` and the requester may not remove the mark, the
   server renders with the mark and stores `true`. No 402: the client never
   offers the choice to such an account, so a refusal would only ever be
   seen by a stale or modified client, and an export with a mark is a better
   outcome for that person than a failed export. The requester is the person
   asking for the export (a companion's own plan decides, as for video
   height today).

6. **How the client learns it.**
   - `GET /api/billing/me` gains `brand_mark_removable: bool`. The poster
     dialog and the share image read it.
   - `VideoPlanOut` gains `brand_mark_removable: bool`, next to the other
     capability flags; the video dialog already has the plan in hand.
   - Field absent (older server): the client shows no toggle and sends
     nothing; the share image, which the client draws itself, carries the
     mark.

7. **Share image: enforced in the client only.** The image never touches the
   server. A modified client can drop the mark; that is accepted (the client
   is AGPL and the image is the user's own map screenshot).

8. **Map credit is always printed and is not an option.** Poster and video:
   `© Mapbox © OpenStreetMap`. Share image: `© Esri`. Constants live beside
   the tile sources (`src/poster/tile_stitcher.py`,
   `flutter_client/lib/src/projects/basemaps.dart`). On video the credit is
   on the end card only. *Orchestrator default, owner to confirm:* whether a
   credit is needed on every video frame is the owner's reading of the
   provider's terms (Open decision O2).

9. **Placement.**
   - *Poster:* one line in the bottom-right corner inside the page margin,
     style `label` (6.5 pt, muted), on the same surface the legend uses so it
     reads on any map: the mark (when on), then the map credit. Its rectangle
     joins `obstacles` so no card is placed over it. The preview draws it
     too. The footer is drawn last, after the title card and the legend. The
     title card can be dragged anywhere, including this corner (R1-1): when
     its resolved rectangle intersects the footer's, the title card is moved
     up until its bottom edge is one gutter above the footer, but never above
     the top page margin (a title card too tall to clear the footer stays at
     the margin and the footer is printed over its corner). The move is made
     where the title rectangle is resolved, **before** card placement, so
     the rectangle given to `obstacles` and the rectangle drawn are the same
     one (R2-2). The footer is one line of 6.5 pt text, so the move is a few
     millimetres.
   - *Video:* the end card's footer. Mark on: `BRAND_MARK`; below it, smaller,
     the map credit. Mark off: the credit only. The title card is unchanged.
   - *Share image:* a strip along the bottom edge **of the map area**, not
     of the canvas — when the elevation chart is included it sits below the
     map and the strip must not cover its axis (R1-2). Mark at the left
     (when on), credit at the right, small text on a translucent white band,
     inside the image's existing size.

10. **Advertised on the paid plan cards.** `_EXTRA_FEATURES` for the three
    paid plans gains `"Exports without the TraxJourney mark"`, listed in
    `_CODE_BACKED` against the poster and video create routes. Because that
    test only checks the routes exist, U2 and U3 each add a test that the
    feature is in fact gated (Free cannot, paid can).

11. **English only**, like every other string the server renders and the
    client shows.

## Review envelope

REVIEW.md defaults apply, with these additions:

- No new trust boundary. The plan check for poster and video is the
  server's; the share image's is in the client by Decision 7 and a finding
  that "a modified client removes the mark" is outside the envelope.
- Old clients against the new server: they send no `brand_mark`; they get
  the mark. New client against an old server: Decision 6.
- Poster and video jobs already queued when the server is upgraded carry no
  `brand_mark` and render with the mark.
- Delivery starts after #718 (trial) is merged; Decision 2 uses its
  `plan_state`.

## Boundaries crossed

- **API contract (F4):** additive only. `PosterConfigIn.brand_mark`
  (default `true`); `brand_mark` on the video create and preview bodies
  (default `true`); `brand_mark_removable` on `/api/billing/me` and on the
  video plan response.
- **Stored data:** poster `request_json.config.brand_mark` is always stored
  (the config object is stored whole today). Video `request_json` stores
  `brand_mark` only when `false`, keeping existing rows and the exact-equality
  tests valid. No migration.
- **Rendered output:** every new poster, video end card and share image
  changes (map credit; mark by default). The video golden images are
  regenerated.

## Conventions

- The mark's text is never written as a literal outside `src/brand.py` and
  `brand.dart`; tests import the constant.
- Python tests run in the `vlo-pytest` container (the host blocks a native
  module); Flutter tests run in the Flutter test container. No `flutter
  build`.
- Commits that change what a user sees carry a `Release-Note:` trailer in
  English.

## Open decisions

- **O1 — wording and defaults** (Decisions 1, 3, 4): owner to confirm after
  seeing it on validation. Changing any of them is a one-line change.
- **O2 — map credit: wording, and every video frame** (Decision 8): the
  owner's reading of the providers' terms. The basemaps are satellite
  styles; the providers may ask for an imagery-supplier credit (for example
  Maxar), the Mapbox wordmark on static or printed maps, or Esri's
  data-provider line. Not blocking: the credits here are strictly more than
  today, and the wording is two constants plus the regenerated golden
  images.
- **O3 — the interactive map shows no tile credit either.** Out of scope
  here; to be raised as its own issue.

## Execution units

### Wave 1

#### U1 — The rule, the constants and the plan card line

- **Goal:** The server can say whether an account may remove the mark, tells
  the client, and the paid plan cards advertise it.
- **Scope:** `src/brand.py`; `src/billing/entitlements.py`; `api/billing.py`
  (the `/me` response only); `src/billing/plans.py`; `tests/test_brand.py`;
  `src/poster/tile_stitcher.py` (the credit constant only);
  `tests/test_plan_features_backed.py`; `tests/test_brand_mark_rule.py`
  (new); the billing API test file that asserts the `/me` body, only where
  it asserts the exact key set.
- **Context:** Decisions 1, 2, 3, 6, 10. `plan_for`
  (`src/billing/entitlements.py`) is the example of a per-account plan
  question; `billing_enabled()` the example of the billing switch. The
  existing `_EXTRA_FEATURES[FREE]` and its `_CODE_BACKED` entries are the
  example for a plan-card line.
- **Do:**
  1. `src/brand.py`: `SITE_HOST`, `BRAND_MARK` (Decision 1);
     `tile_stitcher.MAP_CREDIT = "© Mapbox © OpenStreetMap"` (Decision 8;
     here so that U2 and U3 both import it, R1-4).
  2. `entitlements.brand_mark_removable(sess, user_info_id, now=None)`
     (Decision 2).
  3. `/api/billing/me`: add `brand_mark_removable`.
  4. `plans.py`: the line of Decision 10 for `TIER_1`, `TIER_2`, `TIER_3`;
     `test_plan_features_backed._CODE_BACKED`: the line mapped to
     `POST /api/projects/{trip_id}/poster` and the video create route.
- **Acceptance:** `tests/test_brand_mark_rule.py`: billing off → `True`;
  billing on and Free → `False`, with quotas enforced and not enforced;
  billing on and each paid plan → `True`; admin override to a paid plan →
  `True`; an account in a live trial with no subscription → `False`; an
  account that bought Tier 1 during a live Tier 2 trial → `True`; an
  account whose subscription equals or outranks its trial → `True`; an
  administrator's override to Free on an account with a live paid
  subscription → `False`; `/api/billing/me` carries the field in each case.
  `tests/test_brand.py` pins `BRAND_MARK` contains `APP_NAME` and
  `SITE_HOST`. `pytest tests/test_brand_mark_rule.py tests/test_brand.py
  tests/test_plan_features_backed.py tests/test_billing*.py -q` passes, and
  `pytest --collect-only -q` on the whole suite collects without error.
- **Not in scope:** any renderer; any client file.

### Wave 2

#### U2 — Poster: the mark, the map credit, the gate

- **Goal:** Every poster and poster preview prints the map credit, and the
  mark unless a permitted account turned it off.
- **Scope:** `api/poster.py`; `src/poster/poster_renderer.py`;
  `tests/test_poster_renderer.py`; `tests/test_poster_api.py`;
  `tests/test_poster_consent.py` only if a scrub assertion needs the new
  config key.
- **Context:** Decisions 4, 5, 8, 9. `_draw_legend`
  (`poster_renderer.py:679–719`) is the example for a small surfaced text
  box anchored to a corner at the margin; the `title_rect` obstacle
  (`:984–989`) is the example for keeping cards off a rectangle.
  `TestThemedDrawing` (`tests/test_poster_renderer.py:1040–1129`) and the
  `_draw_trip_summary` spy (`:1379`) are the examples for asserting on a
  drawn element.
- **Do:**
  1. `PosterConfigIn.brand_mark: bool = True`.
  2. In the create and preview routes, before the request is stored or
     rendered: if `brand_mark` is false and
     `not brand_mark_removable(sess, requester)`, set it to true
     (Decision 5).
  3. `_draw_footer_mark(...)` in the renderer per Decision 9, using
     `BRAND_MARK` and `tile_stitcher.MAP_CREDIT` (both from U1), called last
     from `_compose_poster_image` for both layouts; its rectangle is computed
     before card placement and added to `obstacles`, and the title card's
     rectangle is moved up when the two intersect (Decision 9). A `config`
     without the key (older stored requests) means mark on.
- **Acceptance:** renderer tests: the footer function is called with the
  mark and the credit by default; with `brand_mark: false` it is called with
  the credit only; its rectangle lies inside the page margin at the
  bottom-right in A4 and A0, portrait and landscape, and no card rectangle
  intersects it in the perimeter layout; with `title_position` `{x: 1, y: 1}`
  the title card's rectangle ends above the footer's, the footer is drawn
  after it, the rectangle passed to card placement as an obstacle is the
  moved one, and a title card as tall as the usable page keeps its top at
  the margin; pixels of the footer surface are
  present in that corner. API tests: a Free account (billing on) posting
  `brand_mark: false` has `true` stored and rendered, on create and on
  preview; a paid account and a billing-off server keep `false`; a request
  without the field stores `true`. `pytest tests/test_poster*.py
  tests/test_card*.py -q` passes.
- **Not in scope:** the poster e-mails; the title card beyond the move of
  Decision 9; client files.

#### U3 — Video: end-card mark, map credit, the gate

- **Goal:** The end card prints the map credit, and the mark unless a
  permitted account turned it off; the dialog can learn whether the choice
  exists.
- **Scope:** `api/video.py`; `src/video/options.py`; `src/video/overlay.py`;
  `src/video/renderer.py` (passing the option to `Overlay` only);
  `tests/test_video_api.py`; `tests/test_video_overlay.py`;
  `tests/test_video_renderer.py`; `tests/test_video_options.py` if it
  exists; `tests/golden/video/end.png`, `overview_end.png`.
- **Context:** Decisions 4, 5, 6, 8, 9. `format` is the example of an option
  stored only when it is not the default (`_size_fields`,
  `api/video.py:140–145`; `VideoOptions.to_request`). `_max_height`
  (`:364`) is the example of resolving the requester's plan in this file.
  The `formats` flag on `VideoPlanOut` is the example of a capability flag.
  `_end_card` (`overlay.py:929–961`) is the code to change.
- **Do:**
  1. `brand_mark: bool = True` on the create/preview body; overridden to
     true when the requester may not remove it (Decision 5); stored in
     `request_json` only when false.
  2. `VideoPlanOut.brand_mark_removable`.
  3. `Overlay(..., brand_mark=True)`; `_end_card` footer per Decision 9,
     using `BRAND_MARK` and `tile_stitcher.MAP_CREDIT` (both from U1). Both
     lines go through `_fit_text` so they stay
     inside the content rectangle in portrait and at preview size.
  4. Regenerate the two end-card golden images in the Linux container with
     `VIDEO_UPDATE_GOLDEN=1`, and look at them before committing.
- **Acceptance:** overlay tests: the end card with the mark is taller in its
  footer than without; both stay inside `content_rect()` for wide, mobile
  and preview sizes; no literal "TraxJourney" remains in `overlay.py`. API
  tests: Free (billing on) sending `false` → no `brand_mark` key stored and
  the worker renders the mark; paid sending `false` → `"brand_mark": false`
  stored; default request → `request_json` equal to today's exact dict; the
  plan response carries the flag for Free, paid and billing-off. `pytest
  tests/test_video*.py -q` passes with the regenerated goldens.
- **Not in scope:** per-frame credit; the title card; client files.

#### U4 — Client: brand constants, the toggle in the poster and video dialogs

- **Goal:** A permitted account sees a "Show the TraxJourney mark" switch in
  both dialogs and its choice reaches the server; nobody else sees it.
- **Scope:** `flutter_client/lib/src/core/brand.dart`;
  `lib/src/billing/billing_service.dart`;
  `lib/src/projects/poster_config_dialog.dart`;
  `lib/src/projects/poster_preview_card.dart` only if the mock-up should
  show the mark; `lib/src/api/video_api.dart`;
  `lib/src/projects/video_job_notifier.dart`;
  `lib/src/projects/video_config_dialog.dart`; their tests under
  `flutter_client/test/`.
- **Context:** Decisions 1, 4, 6. `tripSummary` in `PosterConfigOptions`
  (`poster_config_dialog.dart:17–61`) is the example of a config boolean
  with `toJson`; `setFormat` and `format` through `VideoRequestNotifier`,
  `VideoPreviewSettings` and `createVideoJob` are the example of a video
  option end to end (the settings record drives `previewOutOfDate`: the new
  field must be in it). `plan.formats` is the example of reading a
  capability flag that may be absent.
- **Do:**
  1. `brand.dart`: `kSiteHost`, `kBrandMark`. The hand-written
     `traxjourney.com` strings elsewhere are parts of longer copy and stay.
  2. `BillingStatus.brandMarkRemovable` (`bool?`, null when absent).
  3. Poster dialog: fetch the status when the dialog opens (injectable
     `BillingService`, as `plan_screen.dart` does); when
     `brandMarkRemovable == true` show the switch (default on) and send
     `brand_mark` in `config`; otherwise no switch and no key.
  4. Video: `brandMarkRemovable` on the plan model; notifier field and
     setter; the switch in the dialog body when the flag is true; send
     `brand_mark: false` only when turned off; include the field in
     `VideoPreviewSettings`.
- **Acceptance:** widget tests: the switch is absent when the flag is false
  or missing and present when true, in both dialogs; turning it off puts
  `brand_mark: false` in the poster `config` and in the video create and
  preview bodies; left on, the video bodies carry no `brand_mark` key;
  changing it marks an existing video preview out of date. `flutter analyze`
  clean; `flutter test` passes.
- **Not in scope:** the share image; plan screens.

### Wave 3

#### U5 — Share image: the mark and the map credit

- **Goal:** The exported PNG and the social-share map image carry the map
  credit, and the mark unless a permitted account turned it off.
- **Scope:** `flutter_client/lib/src/projects/image_export.dart`;
  `lib/src/projects/basemaps.dart` (credit constant);
  `lib/src/share/share_asset_source_impl.dart`;
  `lib/src/share/share_interfaces.dart` (`renderMapImage` gains the
  parameter) and every fake of it under `flutter_client/test/share/`;
  `lib/src/projects/social_share_dialog.dart`;
  `lib/src/share/social_share_controller.dart`; `lib/src/app_screen.dart`
  (the export call site only); tests under `flutter_client/test/`.
- **Context:** Decisions 6, 7, 8, 9. The title painting in the composite
  pass (`image_export.dart:320–333`) is the example for drawing text on the
  canvas; `includeTitle` in `ImageExportOptions` and its checkbox are the
  example for an option; `_includeMap` in `SocialShareModal`
  (`social_share_dialog.dart:137–146, 301–327`) is the example of a share
  toggle flowing to the controller. Depends on U4
  (`BillingStatus.brandMarkRemovable`, `kBrandMark`).
- **Do:**
  1. Extract the composite pass into a function that takes the captured
     image, the title, `showBrandMark` and the height of the map area in
     image pixels, and returns the picture — so it can be tested without
     tiles. Paint the strip of Decision 9 at the bottom of the map area.
  2. `ImageExportOptions.showBrandMark` (default true). The export dialog
     and the share modal fetch the billing status; the checkbox/toggle
     appears only when `brandMarkRemovable == true`; a null or false flag
     forces the mark. The share modal's value travels
     modal → `SocialShareController.share` → `ShareAssetSource.renderMapImage`
     → `ImageExportOptions`; it does not go through `SocialPostComposer`
     (the mark is not part of the post's text).
  3. `basemaps.dart`: `kShareImageCredit = '© Esri'`.
- **Acceptance:** a test renders the composite function over a blank image
  and finds non-background pixels in the strip at the bottom of the map
  area, more of them at the left with the mark than without; with a map area
  shorter than the image (chart included) the rows below the map area are
  untouched; widget tests for the export dialog and
  the share modal: toggle absent for false/null, present for true, and its
  value reaches `performOffscreenExport`'s options (through a fake).
  `flutter analyze` clean; `flutter test` passes.
- **Not in scope:** changing the share image's tile provider or size.

#### U6 — Documents

- **Goal:** The billing reference and the launch checklist describe the mark.
- **Scope:** `docs/BILLING.md`; `docs/LAUNCH_QA.md`.
- **Context:** Decisions 2–5, 8. The existing per-limit section of
  `docs/BILLING.md` is the example.
- **Do:** a short section in `BILLING.md` (who may remove it, billing off,
  that a trial does not, what is stored, the client-only share image); `LAUNCH_QA.md` rows:
  poster, video and share image on a Free and on a paid account, mark on and
  off, legible on a light and a dark poster theme, in a mobile-format video.
- **Acceptance:** `pytest tests/test_docs_layout.py
  tests/test_text_files_are_utf8.py tests/test_no_legacy_brand.py -q`
  passes.
- **Not in scope:** the terms of service.

## Definition of done

- A Free account on a billing-enabled server cannot produce a poster or a
  video without the mark, whatever it sends.
- A paying account and a self-hosted server can turn the mark off per
  export; it is on by default. An account in a trial cannot.
- Every poster, video end card and share image prints the map credit.
- The paid plan cards say so, and a test proves the gate behind the line.
- Older clients and older stored jobs behave as before, plus the mark.
- The full Python suite, `flutter analyze` and `flutter test` pass.
