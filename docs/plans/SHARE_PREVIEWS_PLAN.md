# Share links: link previews and a guest prompt — Plan for #712

Silent run under the owner's instruction of 2026-12-07. Product choices the
owner has not made are marked **orchestrator default, owner to confirm**.

## Problem

- A share link pasted into a chat or social app previews as "TraxJourney"
  with no image: `/share/<token>` answers with the generic Flutter shell,
  which has no Open Graph or Twitter card tags. The link is the product's
  main way of being seen by people who do not have an account, and it says
  nothing about the trip.
- A guest who opens the link sees `AnonBanner` ("Browsing as a guest —
  login/register to enable the full experience"). Nothing invites them to
  make a trip of their own.

## Current state

- `/share/<token>` falls to the SPA catch-all (`api/router.py:769-780`),
  which returns `_shell_response()` (735-739): `web_client/index.html` as a
  file, `no-cache`. No templating, no token check; without a web build the
  catch-all is not registered and the path is a 404. The shell has
  `<title>TraxJourney</title>` and a generic description.
- Tokens are two nullable columns on `DBProject`: `share_token` (with
  memories) and `share_token_no_memories` (`models/project_db.py:54-57`).
  `api/share.py:129-169` `_get_project_and_type(token)` returns
  `(project, token_type, project_id, owner_user_info_id)`, cached 60 s, 404
  when unknown.
- The public share API (`api/share.py`) never returns memory items for a
  `no_memories` token and 404s its photo routes; a memory's encrypted name
  is replaced by `None` with a flag (282-327). The trip name, dates, memory
  positions and photos are always readable by the server
  (`docs/ENCRYPTION.md:310-321`); encrypted activity tracks are absent from
  the share's geometry (`api/geo.py:758-762`).
- `src/tile_renderer.py` draws the share's track with Pillow on transparent
  tiles, without a basemap and without any external request, cached under
  `data/tiles/{token}/`; `get_or_build_features` (270) gives the features;
  `invalidate_tile_cache(token)` (356) clears the directory and is called on
  revoke (`api/project_shares.py:95-98, 225-228`); `refresh_tile_cache`
  (324) runs when the trip changes.
- The only server renderer with a basemap (`render_poster_preview`) needs a
  signed-in user and pays Mapbox for every render, with no tile cache.
- `RobotsHeaderMiddleware` marks `/share/...` `noindex, nofollow`
  (`tests/test_marketing_site.py:146`). The access log records the route
  template, never the token (`api/middleware.py:44-73`).
- Client: `/share/:token` reads `?memory=<public_id>`
  (`app_router.dart:411-421`); `AnonBanner`
  (`shared_project_screen.dart:604-667`) links to
  `/login?return_to=/share/<token>` and is shown to guests only (484-485).
- Privacy policy section 4 (`legal/privacy.html:287-295`) lists what a link
  shows.

## Decisions

1. **`/share/{token}` gets its own route, registered before the catch-all,
   that returns the shell with preview tags added to its `<head>`.** The
   route exists only when the web build exists (as the catch-all does). The
   shell's text is read from `web_client/index.html` (re-read when the
   file's modification time changes), its `<title>` and
   `<meta name="description">` are replaced and the tags are inserted
   before `</head>`. Everything else in the shell is byte-for-byte the
   file, so the app boots as today. The answer keeps `no-cache`. A shell
   in which `</head>` or `<title>` cannot be found is served unchanged
   (one WARNING per process), never a 500.
   Rules out: a separate HTML page that redirects to the app (bots that do
   not follow script redirects are the point; humans would pay a hop).
2. **An unknown or revoked token gets the unchanged shell**, status 200 as
   today; the client shows its own "not found". No tags are added, and the
   lookup is the cached `_get_project_and_type`.
3. **What the tags say** (every value HTML-escaped for an attribute):
   - `og:title` / `twitter:title` / `<title>`: the trip's name; when the
     name is empty, "A trip on TraxJourney";
   - `og:description`: "<start> – <end> · shared on TraxJourney" when the
     trip has dates, else "A trip shared on TraxJourney"; the owner's name
     is not in the preview (*orchestrator default, owner to confirm*: the
     screen shows "shared by <owner>", the preview does not need it);
   - `og:url`: origin + `/share/<token>` (plus `?memory=<id>` when it was
     used for the tags);
   - `og:type` `website`, `og:site_name`, `og:image` (absolute), with
     `og:image:width` 1200 and `og:image:height` 630, and
     `twitter:card` `summary_large_image`.
   Only the trip's name and dates, which the link already shows to anyone
   who opens it, are used. Nothing in the tags needs data the server cannot
   read; an encrypted trip gets the same tags as any other (its name and
   dates are readable), and the `#key=` fragment never reaches the server.
4. **A `?memory=<public_id>` link** changes the tags only when the token is
   the with-memories one, the memory belongs to the trip, and its name is
   not encrypted: then the title is "<memory name> · <trip name>". In every
   other case (a `no_memories` token, an unknown id, an encrypted name) the
   tags are the trip's. The image is the trip's in all cases
   (*orchestrator default, owner to confirm*: a memory's own photo as the
   preview image is left out — the card is predictable and never picks a
   photo the owner did not choose to lead with).
5. **The preview image is drawn by the server without a basemap**, at
   `GET, HEAD /api/share/{token}/preview.png`, 1200×630: the trip's track
   and connecting segments (the same features the share tiles draw, so an
   encrypted track is absent exactly as on the shared map) fitted with a
   margin on a plain branded background, the trip's name, its dates and the
   TraxJourney mark (`src/brand.py`). When the trip has no drawable
   geometry the card shows the name and dates alone. It uses the fonts the
   poster already vendors. No external request is made, so an anonymous
   fetch costs CPU only and never Mapbox money.
   Rules out: the poster preview renderer (needs a signed-in user, calls
   Mapbox on every miss with no cache, and would let anyone with a link
   spend the map budget).
   *Orchestrator default, owner to confirm: a card without a map
   background.*
6. **Memories are never on the card.** No memory pin, name or photo is
   drawn for either token type, so a "without memories" link cannot leak
   them through the preview and both links of a trip give the same picture.
7. **The card is cached on disk beside the share tiles**
   (`data/tiles/{token}/preview.png`) and follows their life:
   `invalidate_tile_cache` removes it on revoke, and whatever refreshes the
   tiles when the trip changes removes it too (rendered again on the next
   request). The route answers `Cache-Control: public, max-age=3600`. An
   unknown token is a 404 with no rendering work. Rendering runs under the
   token's existing lock so two simultaneous misses draw once.
8. **Neither the page nor the image records a share visit.** Link-preview
   robots fetch both; visits stay what the client reports through
   `/api/share/{token}` and `/meta`.
9. **Tokens stay out of logs:** both routes are declared with a path
   parameter, so the access log records the template. No new log line
   prints a token (a 6-character prefix at most, as `api/share.py:93-94`
   does today).
10. **`noindex` stays** on `/share/...` and on the image: a preview is for
    people who were sent the link, not for search engines.
11. **A guest sees a clear invitation.** `AnonBanner` keeps its log-in link
    and gains a filled button "Create your own trip" that goes to
    `/register`. It is shown to guests only, as the banner is today, on
    every platform. *Orchestrator default, owner to confirm: the wording.*
12. **Privacy policy section 4 gains one sentence** saying that an app in
    which the link is pasted fetches a preview — the trip's name, its dates
    and an outline of its route — and may keep its copy after the link is
    revoked; "Last updated" moves to the day of the change. *Owner to
    confirm the wording; it is legal text.*

## Review envelope

REVIEW.md defaults apply, with these additions:

- **Unauthenticated input reaches HTML.** The trip name and a memory name
  are user text placed in the shell's `<head>`; the token and the memory id
  come from the URL. Escaping them is inside the envelope and is a floor.
- **Anyone with a link, and any robot given it, can fetch the page and the
  image at will.** Cost per miss is one Pillow render; the cache bounds the
  rest. No new rate limit is added.
- **Third parties cache previews.** After a revoke, a chat app may keep
  showing the card it fetched. That is outside what the server controls and
  is what Decision 12's sentence tells the user.
- **Which robots read which tags** is outside what tests can prove; the
  owner checks one paste in two or three apps after deploy.
- **A server without a web build** serves no `/share/...` page today and
  still does not; the image route works regardless.
- The shell route adds one cached lookup per page load. SQLite only (E1).

## Boundaries crossed

- **API contract (F4), additive:** one new public route,
  `/api/share/{token}/preview.png`. No response of an existing route
  changes shape.
- **`/share/{token}` HTML:** same shell with extra head tags and a
  different `<title>`. Old and new clients boot from it identically; the
  mobile apps never load it.
- **Stored data:** one more cache file per shared trip under
  `data/tiles/{token}/`, removed with the directory. No schema change.
- **Legal text:** privacy policy section 4.

## Conventions

- Every value written into the shell goes through `html.escape(value,
  quote=True)`; nothing is interpolated into a URL without
  `urllib.parse.quote`.
- No memory data is read by the image renderer.
- The trip's name is used as the server holds it; if it is an encryption
  envelope (`is_encrypted_envelope`), it is treated as empty.

## Open decisions

- **O1 — card design** (Decision 5): colours and layout are the
  implementer's within the brand tokens; owner to look at one on
  validation.
- **O2 — owner's name in the preview** (Decision 3).
- **O3 — a memory's photo as the image of a `?memory=` link** (Decision 4).
- **O4 — wording** of the guest button and of the policy sentence
  (Decisions 11, 12).

## Execution units

### Wave 1

#### U1 — The preview image

- **Goal:** `GET /api/share/{token}/preview.png` returns a 1200×630 PNG
  card for a shared trip, drawn without any external request, cached with
  the share's tiles.
- **Scope:**
  - `src/share_preview.py` (new: the drawing, pure, from features, name and
    dates to PNG bytes);
  - `src/tile_renderer.py` (cache file beside the tiles: read, write under
    the token lock, removal wherever the token's tiles are cleared or
    refreshed);
  - `api/share.py` (the route);
  - `tests/test_share_preview.py` (new).
- **Context:**
  - Read Decisions 5–10 and Conventions.
  - `render_tile` and `get_or_create_tile` (`src/tile_renderer.py:120,
    307`) are the example for drawing features with Pillow and for the
    cached-or-build path; the tile route (`api/share.py:559-592`) is the
    example for a public PNG route.
  - `src/poster/` is where the vendored fonts are loaded and
    `src/brand.py` holds the mark.
  - `tests/test_access_log_privacy.py:230-287` is the example for asserting
    a token does not reach the log.
- **Do:**
  1. `share_preview.render_card(features, name, date_line) -> bytes`:
     fits the features' bounds into the card with a margin (Web Mercator,
     a single point or no geometry handled), draws segments and tracks,
     then the name (ellipsised to fit, at most two lines), the date line
     and the mark.
  2. Cache: `get_or_create_preview(token, build)` in `tile_renderer.py`
     using `_token_lock`; the file is removed by `invalidate_tile_cache`
     and by the refresh path.
  3. Route in `api/share.py`: `_get_project_and_type(token)` (404
     unknown), features from the same source the tile route uses for that
     token, name through the envelope rule, dates from the project; no
     visit recorded; headers per Decision 7; a plain `def` route so the
     render runs in the thread pool.
