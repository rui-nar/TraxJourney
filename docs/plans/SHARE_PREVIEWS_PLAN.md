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
  revoke (`api/project_shares.py:95-98, 225-228`) — before the revoke is
  committed, so a request in between can cache the dead token again for
  60 s — and by nothing when a trip is deleted (`api/projects.py:1137-1173`).
  `refresh_tile_cache` (324) runs when activities, items or segments
  change, never on a rename or a date change, and with a Redis worker it
  runs in the worker process: the API process's `_feature_cache` (no
  expiry) is not told. `_do_prerender` holds the token's lock while it
  draws every tile up to zoom 14.
- `_get_meta_project_and_type` (`api/share.py:172-223`) is the light
  lookup (name, dates, items without geometry); `_get_project_and_type`
  loads every polyline.
- `DBProject.trip_start` / `trip_end` are optional strings stored as sent:
  no start means "infer from activities", no end means "still going"
  (`models/project_db.py:58-61`).
- The server vendors DejaVu Sans and Noto Color Emoji only
  (`assets/fonts/`, `src/poster/typography.py:48-78`): no CJK, Thai or
  Arabic glyphs.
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
   (one WARNING per process), and so is any request for which building the
   tags raises: the page never answers 500 because of the preview. The
   replacement is done by slicing the text at the anchors, never with a
   regular-expression replacement string, so a backslash in a name is just
   a character (R1-7). The handler is a plain `def` (thread pool) and uses
   the light lookup `_get_meta_project_and_type` (R1-5).
   Rules out: a separate HTML page that redirects to the app (bots that do
   not follow script redirects are the point; humans would pay a hop).
2. **An unknown or revoked token gets the unchanged shell**, status 200 as
   today; the client shows its own "not found". No tags are added.
3. **What the tags say** (every value HTML-escaped for an attribute):
   - `og:title` / `twitter:title` / `<title>`: the trip's name; when the
     name is empty, "A trip on TraxJourney";
   - `og:description`: "<date line> · shared on TraxJourney" when there is
     a date line, else "A trip shared on TraxJourney". **The date line**
     (one function, used by the tags and by the card) is built from the
     trip's declared dates only: both parse as ISO dates → "3 Mar 2026 –
     18 Mar 2026"; only the start parses → "From 3 Mar 2026"; anything else
     (no start, a string that does not parse) → no date line. Dates are
     never inferred from activities (R1-6); the owner's name
     is not in the preview (*orchestrator default, owner to confirm*: the
     screen shows "shared by <owner>", the preview does not need it);
   - `og:url`: origin + `/share/<token>` (plus `?memory=<id>` when it was
     used for the tags);
   - `og:type` `website`, `og:site_name`, `og:image` (absolute, ending
     `preview.png?v=<12 hex>` where the value is a hash of the title, the
     date line and the trip's `lock_version` — Decision 7a — so an app that
     caches by address fetches the card again after a rename or an edit),
     with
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
   poster already vendors; when the name has a character those fonts
   cannot draw (the font's character map is asked, emoji through the emoji
   font), the name is left off the card and the card shows the dates and
   the mark — the page's `og:title` still carries the name (R1-8). Coverage
   is asked the way the poster asks it (`covers()` and `split_runs` in
   `src/poster/typography.py:356-391, 462-491`), with the same exemption
   for presentation marks (variation selectors, the zero-width joiner), so
   "Iceland ❄️" keeps its name (R2-2).
   *Orchestrator default, owner to confirm: no CJK font is shipped for
   this.* No external request is made, so an anonymous
   fetch costs CPU only and never Mapbox money.
   Rules out: the poster preview renderer (needs a signed-in user, calls
   Mapbox on every miss with no cache, and would let anyone with a link
   spend the map budget).
   *Orchestrator default, owner to confirm: a card without a map
   background.*
6. **Memories are never on the card.** No memory pin, name or photo is
   drawn for either token type, so a "without memories" link cannot leak
   them through the preview and both links of a trip give the same picture.
