# Review ledger — Polarsteps comparison page and import guide (#711)

Subject: docs/plans/POLARSTEPS_PAGES_PLAN.md
Envelope: the plan's "Review envelope" section, plus REVIEW.md defaults

## Round 1 — 2026-12-08, reviewed at 178eca56

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.
Decided by the orchestrator straight from the REVIEW.md table.

Envelope questions, answered by the orchestrator: the statements about
Polarsteps were checked on 2026-12-08 by the orchestrator from search-engine
summaries of the listed pages, not page by page; the owner reads the sources
and confirms the list and the date before `MARKETING_SITE` is on in
production (plan: Decision 3, O2), and the one statement that could read as
a criticism (trips visible to followers by default) is dropped. The guide's
limits section follows what the server enforces (`quotas_enforced()`), not
what it has configured.

### R1-1 — The guide is told to promise that an import stops and can be completed at a limit; main does neither yet
- Trigger: a Free visitor follows the guide and imports a trip past the day or storage limit → every step is still attempted, photos past the limit are dropped silently, while the guide said the import stops and can be completed
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: delivery starts on a main that contains #716; stated in Current state and as U1's prerequisite)

### R1-2 — The limits section follows billing being on, but refusals follow enforcement; the refusal rule was worded wrongly
- Trigger: a visitor reads the guide on a server with billing on and `BILLING_ENFORCE_QUOTAS` unset → the page states refusals that do not happen; on an enforcing server "a memory dated outside the days the plan covers" misdescribes the span rule
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 6 keys on `quotas_enforced()` and states the span rule; acceptance has the billing-on, enforcement-off case)

### R1-3 — "Create a trip covering the dates" matches nothing on screen
- Trigger: a new user follows step 2 and looks for dates when creating the trip → the screen offers a name field and "Create" only
- Scores: trigger=concrete, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 5 and Current state; the Context path to `app_screen.dart` corrected; the creation card's strings pinned by the test)

### R1-4 — "A name with a slash gives 404" cannot pass with a web build
- Trigger: the U1 implementer registers `/site-media/{name}` and tests `/site-media/a/b` with a web build → the request falls to the SPA catch-all and returns the shell with 200
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: the route is `/site-media/{name:path}`; acceptance restated with an encoded `%2e%2e`)

### R1-5 — Screenshot width and height fixed in code before any screenshot exists
- Trigger: the owner drops screenshots at whatever size the captures come out → each `<img>` is rendered with hard-coded dimensions and is stretched; a replaced file stays stale for a day
- Scores: trigger=concrete, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: dimensions are read from the PNG; `Cache-Control: no-cache`)

## Round 2 — 2026-12-08, reviewed at fb53e390 (fixes only)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.
Decided by the orchestrator straight from the REVIEW.md table.

### R2-1 — The guide would say an import stops at a limit; under #716 the trip-length limit does not stop it
- Trigger: a Free visitor on an enforcing server imports a trip longer than the plan's days per trip → the run goes through every step, imports those inside the span and lists the rest, while the guide said it stops; "freeing space" does nothing for that refusal
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 6 and Current state give the two behaviours)

### R2-2 — "A file that is not a PNG is treated as absent" was specified for the guide only
- Trigger: the owner drops a JPEG named `polarsteps-connect.png` → the route serves it and it is listed as indexable while the guide shows no image; the acceptance line could be read either way
- Scores: trigger=plausible, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: the behaviour is left as it is; the acceptance line was made unambiguous anyway (route and indexable list follow existence, the guide follows readability)

## Round 3 — 2026-12-08, reviewed at 1af3193a (fixes only)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.
Decided by the orchestrator straight from the REVIEW.md table.

### R3-1 — Two reworded sentences said an import can stop at the trip count; no request the import makes is checked against it
- Trigger: a Free visitor reads that an import can stop because of the number of trips → that never happens during an import; the count is met when the trip to import into is created
- Scores: trigger=concrete, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Current state and Decision 6). Round cap reached: this two-sentence fix is not re-reviewed on its own; the integrated review reads the guide's text against the code.

## Integrated review, round 1 — 2026-12-08, reviewed at 0e01ed2b (branch against main)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.
Decided by the orchestrator straight from the REVIEW.md table.

Envelope question for the owner: where the code has moved ahead of `legal/privacy.html`,
which one must a marketing page's privacy statements match? I1-1 was decided on the
assumption that a public page claims no more than the published policy and the code
both support.

### I1-1 — The comparison said activity tracks are encrypted and the server cannot read them
- Trigger: a visitor reads the encryption bullet, turns encryption on and imports Strava activities or GPX files → those tracks reach the server in plaintext; the privacy policy says so
- Scores: trigger=concrete, impact=wrong-visible, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (02a738f3): "Optional end-to-end encryption for the memories and journal entries you write", photos not encrypted, link to the privacy policy

### I1-2 — The guide said an import that fills photo storage "stops there"
- Trigger: a Free visitor imports a trip whose photos exceed the storage → the steps are still imported and the photos that do not fit are left out; the guide said the import stops
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in two attempts (02a738f3, then cacc166c after I2-1): the bullet gives both outcomes

### I1-3 — The guide said the result names the skipped steps; the screen gives a count
- Trigger: a Free user imports steps past the trip-length limit and looks for the promised list → one counted line; Details lists only steps that failed with an error
- Scores: trigger=concrete, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (02a738f3)

### I1-4 — The guide stated that Polarsteps has unpublished steps, outside Decision 3's sourced list
- Trigger: a visitor reads the guide → a statement about Polarsteps with no source and no date, which the H10 launch check never covers
- Scores: trigger=concrete, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (02a738f3): "Each step you import becomes a memory…"

### I1-5 — The quoted-name test accepted a literal found anywhere in four Dart files
- Trigger: a developer renames a button whose label also exists on another screen → the test still passes and the guide quotes a name the screen no longer shows
- Scores: trigger=plausible, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: each quoted name is mapped to one Dart file; a quote missing from the map fails the test
- Override: —
- Outcome: guard added (02a738f3); a twin of the same literal inside one file is not told apart

## Integrated review, round 2 — 2026-12-08, reviewed at 02a738f3 (the fix only)

### I2-1 — The reworded storage bullet said the import "goes on importing the steps"; it stops once the account is over its storage
- Trigger: a Free user imports a trip whose photos exceed the storage and the counter ends above the limit (thumbnail bytes, or parallel downloads) → the next post is refused, the run stops and the result says the storage is full, while the guide said the import goes on
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10) by the table
- Revisit when: —
- Guard: —
- Override: orchestrator, to flag to the owner: fixed all the same, as the second attempt of the unit that fixes I1-2 (Fix now, D6). The sentence was that unit's own output and did not yet meet its goal; the change is one bullet and its pinning test.
- Outcome: fixed (cacc166c)

## Integrated review, round 3 — 2026-12-08, reviewed at cacc166c (the fix only)

No findings.

## Delivery

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | The two pages, their content module, routes, media route and tests | Opus | S5 | 1 | no | yes | I1-1, I1-2, I1-3, I1-4, I1-5 |
| U2 | Deployment notes, launch checks, README and env example | Sonnet | — | 2 | no | no (a compose service name) | — |
| FIX1 | Integrated-review fixes I1-1 … I1-5 | Opus | S5 | 2 | no | yes | I2-1 |

Checks: full Python suite at 0e01ed2b, 9410 passed, 39 skipped; the fix unit's page,
site and legal tests passed at cacc166c. No Flutter change.

In U1 the implementer listed three statements about Polarsteps where the plan had
four; the fourth ("free to download, with in-app purchases") was dropped for lack of
a source and the plan was updated.