- **Acceptance:** `tests/test_share_preview.py`:
  - full and no-memories tokens of one trip: 200, `image/png`, 1200×630,
    `Cache-Control: public, max-age=3600`, and the two images are
    byte-identical;
  - a trip with memories and photos: the renderer is never given memory
    items (assert on what the route passes to `render_card`);
  - unknown token: 404 and `render_card` not called;
  - second request does not render again; after the share is revoked the
    file is gone and the route is 404; after the trip changes (the path
    that refreshes tiles) the next request renders again;
  - a trip with no geometry, with one point, with a very long name, with a
    name containing non-Latin text and emoji, and with an envelope as its
    name: each returns a valid PNG;
  - no share visit row is written by the route;
  - the response carries `X-Robots-Tag: noindex, nofollow`;
  - the access log line for the request does not contain the token;
  - no network: the test fails if any HTTP client is used during the
    render.
  Full pytest collection succeeds; `tests/test_share*.py` and the tile
  tests pass.

#### U2 — The share page's preview tags

- **Goal:** With a web build, `GET, HEAD /share/{token}` returns the shell
  with per-trip `og:`/`twitter:` tags and title for a valid token and the
  unchanged shell otherwise.
- **Scope:**
  - `src/web_pages/share_head.py` (new: pure functions — tags from a
    project, a token type and an optional memory id; injection into shell
    text);
  - `api/router.py` (the route, inside the web-build block, before the
    catch-all);
  - `tests/test_share_page_tags.py` (new).
