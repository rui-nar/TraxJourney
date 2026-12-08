# Review ledger — Share links: link previews and a guest prompt (#712)

Subject: docs/plans/SHARE_PREVIEWS_PLAN.md
Envelope: the plan's "Review envelope" section, plus REVIEW.md defaults

## Round 1 — 2026-12-08, reviewed at 6f390f9d

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.
Decided by the orchestrator straight from the REVIEW.md table.

Envelope questions, answered by the orchestrator: the card bypasses the tile
machinery (no pre-render, its own lock); a Redis worker refreshing tiles in
another process is inside the envelope and the card no longer depends on that
refresh; the image address carries a version so apps that cache by address
fetch it again after a rename, and the policy sentence covers renames and, for
a link to one memory, that memory's name; `FRONTEND_ORIGIN` unset or wrong is
the operator's configuration, outside the envelope and documented.

### R1-1 — The card bakes in the name and dates, but a rename or a date change never clears it
- Trigger: an owner renames a shared trip or changes its dates → the page's title follows within 60 s but the image keeps the old name and dates
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7 — the card is cached by a hash of name, date line and features; the image address carries a version)

### R1-2 — With a Redis worker, the card is redrawn from the API process's never-expiring feature cache
- Trigger: on a deployment with a worker, an owner edits an activity after the card was fetched → the next fetch redraws the old route and caches it until the API restarts
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=cheap, fix=M/shared, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7 — features are built directly from the trip on each request, never through `get_or_build_features`)

### R1-3 — Revoke evicts caches before its commit, so a request in between re-caches the revoked link for 60 s
- Trigger: an owner revokes a link while a robot fetches the page or the image between the eviction and the commit → the revoked link serves tags and a fresh card for up to 60 s and the file stays on disk
- Scores: trigger=plausible, impact=security, detect=silent, later=cheap, fix=S/shared, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7a — evictions after the commit in both revoke handlers; closes the same window for the existing share routes)

### R1-4 — Drawing the card under the tiles' lock makes it wait for the whole tile pre-render
- Trigger: a robot fetches the image of a long trip on a cold process → the request blocks on the lock until the pre-render ends, the robot times out, the paste shows no image
- Scores: trigger=concrete, impact=wrong-visible, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7 — own lock, no pre-render started; acceptance asserts both)

### R1-5 — The shell route put a full trip load before the first byte, and did not say the handler must be sync
- Trigger: a guest opens a large shared trip with a cold cache → the HTML waits for every polyline; written `async def`, every other request stalls
- Scores: trigger=concrete, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 1 — light lookup, plain `def`)

### R1-6 — The date line was undefined for an ongoing trip, inferred dates and an unparseable date
- Trigger: an owner shares a trip in progress (start set, no end) → the description and card show whatever the implementer guesses, or the page raises
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 3 — one `date_line` rule; Decision 1 — any failure building tags serves the unchanged shell)

### R1-7 — The title replacement could treat the trip name as a regex replacement template
- Trigger: an owner names a trip with a backslash and someone opens its link → with `re.sub` and a string replacement the page answers 500 or rewrites the name
- Scores: trigger=plausible, impact=wrong-visible, detect=logged, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: done anyway while rewriting Decision 1 (replacement by slicing; a backslash case in U2's acceptance)

### R1-8 — The card's fonts have no CJK, Thai or Arabic glyphs
- Trigger: an owner whose trip name is in Japanese shares the link → the image shows the name as boxes
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=inferred
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 5 — the name is left off the card when the fonts cannot draw it; orchestrator default, owner to confirm that no CJK font is shipped)

### R1-9 — Deleting a shared trip leaves the card on disk
- Trigger: an owner deletes a trip that still has a share link → `data/tiles/<token>/` with the card (name, dates, outline) is never removed
- Scores: trigger=concrete, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7a — `delete_project` clears both tokens' directories after its commit)

## Round 2 — 2026-12-08, reviewed at 889b7e03 (fixes only)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.
Decided by the orchestrator straight from the REVIEW.md table.

Round 1's fix for R1-1, R1-2 and R1-9 (a content-keyed file under the tiles
directory) produced four of this round's six findings. The plan now keeps the
card in memory only (Decision 7) and makes edits evict the share caches at
once (Decision 7a); R1-9's change to `delete_project` is withdrawn because
there is no file left to remove.

### R2-1 — The version memo and the unsynchronised 60 s caches let the old card be served under the new address
- Trigger: an owner renames a trip and pastes the link again within a minute → the page gives the new title and a new `v`, the image route still answers with the old card and `max-age=3600`, and the chat app keeps it
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: no memo; Decision 7a — one `v` from one cached lookup, long caching only when the request's `v` matches, `update_project` and `queue_share_tiles_refresh` evict the share caches at once)

### R2-2 — `drawable_name` had no character map to ask, and emoji presentation marks would drop common names
- Trigger: an owner names a trip "Iceland ❄️" and shares it → the name is judged undrawable because no font covers U+FE0F, and the card is drawn without it while the test passes
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 5 and U1 use the poster's `covers()` / `split_runs` rule with its exemption; acceptance keeps two emoji names)

### R2-3 — The content hash had no renderer version
- Trigger: the owner asks for a different card design and it ships → cards already on disk keep the old design
- Scores: trigger=plausible, impact=wrong-visible, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: `RENDER_VERSION` is part of the cache key; a test changes it and expects a new render
- Override: —
- Outcome: guard added (plan: Decision 7, U1); cards are no longer on disk either

### R2-4 — A card request in flight writes its file after the post-commit eviction
- Trigger: an owner revokes a link while a robot's fetch is between the lookup and the file write → the directory is recreated with the card under a dead token
- Scores: trigger=plausible, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: the route writes nothing to disk; a test asserts no file appears under the tiles directory
- Override: —
- Outcome: guard added (plan: Decision 7, U1)

