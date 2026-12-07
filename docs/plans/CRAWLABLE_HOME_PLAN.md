# Crawlable home page, robots.txt and sitemap — Plan for #710

Written during the silent run the owner asked for on 2026-12-07. Choices marked
**(orchestrator default, owner to confirm)** were taken without asking and are
listed again under Open decisions.

## Problem

A search engine, a link-preview bot or anyone without JavaScript gets nothing
from traxjourney.com:

- `/` is the Flutter shell. The landing page is drawn on a canvas by
  `flutter_client/lib/src/auth/welcome_screen.dart`; the HTML holds a title,
  one short description and a splash sentence.
- `/robots.txt` and `/sitemap.xml` do not exist. They fall through to the
  catch-all and answer 200 with the shell.
- Any unknown path answers 200 with the shell (a soft 404 duplicating the home
  page).
- Nothing tells crawlers to stay away from `val.traxjourney.com`.
- The landing copy is written for self-hosters and Strava users. The owner's
  marketing decisions of 2026-12-07 are: the goal is paying subscribers on the
  hosted service, and the audience is the traveller who keeps a trip journal.

Confirmed on the live site on 2026-12-07: only `/privacy` and `/terms` return
readable HTML.

## Current state

- `api/router.py`: no route for `/`. The catch-all `/{full_path:spa_path}`
  (683–701) is registered only when `web_client/` exists; it serves a real
  file when the path is one, else `index.html` with `Cache-Control: no-cache`.
  It is a plain `@app.get`.
- `/privacy`, `/terms`, `/delete-account` are static files in `legal/`, served
  by `_legal_page` routes (572–607) registered before the catch-all, GET and
  HEAD, guarded by `tests/test_legal_pages.py`. Each file carries its own
  inline `<style>`; a self-hosted server replaces them by mounting a folder.
- `src/web_pages/render.py` is a Jinja environment (autoescape for
  `.html.jinja2`, `app_name` global) used by one page, the Strava return
  confirmation, which is served with its own Content-Security-Policy
  (`api/strava.py:352–358`). There is no shared layout.
- No global security headers exist; the legal pages and the shell have no CSP.
- The web client keeps its session in `localStorage` under
  `flutter.traxjourney_jwt` (`auth_service.dart:9`, shared_preferences' default
  prefix). The server never sees it: the token travels as a bearer header.
- Flutter routing (`app_router.dart`): `/` shows `WelcomeScreen` on web when
  logged out and redirects to `rootRedirectTarget` (the last opened trip, else
  `/projects`) when logged in. A logged-out visit to a protected route goes to
  `/`.
- `tests/test_static_file_serving.py:303–310` asserts that `/` returns the
  shell; `flutter_client/test/core/app_router_redirect_test.dart:237` asserts
  that `/` on web shows the marketing screen.
- Deployment identity: `FRONTEND_ORIGIN` is the public origin, read in several
  modules with no shared helper. `TRAXJOURNEY_ENV` is read only by Alloy. Prod
  and validation both have billing on, so nothing in Python tells them apart.
- `GET /api/billing/plans` is public; `plans.catalogue()` is its source.
- Brand: `src/brand.py` (`APP_NAME`, `REPO_URL`); the mark is `assets/mark.svg`
  and is inlined in `flutter_client/web/index.html:162–197`. Inter ships with
  the web build at `/assets/assets/fonts/Inter-*.ttf`. There are no product
  screenshots in the repository.
- `/docs`, `/redoc`, `/openapi.json` and `/scalar` are public.

## Decisions

