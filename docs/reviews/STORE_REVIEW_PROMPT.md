# Review ledger — Store review prompt after a successful export (#714)

Subject: the diff of branch `feat/714-store-review` against `origin/main`
(no plan file: a single small unit, delivered directly)
Envelope: REVIEW.md defaults

## Round 1 — 2026-12-08, reviewed at d6c646b9

Triage approved by the orchestrator under the owner's delegation of
2026-12-07; decided straight from the REVIEW.md §5 table, with no triager
run.

Envelope questions, answered by the orchestrator (defaults for the owner to
confirm):

- *On mobile the file is fetched in the browser from the e-mail link; what is
  the success moment in the app?* The status cards: the user dismissing a
  finished poster or video card, or an in-app video download succeeding.
  `/poster` and `/video` do not become app links (that would change the
  manifest and the association file installed builds depend on).
- *Once per patch or per feature version?* Per feature version (`x.y`).

### R1-1 — Two of the three call sites never run in the native apps, so a video export never asks
- Trigger: an Android or iOS user makes a video and opens the e-mail link → the browser page, where the prompt is a no-op; the app's own video card never asks
- Scores: trigger=concrete, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (6121ce51: calls removed from the browser-only download screens; the video card asks)

### R1-2 — The only live prompt fires from a background poll timer with no knowledge of what the user is doing
- Trigger: a mobile user starts a poster and keeps editing; the poll sees "done" → the system sheet opens over a dialog, the keyboard or a map drag
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=M/local, confidence=inferred
- Decision: Fix now (D7) — the fix for R1-1 moves the call sites anyway, so the two are one change: ask on the user's own action on a finished card
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (6121ce51: asked on dismissing a finished card or after an in-app video download, not from the poll)

### R1-3 — No test ties the prompt to the success paths
- Trigger: a maintainer moves a call into a failure branch or deletes it → every test passes
- Scores: trigger=plausible, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: card tests with a counting fake of the `storeReview` global: success → one call, failure → none
- Override: —
- Outcome: guard added (6121ce51: poster and video card tests)

## Round 2 — 2026-12-08, reviewed at 6121ce51 (fixes only)

No findings.

Envelope question, answered by the orchestrator: validation builds
(`APP_VERSION=validation-<sha>`) do not parse as a version and so never show
the prompt. Left as it is: a validation build asking on every commit is worse
than not asking, and the system prompt cannot be exercised reliably outside a
store install anyway. The first real exercise of the prompt is a store
release (noted for the owner).

## Round 3 — 2026-12-08, reviewed at 36b96b01 (the plugin replaced by the project's own platform channel)

CI's Android build could not build `in_app_review` 2.0.12 under AGP 9.3.1
with built-in Kotlin, so the plugin was replaced by a `MethodChannel`
(`traxjourney/store_review`) with native code in `MainActivity.kt` and
`AppDelegate.swift`.

No findings. Two things the reviewer could not settle by reading, both left
to CI's Android compile and release build: that the Play review library
exposes the `Task` type the Kotlin uses, and that no plugin pulls the old
monolithic Play Core (duplicate classes).
