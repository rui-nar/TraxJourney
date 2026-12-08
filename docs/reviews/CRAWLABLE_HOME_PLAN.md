# Review ledger — Crawlable home page, robots.txt and sitemap (#710)

Subject: docs/plans/CRAWLABLE_HOME_PLAN.md
Envelope: the plan's "Review envelope" section, plus REVIEW.md defaults

## Round 1 — 2026-12-08, reviewed at 2ffd7745

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.

Envelope questions, answered by the orchestrator: Flutter 3.50.1's generated
service worker only unregisters itself (read in the SDK template), so nothing
caches `/` and offline launch is outside the envelope; the web manifest's
`start_url` moves to the new app entry path so an installed web app does not
open on the marketing page (written into the plan, U3).

### R1-1 — `/app` is the existing trip editor, and U3 as written redirects every signed-in user out of it
- Trigger: a signed-in user opens a trip in the editor (`/app?trip=<id>`) → redirected to `/view` or `/projects`; the editor cannot be reached
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/shared, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: the entry path is `/start`; `/app` is left alone and a test pins it)

### R1-2 — robots.txt Disallow hides the noindex header, so a linked share URL can be listed with its token
- Trigger: a user posts a `/share/<token>` link on a public page (what share links are for) → the crawler obeys Disallow, never reads noindex, and can list the bare URL, token included; the same for the validation host
- Scores: trigger=concrete (orchestrator, step 7: posting a share link in public is the normal use, not an unusual sequence), impact=security (a share token is the credential for the shared trip; F1), detect=silent, later=cheap, fix=S/local, confidence=inferred (Google's documented rule; no crawler run)
- Decision: Fix now (D3). The triager returned Guard (D9) on trigger=plausible and impact=wrong-visible; raised under step 7 (floors) because the trigger is the feature's ordinary use and the thing exposed is a token
- Revisit when: —
- Guard: the triager's guard is kept as well: a post-deploy check of the search console in U4
- Override: —
- Outcome: fixed (plan: Decision 7 — robots.txt disallows only `/api/`; indexing is controlled by `X-Robots-Tag`)

### R1-3 — JSON-LD `offers` cannot be built from the catalogue
- Trigger: the U2 implementer parses `price_label` or hard-codes amounts → a structured price the server does not back
- Scores: trigger=plausible, impact=wrong-visible, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: `tests/test_home_page.py` asserts the JSON-LD has no `offers` key; the plan drops `offers`
- Override: —
- Outcome: guard added (in the plan; lands with U2)

### R1-4 — With `SITE_INDEXABLE` on and `MARKETING_SITE` off, robots.txt advertised a sitemap that answers 404
- Trigger: a self-hoster sets only `SITE_INDEXABLE=1`
- Scores: trigger=plausible, impact=cosmetic, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: a WARNING at startup for that combination, with a test (U1). The Decision 7 rewrite for R1-2 also stops robots.txt naming a sitemap that is not served
- Override: —
- Outcome: guard added (in the plan; lands with U1)

### R1-5 — The base layout declared no favicon
- Trigger: a visitor opens the home page → the browser asks for `/favicon.ico` and gets the shell; no tab icon
- Scores: trigger=concrete, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: `<link rel="icon" href="/favicon.png">` in the base layout, asserted in U1)

### R1-6 — `og:image` is a root-relative path
- Trigger: a link-preview scraper that requires an absolute `og:image` shows no image
- Scores: trigger=plausible, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: a link preview of the home page shows no image, or a sharing validator flags `og:image` during launch checks; #712 (share previews) is the natural place to settle absolute image URLs
- Guard: —
- Override: —
- Outcome: open

### R1-7 — U2 replaces the placeholder `<h1>` that U1's test may assert
- Trigger: U1's test asserts the placeholder text; U2 cannot edit that test and stops on X3
- Scores: trigger=plausible, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: U2 escalates because `tests/test_marketing_site.py` fails after the body is replaced
- Guard: —
- Override: —
- Outcome: open

## Round 2 — 2026-12-08, reviewed at a4b6ae4d (the round 1 fixes)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.
Both decisions follow directly from the table (a floor with a plausible
trigger; a plausible, visible, non-floor finding), so no triager run was made
for this round.