1. **Marketing pages are server-rendered HTML from FastAPI,** through the
   existing Jinja environment in `src/web_pages/`, with one base layout that
   every later page extends (#711 adds two). *Rules out:* files in
   `flutter_client/web/` (no clean URLs, content tied to the Flutter build) and
   a separate site behind Caddy (config outside git and tests, a second deploy
   path).

2. **Two settings, both off by default.**
   - `MARKETING_SITE` — serve the marketing pages. Off on a self-hosted
     server, which keeps today's behaviour exactly.
   - `SITE_INDEXABLE` — let search engines index this host. Off everywhere
     except production.
   Production sets both; validation sets only `MARKETING_SITE`, so the pages
   can be checked there without being indexed. *Rules out:* inferring either
   from `billing_enabled()` (validation has billing on) or from the host name
   (a guess the server config already knows the answer to).

3. **`/` when `MARKETING_SITE` is on is the HTML home page; otherwise it is
   what it is today.** The route is registered before the catch-all and falls
   back to the shell (or 404 with no web build) when the setting is off, so a
   server that does not opt in cannot tell the difference.

4. **A signed-in visitor at `/` goes to the app, decided in the browser.** The
   home page's `<head>` carries one small inline script: if `localStorage`
   holds `flutter.traxjourney_jwt`, `location.replace('/start')`. It runs before
   the body is painted. The server cannot decide this (the session is not a
   cookie). A stale token costs one hop: `/start` sends a signed-out visitor to
   `/login`. *Rules out:* a session cookie just for routing (a new security
   surface for a redirect).

5. **`/start` is a new Flutter route** that does what `/` does for a signed-in
   user (`rootRedirectTarget`) and sends a signed-out one to `/login`. The
   name is free: `/app` is the trip editor (`app_router.dart:269`) and must
   not be touched (R1-1). The web manifest's `start_url` becomes `start`, so
   an installed web app opens in the app and not on the marketing page. The
   Flutter `/` route and `WelcomeScreen` are untouched: self-hosted servers
   still land on them. On a marketing-enabled server they are reached only by
   an in-app `go('/')` while signed out, which is rare; retiring
   `WelcomeScreen` is an open decision, not part of this change.

6. **Only the marketing and legal pages are ever indexable; everything else
   says noindex.** One middleware sets `X-Robots-Tag: noindex, nofollow` on
   every response, with one exception: when `SITE_INDEXABLE` is on, the
   paths `site.indexable_paths()` returns are left without the header —
   `/privacy` and `/terms`, the marketing pages when `MARKETING_SITE` is on,
   and the two images those pages show a search engine (`/favicon.png` and
   `/icons/Icon-512.png`). The
   app shell, the JSON API, files of the web build, `/docs`, `/redoc`,
   `/scalar`, `/openapi.json`, `/.well-known/*`, `/delete-account`,
   robots.txt and the sitemap itself are all noindex on every server. This
   also disposes of the soft-404 problem: an unknown path answers the shell,
   which is not indexed.

7. **robots.txt forbids nothing.** A crawler that is forbidden to fetch a URL
   never reads that URL's `noindex` and may still list the bare address when
   someone links to it. Share links (`/share/<token>`), invitations
   (`/join/<token>`) and the direct addresses of videos and shared photos
   under `/api/` carry a token in the path, and users post them in public on
   purpose; a `Disallow` would be what lets such an address into search
   results (R1-2, R2-1). So `/robots.txt` is always served, allows
   everything, and names the sitemap when the sitemap is served
   (Decision 8). Indexing is decided by Decision 6's header alone.
   A server that sets nothing is therefore not indexed at all — a private
   instance should not be in a search engine by accident. Setting
   `SITE_INDEXABLE` without `MARKETING_SITE` makes only `/privacy` and
   `/terms` indexable and serves no sitemap; the server logs a WARNING at
   startup saying so (guard for R1-4).
   **(not indexed by default: orchestrator default, owner to confirm)**

8. **`/sitemap.xml` lists the public pages** from one registry in code
   (`src/web_pages/site.py`): `/`, `/privacy`, `/terms`, and whatever later
   pages register. It is served only when both settings are on, 404
   otherwise. URLs are absolute, built from `FRONTEND_ORIGIN`.

9. **The pages carry a Content-Security-Policy:**
   `default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:;
   font-src 'self'; script-src 'sha256-<hash of the redirect script>';
   base-uri 'none'; form-action 'none'; frame-ancestors 'none'`. The hash is
   computed from the script text at import, so the two cannot drift. No other
   script, no third-party request, no cookie: the privacy policy's "no
   cookies" and "no analytics" stay true.

10. **Content is written for the traveller, and every claim is one the code
    backs.** The copy is in U2. Prices come from `plans.catalogue()` and the
    trial line from `grants.trial_config()` (#718) at render time, so the page
    cannot promise a price or a trial the server does not give. With billing
    off, or no trial configured, those lines are left out.

11. **English only,** like the app's e-mails and the legal pages.
    **(orchestrator default, owner to confirm)**

12. **No product screenshots in this change.** None exist in the repository
    and they cannot be produced unattended. The hero uses the mark and an
    inline SVG route illustration; the layout has a marked place for
    screenshots the owner adds later.

13. **`/docs`, `/redoc`, `/scalar` and `/openapi.json` stay public** and are
    marked noindex. Closing them is a separate question.

## Review envelope

REVIEW.md defaults apply, with these additions:

- **New public surface:** `/`, `/robots.txt`, `/sitemap.xml`. They take no
  input beyond the request path and render no user data. The only dynamic
  values are server configuration (E3): prices, plan names, the trial length,
  the public origin.
- **The redirect script trusts `localStorage` only to choose between two of
  our own paths.** It never reads the token's value into the page or sends it
  anywhere.
- **Search-engine behaviour is outside what tests can prove.** "Indexed
  correctly" is checked by the owner in Search Console after deploy; findings
  that need a crawler's undocumented behaviour are outside the envelope.
- **No service worker caches `/`.** Flutter 3.50.1 generates a service
  worker that only unregisters itself (checked in the SDK's template), so a
  browser always asks the server for `/`. A browser still holding a caching
  worker from a build older than that upgrade shows the app's own `/`
  handling, as today, until the worker updates. Offline launch of the web
  app is not something the app offers and is outside the envelope.

## Boundaries crossed

- **API contract:** none of the JSON API changes. Three new non-API routes.
  `/` changes only on servers that set `MARKETING_SITE`.
- **Behaviour change for every server:** `/robots.txt` now exists, and every
  response carries `X-Robots-Tag: noindex, nofollow` except the marketing
  and legal pages of a server that sets `SITE_INDEXABLE`.
- **Schema, stored data, export formats:** none.
- **Clients (E5):** `/start` is new in the client; a server-rendered link to
  `/start` reaching an older web bundle is not possible (web and server ship in
  one image). Mobile apps never load `/`.

## Conventions

- Every new environment variable is added to `.env.example` in the unit that
  reads it (`tests/test_env_example.py`).
- Templates end in `.html.jinja2` (autoescape) and extend the base layout.
- No external request from any page: no CDN, no web font host, no analytics.
- Commits that change what a user sees carry a `Release-Note:` trailer in
  English.

## Open decisions

| # | Decision | Default taken | Affects | Decide by |
|---|---|---|---|---|
| O1 | A server that does not opt in is not indexed at all (noindex on every response) | Yes | Decision 7 | Before deploy |
| O2 | Retire the Flutter `WelcomeScreen` on the web | Kept | Decision 5 | After launch |
| O3 | Product screenshots for the home page | None; a marked slot | U2 | Before the soft launch (owner supplies) |
| O4 | A French version | English only | U2 | After launch |
| O5 | The copy itself (headline, plan names "Tier 1–3" as shown by the server) | Drafted in U2 | U2 | Before launch |
| O6 | Public API docs | Left public, marked noindex | Decision 13 | Any time |

## Execution units

### Wave 1

#### U1 — Site plumbing: settings, layout, `/`, robots.txt, sitemap.xml

- **Goal:** A marketing-enabled server answers `/`, `/robots.txt` and
  `/sitemap.xml` with correct, crawlable responses. A server that sets
  nothing serves the same content as before on every existing URL; what
  changes for it is that `/robots.txt` exists and every response carries a
  noindex header.
- **Scope:**
  - `src/web_pages/site.py` (new);
  - `src/web_pages/render.py`;
  - `src/web_pages/templates/site_base.html.jinja2` (new),
    `home.html.jinja2` (new, placeholder body only);
  - `api/router.py` (new routes before the catch-all, the catch-all's shell
    response, one middleware, one log line in `lifespan`);
  - `.env.example`;
  - `tests/test_marketing_site.py` (new);
  - `tests/test_static_file_serving.py`, `tests/test_legal_pages.py` and
    other existing tests, only where they assert a response's exact set of
    headers and the new robots header breaks them.
- **Context:**
  - Read Decisions 1–3, 6–9.
  - `_legal_page` and its three routes (`api/router.py:572–607`) are the
    example for a GET+HEAD page route placed before the catch-all;
    `tests/test_legal_pages.py` (`plain_client`, `spa_client`) is the example
    for testing both with and without a web build.
  - `_CONFIRM_PAGE_HEADERS` and `_app_return_page` (`api/strava.py:352–371`)
    are the example for a rendered page with a CSP.
  - `billing_enabled()` (`src/billing/entitlements.py:45`) is the example for
    a boolean setting read per call.
- **Do:**
  1. `src/web_pages/site.py`:
     - `marketing_enabled()` and `indexable()`: `MARKETING_SITE` /
       `SITE_INDEXABLE` in (`1`, `true`, `yes`, `on`), read per call;
     - `public_origin()`: `FRONTEND_ORIGIN` without a trailing slash, default
       `http://localhost:5500`;
     - `sitemap_served()`: both settings on;
     - `indexable_paths() -> frozenset[str]`: `/privacy`, `/terms`,
       `/favicon.png` and `/icons/Icon-512.png`, plus the registry's pages
       when `marketing_enabled()`;
     - `PAGES`: an ordered registry of `(path, changefreq)` for the marketing
       pages, starting with `/`; `sitemap_paths()` returns the registry plus
       `/privacy` and `/terms`;
     - `robots_txt() -> str` and `sitemap_xml() -> str` per Decisions 7 and 8;
     - `REDIRECT_SCRIPT` (the exact script text of Decision 4) and
       `page_headers() -> dict`: `Cache-Control: no-cache` and the CSP of
       Decision 9 with the script's sha256 (base64) computed at import (the
       robots header is the middleware's business, not the page's).
  2. `site_base.html.jinja2`: `<!doctype html>`, `lang="en"`, charset,
     viewport, `color-scheme`, blocks `title`, `description`, `head_extra`,
     `content`; canonical and `og:url` from `public_origin()` + the page path;
     `og:title`, `og:description`, `og:type`, `og:site_name`, `og:image`
     (`/icons/Icon-512.png`), `twitter:card` `summary`; `<link rel="icon" type="image/png"
     href="/favicon.png">` (the web build ships no `favicon.ico`, R1-5); a
     header (wordmark
     linking `/`, nav: Privacy, Terms, Source code, "Sign in" → `/login`,
     "Start free" → `/register`) and a footer shaped like the legal pages'.
     One `{% block style %}` with a minimal inline `<style>`; U2 owns the
     design.
  3. `home.html.jinja2`: extends the base; the redirect script in
     `head_extra`; a placeholder `<h1>` and one paragraph (U2 replaces the
     body).
  4. `render.py`: `render_home() -> str` (passes `origin`, `path="/"`,
     `redirect_script`). Keep `render_strava_return_confirm` untouched.
  5. `api/router.py`, before the catch-all:
     - `GET, HEAD /robots.txt` → `text/plain; charset=utf-8`, no-cache;
     - `GET, HEAD /sitemap.xml` → `application/xml` when `sitemap_served()`,
       else 404;
     - `GET, HEAD /` → the home page with `page_headers()` when
       `marketing_enabled()`; otherwise exactly today's answer: the shell
       with no-cache when the web build exists, 404 when it does not. Share
       one helper with the catch-all for "the shell response".
     - One HTTP middleware implements Decision 6: it sets
       `X-Robots-Tag: noindex, nofollow` on every response, except when
       `indexable()` and the request path is in `site.indexable_paths()`.
       It is the only place the header is set; no handler sets it.
     - In `lifespan`, log one WARNING when `indexable()` and not
       `marketing_enabled()`: "SITE_INDEXABLE is set without MARKETING_SITE:
       only the legal pages are indexable and no sitemap is served".
  6. `.env.example`: `MARKETING_SITE` and `SITE_INDEXABLE`, with a comment
     saying what each does and that a self-hosted server leaves both unset.
- **Acceptance:** `tests/test_marketing_site.py`, each case with and without
  a web build where that matters:
  - defaults: `/` is the shell (web build) or 404 (none); robots.txt
    disallows nothing and names no sitemap; sitemap is 404; the legal pages,
    the shell, a JSON API response, a real file and `/docs` all carry
    `noindex, nofollow`;
  - `MARKETING_SITE=1` only: `/` is HTML containing an `<h1>`, not the
    shell, with the CSP, `noindex, nofollow` and no-cache; HEAD answers 200;
    sitemap 404;
  - both on: `/`, `/privacy`, `/terms`, `/favicon.png` and
    `/icons/Icon-512.png` have no `X-Robots-Tag`; every other
    response does — the shell (`/login`, `/share/abc`), `/delete-account`,
    `/docs`, `/openapi.json`, a JSON API response (`/api/version`), an API
    404, a real file (`/main.dart.js`), `/robots.txt` and `/sitemap.xml`;
    robots.txt disallows nothing and names the sitemap; sitemap.xml is
    well-formed XML listing absolute URLs for `/`, `/privacy`, `/terms` on
    `FRONTEND_ORIGIN`;
  - the CSP's script hash equals the sha256 of the inline script actually
    rendered, and the page contains no other `<script` except
    `application/ld+json` blocks;
  - canonical and `og:url` equal `FRONTEND_ORIGIN + "/"`;
  - `SITE_INDEXABLE=1` only: robots.txt names no sitemap, sitemap is 404,
    `/privacy` has no `X-Robots-Tag`, `/` (the shell) has it, and starting
    the app logs the WARNING;
  - the base layout links `/favicon.png`;
  - `/api/nope` is still a JSON 404.
  Commands: `uv run python -m pytest tests/test_marketing_site.py
  tests/test_static_file_serving.py tests/test_legal_pages.py
  tests/test_spa_catch_all_api_404.py tests/test_web_cache_headers.py
  tests/test_env_example.py tests/test_strava_return_confirm.py
  tests/test_text_files_are_utf8.py -q`.
- **Out of scope:** the home page's content and design (U2); moving the legal
  pages onto the layout; security headers for the shell; closing `/docs`.
- **Latitude:** none.
- **Escalate if:** a file outside Scope is needed; an existing test asserts
  the absence of a header this unit adds (report it, do not bend it); the
  catch-all cannot share the shell helper without changing its behaviour.
- **Depends on:** —

#### U3 — Client: the `/start` route

- **Goal:** `/start` takes a signed-in user where `/` takes them today and a
  signed-out one to `/login`.
- **Scope:** `flutter_client/lib/src/core/app_router.dart`;
  `flutter_client/web/manifest.json` (`start_url` only);
  `flutter_client/test/core/app_router_redirect_test.dart`.
- **Context:** Decision 5; the redirect block at `app_router.dart:150–171` and
  the `/` route at 231–242; the existing redirect tests are the example.
- **Do:**
  1. Add a `GoRoute(path: '/start')` whose builder is the same neutral splash
     box native mobile uses for `/`.
  2. In the redirect: signed in at `/start` →
     `rootRedirectTarget(auth.user?.id)`; signed out at `/start` → `/login`.
     `/start` is not a public page. While `auth.isLoading`, keep returning
     null as for every route.
  3. `manifest.json`: `"start_url": "start"`.
  4. Leave `/` and the existing `/app` route (the trip editor) exactly as
     they are.
- **Acceptance:** new cases in `app_router_redirect_test.dart`: signed in with
  and without a last opened trip; signed out; loading; and `/app?trip=<id>` for a signed-in user still
  resolves to the editor through the auth redirect (no redirect). The
  existing case "on web, root keeps showing the marketing page" still passes
  unchanged.
  Command (test container): `flutter test test/core/app_router_redirect_test.dart`,
  then `flutter analyze`.
- **Out of scope:** `WelcomeScreen`; any `go('/')` call site; the `/app`
  route.
- **Latitude:** none.
- **Escalate if:** a file outside Scope is needed.
- **Depends on:** —

### Wave 2

#### U2 — The home page: content and design

- **Goal:** The home page says what TraxJourney is to a traveller, looks like
  the brand, reads well on a phone and without JavaScript, and states only
  what the server backs.
- **Scope:** `src/web_pages/templates/site_base.html.jinja2` (the `style`
  block and markup details), `home.html.jinja2`; `src/web_pages/render.py`
  (`render_home` only); `src/web_pages/home_content.py` (new, the data the
  template needs); `tests/test_home_page.py` (new).
- **Context:**
  - Decisions 9–12. Read `flutter_client/lib/src/core/design_tokens.dart` and
    `theme.dart` for the palette, and `legal/privacy.html` 1–46 for the
    light/dark CSS-variable pattern to follow.
  - Brand: accent `#DC2626` (dark `#EF4444`), brand blue `#0D6EFD` →
    `#1E40AF` gradient, dark background `#0D1B2A`, card `#1B2838`, border
    `#2D4A6A`; light background `#F1F5F9`, card `#FFFFFF`, text `#1E293B`.
    Font: Inter, loaded with `@font-face` from
    `/assets/assets/fonts/Inter-Regular.ttf` and `Inter-Bold.ttf`
    (`font-display: swap`), with the legal pages' system stack as fallback.
  - The mark: inline the SVG of `assets/mark.svg`, as
    `flutter_client/web/index.html:162–197` does.
  - Prices: `plans.catalogue()`; trial: `grants.trial_config()` (present once
    #718 is merged — this unit is delivered after that merge);
    `billing_enabled()`.
- **Do:**
  1. `home_content.py`: `home_context() -> dict` with `plans` (id, name,
     price label, features, for every plan, only when billing is on), `trial`
     (`{plan_name, days}` or `None`), and nothing else dynamic.
  2. The page, in this order, with this copy (wording may be tightened, the
     claims may not be widened):
     - **Title:** "TraxJourney — your whole trip on one map".
       **Description:** "Keep every trip on one map: routes, trains and
       ferries, photos and notes. Import from Polarsteps and Strava. Make a
       poster or a video of the journey."
     - **Hero.** H1: "Your whole trip, on one map." Lead: "TraxJourney joins
       everything a journey is made of — the walks and rides, the trains,
       ferries and flights between them, the photos and the notes — into one
       line you can follow from the first day to the last." Buttons: "Start
       free" → `/register`, "Sign in" → `/login`. Under them, when a trial is
       configured: "Every new account gets {{ trial.plan_name }} for
       {{ trial.days }} days. No card needed, and nothing is charged when it
       ends."
     - **What you can do** (six short cards): "Bring your past trips" (import
       from Polarsteps and Strava, or GPX files); "The whole route, not just
       the active parts" (trains, ferries, buses and flights are drawn
       between your activities); "Photos, notes and the people you met"
       (memories, a journal, encounters, placed on the map and the timeline);
       "A poster for the wall" (a print-ready map of the trip); "A video of
       the journey" (the route drawn day by day, to share); "Travel together"
       (invite companions to add to the same trip).
     - **Yours.** "Open source (AGPL). No advertising and no tracking
       cookies. Optional end-to-end encryption for your memories. You can
       export your trips, and you can run the whole thing on your own
       server." with links to the source code and the privacy policy.
     - **Plans** (only when billing is on): one card per plan from
       `home_context()`, name, price label and feature lines exactly as the
       server gives them; "Prices include VAT where applicable." No buy
       buttons: each card links to `/register`.
     - **Coming from Polarsteps?** two sentences and a "Start free" button.
       (#711 turns this into a link to the migration guide.)
     - A marked HTML comment where screenshots will go (Decision 12).
     - Footer from the base layout.
  3. JSON-LD in `head_extra`: one `SoftwareApplication` (`name`,
     `applicationCategory: "TravelApplication"`, `operatingSystem: "Web,
     Android, iOS"`, `url`). No `offers`: the catalogue has display labels,
     not amounts and currencies, and a structured price the server does not
     back is worse than none (R1-3). Serialise with `tojson`; never interpolate strings into it by hand.
  4. CSS: one inline `<style>` in the base layout; CSS variables for light and
     dark (`prefers-color-scheme`); a single-column layout under 720 px; no
     animation that ignores `prefers-reduced-motion`; text contrast at least
     4.5:1 in both schemes; visible focus styles; the hero illustration is an
     inline, decorative SVG (`aria-hidden="true"`): a route line with a few
     pins in the activity and transport colours of `design_tokens.dart`.
  5. No `<img>` pointing at a file that does not ship; no external URL in
     `src`, `href` of a stylesheet, or `@font-face`.
- **Acceptance:** `tests/test_home_page.py`:
  - one `<h1>`; headings do not skip a level; every `<a>` has text; `<html
    lang="en">`; a `<meta name="viewport">`;
  - billing on: every plan's name and price label from `plans.catalogue()`
    appears, and changing `TIER_1_PRICE_LABEL` in the environment changes the
    page; billing off: no plan section and no price;
  - trial configured: the sentence carries the configured plan name and days;
    `TRIAL_DAYS=0`: no trial sentence;
  - the JSON-LD parses as JSON, its `url` is `FRONTEND_ORIGIN + "/"`, and it
    has no `offers` key (guard for R1-3);
  - no `http://` or `https://` URL in any `src=`, `@font-face` or stylesheet
    link; the only absolute links are to `REPO_URL` and the canonical/OG
    tags;
  - the page still satisfies U1's CSP test (script hash, no other script);
  - no unrendered `{{` or `{%`; the response is under 60 kB.
  Commands: `uv run python -m pytest tests/test_home_page.py
  tests/test_marketing_site.py tests/test_no_legacy_brand.py
  tests/test_license.py tests/test_text_files_are_utf8.py -q`.
  Report, for the reviewer, the contrast ratios of the text/background pairs
  used.
- **Out of scope:** screenshots; other pages (#711); translations; the
  Flutter `WelcomeScreen`; the legal pages.
- **Latitude:** local design (visual design and wording inside the claims
  above).
- **Escalate if:** a file outside Scope is needed; `grants.trial_config` does
  not exist on the base (the unit must start from a base that contains #718);
  a claim in the copy is not backed by a feature you can find in the code.
- **Depends on:** U1, and #718 merged.

#### U4 — Operator documentation

- **Goal:** The two settings and the owner's steps are documented.
- **Scope:** `docs/DEPLOYMENT_VPS.md`; `README.md` (the self-hosting section
  only); `docs/LAUNCH_QA.md`.
- **Context:** Decisions 2, 7, 8; the per-host environment tables in
  `docs/DEPLOYMENT_VPS.md` (around 187 and 348–363).
- **Do:**
  1. `DEPLOYMENT_VPS.md`: production sets `MARKETING_SITE=1` and
     `SITE_INDEXABLE=1`; validation sets `MARKETING_SITE=1` only; how to
     check each (`curl -sI`, `curl /robots.txt`); the owner's one-off steps
     after the first production deploy (verify the site in a search console
     and submit `/sitemap.xml`), and a check to repeat a few weeks later:
     the console's report of indexed pages must show no `/share/`, `/join/`
     or other app URL, and a `site:val.traxjourney.com` search must return
     nothing (guard for R1-2).
  2. `README.md`: one paragraph: a self-hosted server tells search engines
     not to index it; `SITE_INDEXABLE=1` makes its legal pages indexable, and
     the app itself is never indexed.
  3. `LAUNCH_QA.md`: checks for the home page signed out, signed in (lands in
     the app), on a phone, in dark mode, and with JavaScript disabled.
- **Acceptance:** `uv run python -m pytest tests/test_docs_layout.py -q`; the
  variable names and values match `.env.example` (checked by reading).
- **Out of scope:** the Caddyfile; any other document.
- **Latitude:** none.
- **Escalate if:** a file outside Scope is needed.
- **Depends on:** U1.

## Definition of done

- On a server with both settings on, `curl` without JavaScript on `/` returns
  a complete page with a title, a description, headings, text and links;
  `/robots.txt` is plain text naming the sitemap; `/sitemap.xml` is valid XML.
- On validation (`MARKETING_SITE` only) the same page is served and every
  response says noindex.
- On a server with neither setting, `/` is what it was, and every response
  says noindex.
- A signed-in user opening `/` in a browser lands in the app, on the trip
  they last opened.
- The page makes no third-party request and sets no cookie.
- The whole Python suite and the Flutter suite pass.
