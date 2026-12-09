# Polarsteps comparison page and import guide — Plan for #711

Silent run under the owner's instruction of 2026-12-07. Product choices the
owner has not made are marked **orchestrator default, owner to confirm**.

## Problem

A traveller who keeps trips in Polarsteps and searches for an alternative, or
for a way to move their trips, finds nothing from TraxJourney: the only
crawlable page is the home page (#710), which gives the import one sentence.
The import itself is real but unusual (it needs a browser cookie and an
existing trip), so a visitor who signs up on the strength of that sentence
and then meets the import screen is surprised. Two pages are missing: an
honest comparison, and a step-by-step guide that matches what a new account
can really do.

## Current state

- Marketing pages are rendered from `src/web_pages/templates/` on the layout
  `site_base.html.jinja2`; `render.py:46-50` has `render_home()`.
- `src/web_pages/site.py:18` holds `PAGES = [("/", "weekly")]`: a path listed
  there is in the sitemap and indexable when `MARKETING_SITE` and
  `SITE_INDEXABLE` are on. `page_headers()` gives the no-cache header and a
  CSP (`img-src 'self' data:`, one hashed inline script).
- `api/router.py:759-766` serves `/`; page routes must be registered before
  the SPA catch-all (769-780). `RobotsHeaderMiddleware` (328-349) matches the
  exact path against `site.indexable_paths()`.
- There is no directory of images for the marketing pages; `assets/screenshots/`
  holds only `.gitkeep` and ships in the image (`assets/` is not in
  `.dockerignore`).
- The Polarsteps import today:
  - connect in Settings by pasting the `remember_token` cookie copied from a
    desktop browser's developer tools (`settings_screen.dart:875-996`); there
    is no user name, profile link or file upload;
  - the import is opened from inside an existing trip ("Import steps from
    Polarsteps", `app_screen.dart:980-986, 1049-1054`); the user picks a
    Polarsteps trip, then steps, then "Import N steps";
  - each step becomes a memory (date, name, text, position) with its photos,
    fetched in the background at the size Polarsteps serves for display;
    videos and the recorded route are not imported;
  - on main at the time of writing an import that meets a limit does not
    stop: refused steps are listed as failed and photos past the storage
    limit are dropped without a word. #716 (PR open) changes that: a storage refusal stops the run and says so; steps whose
    date falls outside the days the plan covers are skipped and listed
    while the rest are imported; what was left out is shown and can be
    completed later. **This plan is delivered on a main that contains #716** (R1-1);
    the guide describes that behaviour and U1 does not start before it.
  - the app's screens call a trip a "project": a trip is created from a
    name only (`projects_screen.dart:287-319`); its days come from what is
    put in it.
- Plans: a new account starts a trial when the server has one configured
  (`grants.trial_config()`; default Tier 2 for 14 days); the Free limits come
  from `plans.catalogue()` (default 1 trip, 10 days per trip, 500 MB).
  Limits are refused only when `quotas_enforced()`
  (`src/billing/entitlements.py:63-74`: billing on **and**
  `BILLING_ENFORCE_QUOTAS`); with billing off, or on without enforcement,
  nothing is refused. The trip-length rule refuses a change that would make
  the trip, first day to last, longer than the plan allows
  (`entitlements.py:495-506`).
- Home page: the "Coming from Polarsteps?" section
  (`home.html.jinja2:206-216`) has no link.

## Decisions

1. **Two pages on the shared layout**, at `/polarsteps-alternative` and
   `/import-from-polarsteps`, registered in `site.PAGES` with `monthly`.
   They exist only when `MARKETING_SITE` is on; otherwise the paths fall
   through to today's answer (the app shell, or 404 without a web build),
   as `/` does. *Orchestrator default, owner to confirm: the two paths.*
2. **The comparison makes no negative statement about Polarsteps.** It says
   what TraxJourney is (open source under the AGPL, self-hostable, optional
   end-to-end encryption of memory text, rail/ferry/bus routing between
   stops, posters, trip video, Strava import), then, under "What Polarsteps
   does that TraxJourney does not", a short list of things Polarsteps
   advertises itself, each with a link to Polarsteps' own page and the date
   it was checked. A statement that Polarsteps lacks something is not
   checkable from outside and is left out; the page lets the reader compare.
   Rules out: a feature grid with crosses in the other product's column.
3. **Statements about Polarsteps live in one module**,
   `src/web_pages/polarsteps_content.py`, as data: `CHECKED_ON` (a date) and
   a list of `(statement, source_url)`. The page prints "Checked on
   <date> against Polarsteps' own pages." The starting list, checked on
   2026-12-08:
   - it records the route automatically from the phone
     (`https://apps.apple.com/app/polarsteps/id947925763`);
   - it sells a printed Travel Book made from a trip (same listing);
   - trips can be shared with followers inside the app
     (`https://polarsteps.com/legal/privacy`).
   "Free to download, with in-app purchases" was on this list and was
   dropped in delivery: TraxJourney's own store apps sell subscriptions,
   so it is not something Polarsteps does that TraxJourney does not.
   The name "Polarsteps" is used as plain text only: no logo, no colours, no
   screenshots of its app. A footer line says TraxJourney is not affiliated
   with Polarsteps. The list was checked by the orchestrator on 2026-12-08
   from search-engine summaries of those pages, not by reading each page in
   a browser; **the owner reads the sources once and confirms or corrects
   the list and the date before `MARKETING_SITE` is turned on in
   production** (O2). *Orchestrator default, owner to confirm: the list and
   the wording.*
4. **Every statement about TraxJourney on both pages is checked against the
   code by the unit that writes it**, and anything the code does not do is
   not claimed. "What TraxJourney does not do" is part of the comparison:
   at least — it does not record a route from the phone by itself (routes
   come from Strava, from files, or are drawn between stops), it prints no
   book, it has no followers or feed (sharing is by link), and the
   Polarsteps import brings steps and photos, not videos or the recorded
   route. The unit confirms each in the code and drops or corrects any that
   is wrong.
5. **The guide describes the import as it is**, in order: create an account;
   create a trip by giving it a name (the guide says once that the app
   calls a trip a "project" and then uses the screen's words when it quotes
   them); on a computer, copy the
   `remember_token` cookie of polarsteps.com from the browser's developer
   tools; paste it in Settings → Polarsteps; open the trip and choose
   "Import steps from Polarsteps"; pick the Polarsteps trip and the steps;
   import. It says plainly that this uses the session of the reader's own
   Polarsteps account through an interface Polarsteps does not publish, so
   it can stop working; that the token is stored encrypted on the server
   and can be removed with "Disconnect"; that photos arrive at the size
   Polarsteps shows them; that videos and the recorded route do not come
   across. Button and field names are the client's exact strings.
6. **Limits on the guide are rendered from configuration, never written as
   numbers in the template.** A "What a new account can import" section
   takes the trial from `grants.trial_config()` and the Free plan from
   `plans.catalogue()`, reusing `home_context()`'s data: with a trial
   configured it gives the trial's plan and length and what stays possible
   afterwards; it gives the Free plan's trips, days per trip and storage,
   and says that a step whose date would make the trip, first day to last,
   longer than the plan allows is skipped and listed while the other steps
   are imported; that an import which fills the storage stops and says so (the number of trips is met earlier, when the trip to import into is created, and the guide says so at that step); and that either can be completed later — after
   upgrading, or for storage also after freeing space (#716, R2-1). The whole limits text is shown only when
   `quotas_enforced()`; otherwise (billing off, or on without enforcement)
   the section says this server sets no limits on an import (R1-2).
7. **Screenshots are optional files, not part of this change.** The guide
   has four fixed slots (`connect`, `open-import`, `choose-trip`,
   `choose-steps`). A slot is rendered as an `<img>` with alt text and with
   the width and height read from the PNG itself, only when
   `assets/site/polarsteps-<slot>.png` exists and is a readable PNG; a new
   route `GET, HEAD /site-media/{name:path}` owns the whole prefix and
   serves files from `assets/site/` whose name is in the fixed list, 404
   for anything else, with `Cache-Control: no-cache` (the files keep their
   names when replaced). Without the files the guide is
   complete in text. The owner adds the files later with no code change.
   Rules out: shipping the pages only once screenshots exist (it couples a
   code change to the owner's device work, #710 O3).
8. **Both pages are linked from the home page** (the "Coming from
   Polarsteps?" section links the guide and the comparison) and from each
   other. The header navigation is unchanged.
9. **No script, no JSON-LD on the two pages.** `page_headers()` is reused
   as it is. The pages carry title, description, canonical, `og:` tags from
   the layout.

## Review envelope

REVIEW.md defaults apply, with these additions:

- **New public surface:** two GET pages that take no input and render no
  user data, and `/site-media/{name}`, which serves only names from a fixed
  list out of one directory of the image.
- **Truth of statements about another product** is inside the envelope as
  far as the plan's own list goes: a statement not in Decision 3's list, or
  without a source and date, is a finding. Whether Polarsteps changes later
  is outside it; `CHECKED_ON` is what the page promises.
- **Search-engine behaviour** is outside what tests can prove, as in #710.
- The pages are English only.

## Boundaries crossed

None of F4: no API contract, schema, stored data or export format changes.
Three new public GET routes; two new sitemap entries when both settings are
on. A server that sets nothing serves the same content as before on every
existing URL, and 404 on `/site-media/...`.

## Conventions

- Templates extend `site_base.html.jinja2`; no inline script; no absolute
  URL except links to the repository, to Polarsteps' pages listed in
  Decision 3, and the layout's own canonical and `og:` tags.
- No number of trips, days, megabytes or trial days is typed into a
  template.
- Copy is plain English for a traveller, in the home page's voice; no
  superlatives about TraxJourney and nothing about Polarsteps beyond
  Decision 3.

## Open decisions

- **O1 — the paths and titles** (Decision 1): owner to confirm before
  `SITE_INDEXABLE` is turned on; changing a path later needs a redirect.
- **O2 — the list of statements about Polarsteps** (Decision 3): owner to
  read the sources and confirm the list and `CHECKED_ON` before
  `MARKETING_SITE` is on in production.
- **O3 — screenshots** (Decision 7): owner supplies four PNGs when the
  store screenshots are made.
- **O4 — the privacy policy says imported Polarsteps memories are stored
  unencrypted** (`legal/privacy.html:271-273`) while the client encrypts
  their text on an encrypted trip. Not part of this plan; raised as its own
  issue.

## Execution units

### Wave 1

#### U1 — The two pages, their routes and the media route

- **Goal:** With `MARKETING_SITE` on, `/polarsteps-alternative` and
  `/import-from-polarsteps` answer GET and HEAD with complete HTML pages on
  the shared layout, are listed in the sitemap and indexable under the same
  rule as `/`, and are linked from the home page; `/site-media/<name>`
  serves the optional screenshots.
- **Scope:**
  - `src/web_pages/site.py` (`PAGES`, the media names, indexable paths for
    media files that exist);
  - `src/web_pages/polarsteps_content.py` (new);
  - `src/web_pages/render.py` (`render_polarsteps_alternative()`,
    `render_polarsteps_import_guide()`);
  - `src/web_pages/templates/polarsteps_alternative.html.jinja2`,
    `polarsteps_import_guide.html.jinja2` (new);
  - `src/web_pages/templates/home.html.jinja2` (the two links only);
  - `api/router.py` (three routes before the catch-all);
  - `assets/site/.gitkeep` (new);
  - `tests/test_polarsteps_pages.py` (new);
  - `tests/test_marketing_site.py` (the sitemap list and `INDEXABLE_PATHS`),
    `tests/test_home_page.py` (only if a link assertion needs the two new
    links).
- **Context:**
  - Read Decisions 1–9 and Conventions.
  - `render_home()`, `home.html.jinja2` and the `/` route are the example
    for a page; `tests/test_home_page.py` is the example for page tests
    (headings, title, description, absolute URLs, no unrendered template
    syntax) and `tests/test_marketing_site.py` (`spa_client`) for routing
    with and without a web build and for the robots header.
  - `home_context()` (`src/web_pages/home_content.py:14-32`) is the source
    for plans and trial.
  - `_legal_page` (`api/router.py:619-654`) is the example for serving a
    file with GET and HEAD.
  - The client strings to quote: `flutter_client/lib/src/settings/settings_screen.dart:875-996`,
    `flutter_client/lib/src/projects/polarsteps_import_screen.dart`,
    `flutter_client/lib/src/projects/app_screen.dart:980-986, 1049-1054`,
    `flutter_client/lib/src/projects/projects_screen.dart:287-319`.
  - `quotas_enforced()` (`src/billing/entitlements.py:63-74`).
  - **Prerequisite:** the branch contains #716 (check that
    `flutter_client/lib/src/projects/photos_left_out_banner.dart` exists);
    read `docs/BILLING.md`, "Importing from Polarsteps", for what the
    import does at a limit.
- **Do:**
  1. `polarsteps_content.py`: `CHECKED_ON = date(2026, 12, 8)`,
     `POLARSTEPS_DOES` as in Decision 3, `MEDIA_SLOTS` (the four slots with
     alt text).
  2. `site.py`: add the two pages to `PAGES`; `media_path(name)` returning
     the file under `assets/site/` when the name is one of the fixed file
     names and the file exists, else `None`; `media_size(name)` reading
     the PNG's width and height (Pillow), `None` when unreadable; `indexable_paths()` includes
     `/site-media/<file>` for files that exist, when marketing is on.
  3. Templates per Decisions 2–8. Each page: one `<h1>`, own title and
     description, sections with `<h2>`, links to the other page, to
     `/register` and to `/`.
  4. `render.py`: two functions passing `origin`, `path`, the content data
     and `**home_context()` for the guide.
  5. `api/router.py`: the two page routes (marketing off → the same answer
     as an unknown path gets today: share the helper `/` uses for "the
     shell or 404"), and `/site-media/{name:path}` (`FileResponse`, `image/png`,
     `Cache-Control: no-cache`; 404 when `media_path` is
     `None`; never joins the request's text into a path — it looks the name
     up in the fixed list).
  6. `home.html.jinja2`: in the Polarsteps section, one sentence with links
     to both pages.
- **Acceptance:** `tests/test_polarsteps_pages.py`, with and without a web
  build where routing is concerned:
  - marketing on: both pages 200, `text/html`, CSP header, one `<h1>`, no
    skipped heading level, own `<title>` and description (different from
    each other and from the home page), canonical and `og:url` equal to
    origin + path, HEAD answers;
  - marketing off: both paths give exactly what `/some-unknown-path` gives;
  - both settings on: neither page has `X-Robots-Tag`; the sitemap lists
    them; with only `MARKETING_SITE` they are noindex;
  - comparison: every `POLARSTEPS_DOES` statement and its source link is in
    the page, the checked-on date is printed, the "not affiliated" line is
    there, and the page's only absolute URLs outside the layout's own are
    the repository's and the listed sources;
  - guide: the exact client strings quoted are found in the Flutter source
    files (the test reads the `.dart` files and asserts each quoted button
    or field name occurs there, so a renamed button fails the test); the
    described steps that are not quotes are pinned too where a string
    exists (the creation card's "New Project" and "Create");
    with billing on and `BILLING_ENFORCE_QUOTAS` on, the Free plan's limits
    and the trial sentence follow the environment (change
    `FREE_MAX_PROJECTS`/`TRIAL_DAYS`-style variables and see the page
    change); with billing off, and with billing on but enforcement off, no
    number of trips or days and the "no limits" sentence; with trials off,
    no trial sentence;
  - no `<script` on either page; no unrendered `{{` or `{%`;
  - media, with and without a web build: an unknown name, an encoded
    `%2e%2e` name, a name with a slash (`/site-media/a/b`) and a listed name
    whose file is absent all give 404 (never the app shell); with a PNG of
    a known size written to a temporary `assets/site` (monkeypatched
    directory), the route serves it with `no-cache`, the guide shows the
    `<img>` with alt and that PNG's own width and height, and the path is
    indexable; a file under a listed name that is not a readable PNG gets no
    `<img>` in the guide (the route and the indexable list follow the
    file's existence only, so no image is opened per request); without the
    file the guide has no `<img>`;
  - the home page links both pages.
  `tests/test_marketing_site.py` and `tests/test_home_page.py` pass. Full
  pytest collection succeeds.

### Wave 2

#### U2 — Documentation and launch checks

- **Goal:** The operator documents and the launch checklist cover the two
  pages.
- **Scope:** `docs/DEPLOYMENT_VPS.md` (the marketing section written for
  #710), `docs/LAUNCH_QA.md` (rows after H6), `README.md` only if it lists
  the marketing pages.
- **Context:** the #710 section of `docs/DEPLOYMENT_VPS.md` and rows H1–H6
  of `docs/LAUNCH_QA.md` are the examples. Read the pages U1 built, not this
  plan, for what they say.
- **Do:** say which pages `MARKETING_SITE` adds, where the optional
  screenshots go (`assets/site/polarsteps-<slot>.png`, by a volume or in the
  image) and that the statements about Polarsteps carry a date to refresh
  (`CHECKED_ON`); add launch rows: both pages render signed out, on a phone
  width, with JavaScript off; every source link on the comparison opens and
  still says what the page says; the guide's steps followed on a new account
  on validation match the screens word for word.
- **Acceptance:** `tests/test_docs_layout.py`, `tests/test_text_files_are_utf8.py`,
  `tests/test_no_legacy_brand.py` pass; the files keep their line endings.

## Definition of done

- With `MARKETING_SITE` on, both pages are served as HTML without
  JavaScript, each with its own title, description and canonical tag; with
  `SITE_INDEXABLE` also on they are in the sitemap and indexable.
- The home page links both.
- The guide's limits follow the server's configuration, and its button names
  are pinned to the client's source by a test.
- Nothing is said about Polarsteps beyond the dated, sourced list.
- A server that sets nothing behaves as before.
- Tests as for the home page; full Python suite green.