7. **The card is never written to disk.** The route draws it from the
   share's cached data and keeps the result in a small in-process cache
   (the 64 most recently used cards) keyed by a hash of a renderer version
   constant, the name as drawn, the date line and the features. Nothing is
   stored under `data/tiles/`, so there is no file to go stale, to outlive
   a revoked link or a deleted trip, or to race with the tile refresh
   (R1-9, R2-3 to R2-6); a new design reaches every card by bumping the
   constant, and a restart empties the cache. Everything the route needs — name, dates, `lock_version` and geometry —
   comes from one result of `_get_project_and_type` (cached 60 s per
   token). The features are built from that trip directly (not through
   `get_or_build_features`) and only when needed: the route remembers, per
   token, the cached trip object it last saw together with the card key
   computed from it, and while the lookup returns that same object it
   serves the card without building or hashing anything (R3-1). A new
   object (after an eviction or the 60 s) costs one feature build and one
   hash, and a render only if the key is new. The card has its own lock per token and never
   takes the tiles' lock (R1-4). An unknown token is a 404 with no
   rendering work. If drawing fails the route answers 404 with one WARNING
   (no token), never a 500.
7a. **The page and the image agree on the version, and edits reach both at
   once.**
   - `v` (Decision 3) is computed by one function, `preview_version`, from
     the trip's name as stored (an envelope counts as empty — never the
     page's `og:title`, which can carry a memory's name or the fallback
     text), the date line and `lock_version`. The page takes them from the
     light lookup and the image from the full one; the light lookup
     answers from the full one's cache when it is warm, so a card is never
     older than the `v` it is served under (R3-3). When the request's `v`
     equals it the answer is `Cache-Control: public, max-age=3600`;
     otherwise (no `v`, or one from an older page) it is `no-cache`, so a
     card is only ever kept under the address that describes it.
   - `update_project` evicts the share caches after every committed change
     to a shared trip, not only a rename (a date change left the old dates
     in the 60 s caches).
   - `queue_share_tiles_refresh` evicts the API process's share caches for
     the trip's tokens before it queues the refresh, so an edit shows on
     the next request even when the refresh itself runs in a worker
     (R1-2, R2-1). This also ends the up-to-60 s lag of the shared map
     after an edit.
   - In both revoke handlers the calls to `invalidate_tile_cache` and
     `invalidate_share_cache` move to after the commit that removes the
     token, so no request can re-cache a revoked link (R1-3 — this closes
     the same window for every existing share route).
   What remains is the staleness every share route has, up to 60 s, for
   changes that do not pass through the two functions above: the Strava
   enrichment task, the activity refresh job, the route-resolve job and
   the encrypted-field write change geometry and call only
   `bust_geo_cache` (`api/activities.py:389-401, 1527, 2453-2460`,
   `api/segments.py:301-336`), and so does any change made in another
   process (R3-4). They are left as they are here; that they never refresh
   the share's tiles either is raised as its own issue. A chat app may keep
   a card fetched in that window; Decision 12's sentence covers it.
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
    and an outline of its route — (for a link to one memory, that memory's name too) — and may keep its
    copy after the link is revoked or the trip is renamed; "Last updated" moves to the day of the change. *Owner to
    confirm the wording; it is legal text.*

## Review envelope

REVIEW.md defaults apply, with these additions:

- **Unauthenticated input reaches HTML.** The trip name and a memory name
  are user text placed in the shell's `<head>`; the token and the memory id
  come from the URL. Escaping them is inside the envelope and is a floor.
- **Anyone with a link, and any robot given it, can fetch the page and the
  image at will.** The page costs the light lookup. The image costs the
  share's cached geometry load (60 s) and, on a miss of the in-process card
  cache, one Pillow render; it never starts the tile pre-render and writes
  nothing to disk. No new rate limit is added.
- **A Redis worker refreshing tiles in another process** is inside the
  envelope; the card does not depend on that refresh (Decisions 7, 7a).
- **Several API processes** each keep their own card cache and 60 s
  caches; the residual staleness of Decision 7a applies per process.
- **`FRONTEND_ORIGIN` unset or wrong** gives preview addresses nobody can
  reach, as it gives a wrong canonical on the marketing pages. That is the
  operator's configuration and outside the envelope; U4 documents it.
- **Third parties cache previews.** After a revoke or a rename, a chat app
  may keep showing the card it fetched. That is outside what the server controls and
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
- **Stored data:** none. No schema change, no new file.
- **Existing behaviour changed on purpose** (Decision 7a): the order of
  commit and cache eviction in the two revoke handlers; `update_project`
  evicts the share caches on every change; `queue_share_tiles_refresh`
  evicts them in the API process at once.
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
  card for a shared trip, drawn without any external request, never stale
  under the address the page gives it; a revoked link cannot be re-cached.
- **Scope:**
  - `src/share_preview.py` (new: `date_line`, `drawable_name`,
    `preview_version`, the drawing, the in-process card cache);
  - `api/share.py` (the route);
  - `api/project_shares.py` (the two revoke handlers: evictions after the
    commit);
  - `api/projects.py` (`update_project`: evict the share caches on every
    change of a shared trip);
  - `api/project_shared.py` (`queue_share_tiles_refresh`: evict the share
    caches in-process before queueing);
  - `tests/test_share_preview.py` (new); existing share, revoke and
    project-update tests only where the moved or added evictions change an
    assertion.
- **Context:**
  - Read Decisions 3 (the date line, `v`), 5–10 and Conventions.
  - `render_tile` (`src/tile_renderer.py:120`) is the example for drawing
    features with Pillow; `_build_features` in `api/share.py` (used at
    `api/project_shared.py:220`) builds a trip's features and is called
    directly on the result of `_get_project_and_type`;
    `invalidate_share_cache` (72-82) is the eviction; the tile route (559-592)
    is the example for a public PNG route.
  - `src/poster/typography.py`: font loading (48-78), `covers()` (356-391),
    `split_runs` / `strip_unsupported` (462-491) and their rule for
    presentation marks; `src/brand.py` holds the mark.
  - `tests/test_access_log_privacy.py:230-287` is the example for asserting
    a token does not reach the log.
  - Font coverage can differ between Pillow builds: run the tests in the
    Linux test container, which is what CI uses.
- **Do:**
  1. `share_preview.date_line(trip_start, trip_end) -> str | None` per
     Decision 3; `drawable_name(name) -> str | None` (empty, an envelope,
     or a character the fonts cannot draw → `None`; presentation marks do
     not count); `preview_version(name, date_line, lock_version) -> str`
     (12 hex; `name` is the trip's stored name, an envelope as empty).
  2. `share_preview.render_card(features, name, date_line) -> bytes`:
     fits the features' bounds into the card with a margin (Web Mercator;
     no geometry and a single point handled), draws segments and tracks,
     then the name when there is one (ellipsised, at most two lines), the
     date line and the mark. `RENDER_VERSION` is a constant in the module.
  3. `share_preview.card_for(token, trip_obj, build_features, name,
     date_line) -> bytes`: the in-process cache of Decision 7 (64 entries,
     least recently used dropped); per token, a reference to the last trip
     object seen and its card key, so the same object never builds or
     hashes again; its own per-token lock.
  4. Route in `api/share.py`, a plain `def`: `_get_project_and_type` (404
     unknown) for name, dates, `lock_version` and geometry (if its result
     does not carry `lock_version`, add it to what the lookups cache);
     features built from it only on a miss, memory items never passed on; headers per Decision 7a;
     no visit recorded; a drawing failure → 404 and one WARNING.
  5. Decision 7a's three eviction changes.
- **Acceptance:** `tests/test_share_preview.py`:
  - full and no-memories tokens of one trip: 200, `image/png`, 1200×630,
    byte-identical images;
  - with the page's current `v`: `Cache-Control: public, max-age=3600`;
    with no `v` and with another value: `no-cache`;
  - a trip with memories and photos: `render_card` is never given a memory
    item;
  - unknown token: 404 and `render_card` not called;
  - a second request does not render again and does not build features
    again (count the calls); after the trip is renamed,
    after only its dates change, and after an activity is added — each
    through the API, with no cache cleared by the test and no tile refresh
    awaited — the next request renders again and `preview_version` has
    changed; the activity case runs with `src.jobs.queue.enqueue` replaced
    by a stub that records the call and runs nothing (the broker case),
    and asserts the share caches were evicted before the enqueue (R3-2);
  - a 65th distinct card drops the oldest; changing `RENDER_VERSION`
    (monkeypatch) renders again;
  - no file is created under the tiles directory by any request to the
    route; the card is served while another thread holds
    `_token_lock(token)`; requesting the card does not submit a tile
    pre-render;
  - revoke, both handlers: the evictions run after the commit (assert the
    order), and afterwards the route is 404;
  - `date_line`: both dates, start only, end only, neither, and a string
    that is not a date;
  - `drawable_name`: "Iceland ❄️" and "Japan ✈️ 2026" are kept; a name in
    Japanese, an envelope and an empty name give `None`;
  - a trip with no geometry, with one point, with a very long name and
    with a backslash in its name: each returns a valid PNG; `render_card`
    made to raise → 404, not 500;
  - no share visit row is written; the response carries `X-Robots-Tag:
    noindex, nofollow`; the access log line does not contain the token;
  - no network: the test fails if any HTTP client is used during the
    render.
  Full pytest collection succeeds; `tests/test_share*.py`, the tile tests,
  the project-share tests and the project-update tests pass.

### Wave 2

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
  - `api.share._get_meta_project_and_type` is the lookup (import it inside
    the handler, as `api/projects.py:635` does); `share_preview.date_line`
    and `share_preview.preview_version` (U1) give the date line and `v`
    (`preview_version` takes the trip's stored name, not the title);
    `site.public_origin()` gives the origin;
    `_strip_encrypted_memory_fields` (`api/share.py:282-327`) shows how an
    encrypted memory name is recognised.
  - The image URL is `/api/share/<token>/preview.png?v=<12 hex>` (Decision
    3); `lock_version` is on `DBProject`.
- **Do:**
  1. `share_head.build_tags(project, token, token_type, memory_public_id,
     origin) -> ShareHead(title, description, url, image)` per Decisions 3
     and 4.
  2. `share_head.inject(shell_text, head) -> str` per Decision 1 (replace
     the first `<title>…</title>` and the `<meta name="description" …>`,
     insert the tags before the first `</head>`, by slicing; return the input
     unchanged when either anchor is missing).
  3. Route `/share/{token}`, a plain `def`: shell text cached by
     modification time; lookup; on 404 from the lookup, or on any exception
     while building the tags (one WARNING without the token),
     `_shell_response()`; otherwise an `HTMLResponse` with `no-cache`. Trailing paths (`/share/<token>/x`)
     keep falling to the catch-all.
- **Acceptance:** `tests/test_share_page_tags.py` (fake web build whose
  `index.html` has a title, a description and a `</head>`):
  - plain share: title is the trip name, `og:title`, `og:description` with
    the dates, `og:url`, absolute `og:image` whose path is
    `/api/share/<token>/preview.png` with a `v` value that changes when
    the trip is renamed and when `lock_version` advances, width, height,
    `twitter:card`; the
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
  - a trip named `Alps \d1 \1 \g<0>`: the title is that name, character
    for character;
  - dates: a trip with a start and no end, with neither, and with a stored
    string that is not a date: each answers 200 with the description
    Decision 3 gives;
  - tag building made to raise (monkeypatch): the unchanged shell, 200;
  - the handler uses the light lookup (the heavy one is not called);
  - the `og:image` address the page emits, requested as it is, answers
    `Cache-Control: public, max-age=3600` — for a plain link, for a
    `?memory=` link whose title carries the memory's name, and for a trip
    with an empty name (R3-3; this needs U1's route, which wave 1
    delivered);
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

### Wave 3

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
- **Do:** the sentence of Decision 12; a note for operators that the
  preview addresses are built from `FRONTEND_ORIGIN`; launch rows: paste a link in two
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