- **Context:**
  - Read Decisions 1–4, 8–10 and Conventions.
  - `_shell_response()` and the `/` route (`api/router.py:735-766`) are the
    examples; `tests/test_marketing_site.py` `spa_client` (43-70) is the
    example for a router reloaded with a fake web build.
  - `api.share._get_project_and_type` is the lookup (import it inside the
    handler, as `api/projects.py:635` does);
    `site.public_origin()` gives the origin;
    `_strip_encrypted_memory_fields` (`api/share.py:282-327`) shows how an
    encrypted memory name is recognised.
  - The image URL is `/api/share/<token>/preview.png` (U1); this unit does
    not need the route to exist.
- **Do:**
  1. `share_head.build_tags(project, token, token_type, memory_public_id,
     origin) -> ShareHead(title, description, url, image)` per Decisions 3
     and 4.
  2. `share_head.inject(shell_text, head) -> str` per Decision 1 (replace
     the first `<title>…</title>` and the `<meta name="description" …>`,
     insert the tags before the first `</head>`; return the input
     unchanged when either anchor is missing).
  3. Route `/share/{token}`: shell text cached by modification time;
     lookup; on 404 from the lookup, `_shell_response()`; otherwise an
     `HTMLResponse` with `no-cache`. Trailing paths (`/share/<token>/x`)
     keep falling to the catch-all.
