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