Envelope questions, answered by the orchestrator and written into the plan:
only the marketing and legal pages are indexable, static files and
`/.well-known/*` are not (Decision 6); a browser still holding a caching
service worker from a build older than the Flutter upgrade is covered (it
shows the app's own `/`, as today).

### R2-1 — `Disallow: /api/` still hides token-carrying API URLs from their noindex, and with `SITE_INDEXABLE` on they carried none
- Trigger: a user posts the direct address of a trip video (`/api/video/<token>/download`) on a public page → the crawler obeys the Disallow and can list the bare URL with its token
- Scores: trigger=plausible, impact=security, detect=silent, later=cheap, fix=S/local, confidence=inferred (same basis as R1-2)
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: robots.txt forbids nothing; one middleware marks every response noindex except the registered pages of an indexable server — Decisions 6 and 7, U1)

### R2-2 — U1's Goal still said a default server changes only by robots.txt and the shell header
- Trigger: the implementer or verifier checks the diff against the Goal and finds the every-response middleware contradicts it
- Scores: trigger=plausible, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: U1's verification is flagged on the Goal sentence
- Guard: —
- Override: —
- Outcome: never happened (the R2-1 rewrite of U1 restated the Goal)

## Round 3 — 2026-12-08, reviewed at e18c2ae6 (the round 2 fixes)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.
Both decisions follow directly from the table; no triager run. No Fix now
decision: the plan review stops here (§6).

Envelope question, answered by the orchestrator (owner to confirm): the two
images the indexable pages show a search engine, `/favicon.png` and
`/icons/Icon-512.png`, are exempt from noindex on an indexable server, so the
result's icon is not withheld. Written into Decision 6 and U1.

### R3-1 — Decision 6 named "the site registry" where U1 uses `indexable_paths()`
- Trigger: the U1 implementer builds the middleware from Decision 6's wording on a server with only `SITE_INDEXABLE` → the shell at `/` loses the header and the acceptance case fails
- Scores: trigger=plausible, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: U1 escalates on the two texts
- Guard: —
- Override: —
- Outcome: never happened (the envelope answer above rewrote the sentence to name `indexable_paths()`)

### R3-2 — "Every response" does not hold for unhandled-exception 500s
- Trigger: none — a crawler would have to index a 500
- Scores: trigger=theoretical, impact=cosmetic, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: never happened

## Integrated review I1 — 2026-12-08, reviewed at 15fc03aa (feat/710-crawlable-home against origin/main)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table.

### I1-1 — The robots-header middleware sits outside the access log, so unhandled 500s lose their request id
- Trigger: a later developer or an operator reads an unhandled-exception 500 → the body, the `X-Request-Id` header and the log line carry `-` instead of the request id, and no user id; the existing guard test passed vacuously
- Scores: trigger=plausible, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: the robots header is added by a plain ASGI middleware, so the access-log middleware stays the outermost `BaseHTTPMiddleware`; a test asserts the real request id in the header, the body and the log record, with the user id
- Override: —
- Outcome: guard added (5f3ea870); R3-2's decision on `X-Robots-Tag` for unhandled 500s is unchanged

## Integrated review I2 — 2026-12-08, reviewed at 5f3ea870 (the I1 fix only)

No findings.

## Delivery

Split not shown to the owner before dispatch: silent run (owner's instruction of 2026-12-07).

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Site plumbing: settings, layout, `/`, robots.txt, sitemap.xml | Sonnet | — | 1 | no | yes | I1-1 |
| U3 | Client: the `/start` route | Sonnet | — | 1 | no | yes | — |
| U2 | The home page: content and design | Opus | S1 | 1 | no | yes | — |
| U4 | Operator documentation | Sonnet | — | 1 | no | yes | — |
| F1 | Fix: request id on unhandled 500s | Sonnet | — | 1 | no | re-reviewed instead (round I2, clean) | — |

Checks on the integrated branch (15fc03aa, before the fix unit): full Python
suite 9176 passed, 39 skipped; `flutter analyze` clean; `flutter test` 3316
passed. After the fix unit (5f3ea870): the request-context, marketing-site,
home-page, legal-page and static-file test files and the files asserting a
`request_id` in an error body, 195 passed.