- **Acceptance:** `tests/test_share_page_tags.py` (fake web build whose
  `index.html` has a title, a description and a `</head>`):
  - plain share: title is the trip name, `og:title`, `og:description` with
    the dates, `og:url`, absolute `og:image` ending
    `/api/share/<token>/preview.png`, width, height, `twitter:card`; the
    rest of the body equals the file's;
  - share without memories with `?memory=<id of a real memory>`: tags are
    the trip's, the memory's name is nowhere in the response;
  - with-memories token and `?memory=`: plain name → title carries it;
    encrypted name, unknown id, a memory of another trip → trip's tags;
  - encrypted account's trip: tags present, built from name and dates;
  - unknown token: body byte-identical to `index.html`, status 200;
  - a trip named `"><script>alert(1)</script>` and a memory named the
    same: the response contains no unescaped `<script>` from them and the
    attribute is closed correctly (parse the head with `html.parser` and
    compare the attribute value to the name);
  - a shell without `</head>`: served unchanged;
  - HEAD answers; `Cache-Control` is `no-cache`; `X-Robots-Tag` is
    `noindex, nofollow` with both site settings on;
  - no share visit row is written;
  - the access log line does not contain the token;
  - without a web build `/share/<token>` is a 404, as before.
  `tests/test_marketing_site.py`, `tests/test_static_file_serving.py` and
  `tests/test_access_log_privacy.py` pass. Full pytest collection succeeds.

#### U3 — The guest prompt

- **Goal:** A guest on a shared trip sees a "Create your own trip" button
  that leads to sign-up.
- **Scope:** `flutter_client/lib/src/shared/shared_project_screen.dart`
  (`AnonBanner` only), its widget test under `flutter_client/test/shared/`
  (existing file extended or a new one beside it).
- **Context:** Read Decision 11. The banner's existing log-in link
  (`shared_project_screen.dart:604-667`) is the example for navigation;
  `design_tokens.dart` for colours and spacing; a `FilledButton`, sized so
  the banner still fits a 320-pixel-wide screen without overflow.
- **Do:** add the button; keep the log-in link and its `return_to`.
- **Acceptance:** widget tests: a guest sees the button and tapping it goes
  to `/register`; a signed-in viewer sees neither banner nor button; at 320
  logical pixels wide there is no overflow; the log-in link still goes to
  `/login?return_to=/share/<token>`. `flutter analyze` clean; full
  `flutter test` passes.

### Wave 2

#### U4 — Documents and the privacy policy

- **Goal:** The documents describe the preview, and section 4 of the
  privacy policy says what a pasted link reveals.
- **Scope:** `legal/privacy.html` (section 4 and "Last updated"),
  `docs/LAUNCH_QA.md` (new rows), the document that describes share links
  for operators or developers if one exists (`docs/` — find it; otherwise
  none), `tests/test_legal_pages.py` only if it pins the date.
- **Context:** Read Decision 12 and the code U1 and U2 built — describe
  what it does, not what this plan says. Section 4's existing paragraph is
  the voice to keep.
- **Do:** the sentence of Decision 12; launch rows: paste a link in two
  chat apps and see name, dates and card; a "without memories" link shows
  the same card; a revoked link's image is a 404; a guest sees the button
  and it reaches sign-up, on web, Android and iOS.
- **Acceptance:** `tests/test_legal_pages.py`, `tests/test_docs_layout.py`,
  `tests/test_text_files_are_utf8.py`, `tests/test_no_legacy_brand.py`
  pass; files keep their line endings.

## Definition of done

- Fetching a share URL without JavaScript returns per-trip preview tags and
  an image URL that answers with a PNG.
- Tests cover a plain share, a share without memories, an encrypted share
  and an unknown token.
- No memory content can reach a preview of a "without memories" link, and
  none reaches the image at all.
- User text in the tags is escaped.
- Tokens are not logged; no visit is counted for a preview fetch.
- A guest is offered sign-up on the shared trip screen.
- Privacy policy section 4 describes the preview.