### R2-5 — The card write can lose a race with the tile refresh's directory removal and answer 500
- Trigger: an owner edits an activity at the moment a chat app fetches the image → the directory disappears between mkdir and write, the image answers 500
- Scores: trigger=plausible, impact=wrong-visible, detect=logged, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: no longer applies (no file is written; a drawing failure answers 404, never 500)

### R2-6 — `delete_project` would wait for a running tile pre-render
- Trigger: an owner edits a long shared trip and deletes it before the pre-render ends → the DELETE blocks on the token's lock and the client may report a failed delete
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: no longer applies (the change to `delete_project` is withdrawn)

## Round 3 — 2026-12-08, reviewed at b9e360b9 (fixes only)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.
Decided by the orchestrator straight from the REVIEW.md table.

Envelope question, answered by the orchestrator: the writers that never
refresh the share's tiles (so a just-encrypted track stays on the tiles) are
outside this plan and raised as #735.

Round cap reached: the fixes below are not re-reviewed as a fourth plan round
(that is the owner's call under REVIEW.md §6); the unit review of U1 and the
integrated review read the delivered code against Decisions 7 and 7a.

### R3-1 — Decision 7 relied on a 60 s cache of features that does not exist
- Trigger: a robot fetches the image of a large trip whose card is already cached → the route still decodes every polyline and hashes every coordinate, seconds of CPU per request
- Scores: trigger=concrete, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7 — the card key is remembered against the cached trip object; features are built only when that object is new; acceptance counts the builds)

### R3-2 — The "after an activity is added" acceptance passed without the new eviction
- Trigger: the U1 implementer omits the eviction in `queue_share_tiles_refresh` → the suite is green (the test client runs the refresh inline) and on a server with a worker an edit still takes up to 60 s to show
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Guard (D9)
- Revisit when: —
- Guard: the acceptance case runs with `enqueue` stubbed to run nothing and asserts the eviction came first
- Override: —
- Outcome: guard added (plan: U1 acceptance)

### R3-3 — The "title" that feeds `v` was not pinned to the trip's stored name
- Trigger: the U2 implementer passes the page's `og:title` to `preview_version` while U1's route passes the trip's name → on memory links and nameless trips the two never match and the image always answers `no-cache`
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: `preview_version` takes the stored name; U2's acceptance requests the emitted `og:image` address and expects long caching, for a plain link, a memory link and a nameless trip
- Override: —
- Outcome: guard added (plan: Decisions 3 and 7a, U1 Do 1, U2 acceptance)

### R3-4 — Four in-process geometry writers bypass `queue_share_tiles_refresh`
- Trigger: an owner adds Strava activities, re-fetches a track, resolves a route or encrypts a track, and the link is opened within the minute → card, tags and shared map show the old geometry for up to 60 s although the plan said edits show on the next request
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/shared, confidence=verified
- Decision: Guard (D9)
- Revisit when: #735 is taken up
- Guard: Decision 7a names these writers as covered by the 60 s residual instead of claiming otherwise
- Override: —
- Outcome: guard added (plan: Decision 7a); the missing tile refresh is #735

## Unit review U1 — 2026-12-08, reviewed at 22474788 (unit/712-u1)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table.

### U1R1-1 — Revoke evicted the share caches only after waiting for the tiles' lock
- Trigger: an owner revokes a link while the tile pre-render for that token is running → the commit removes the token but every share route keeps serving it from the 60 s caches until the pre-render ends
- Scores: trigger=plausible, impact=security, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (4d2852ad): share caches first, then tiles; a failing tile eviction cannot skip the share eviction

### U1R1-2 — The name's ellipsis fit was quadratic in the length of an unbroken word, and trip names have no length limit
- Trigger: a registered user names a trip with tens of thousands of unbroken characters, shares it and requests the image a few dozen times unsigned → each request spends minutes under the card's lock and the API's thread pool stalls for everyone
- Scores: trigger=plausible, impact=security (availability; scored by the reviewer as wrong-visible), detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (4d2852ad): the name is cut to 200 characters before any measuring and the fitting cut is a bisection; tests with 200,000-character names

### U1R1-3 — A route that crosses the 180th meridian is drawn as a streak across the card
- Trigger: an owner shares a trip with a trans-Pacific leg → the card spans the whole longitude range and joins the two sides with a straight line
- Scores: trigger=concrete, impact=cosmetic, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Defer (D8)
- Revisit when: issue #737
- Guard: —
- Override: —
- Outcome: deferred (#737)

## Unit review U1, round 2 — 2026-12-08, reviewed at 4d2852ad (the fix only)

No findings.

## Integrated review, round 1 — 2026-12-08, reviewed at e93438fb (branch against main)

No findings.

Envelope question for the owner: is the correct drawing of Arabic and Hebrew trip
names on the card inside the envelope? DejaVu Sans carries those glyphs, so
`drawable_name` keeps such a name, and joining and right-to-left order then depend
on the Pillow build having Raqm and FriBiDi. No test draws such a name. Not triaged;
listed in the delivery report.

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.

## Delivery

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Preview image route, card drawing, cache and eviction | Opus | S5 | 1 + fix commit | no | yes | U1R1-1, U1R1-2 (fixed), U1R1-3 (deferred, #737) |
| U2 | Preview tags on the share page | Opus | S5 | 1 | no | yes | — |
| U3 | "Create your own trip" button on the guest banner | Sonnet | — | 1 | no | yes | — |
| U4 | Privacy policy sentence, deployment note, launch QA rows | Sonnet | — | 1 | no | yes | — |

Plan round 3's fixes were not re-reviewed (round cap); the unit review of U1 and
the integrated review covered the code built from them.
