# Review ledger — Admin funnel: sign-up → first trip → export → paid (#715)

Subject: docs/plans/ADMIN_FUNNEL_PLAN.md
Envelope: the plan's "Review envelope" section, plus REVIEW.md defaults

## Round 1 — 2026-12-08, reviewed at b7ee20c6

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table.

Envelope questions, answered by the orchestrator:

- *Does a frozen week with one or two sign-ups, kept after those accounts
  are deleted, still count as "totals not linked to an account"?* Treated
  as a total: the row names no account and no exact date. Added to the
  plan's Open decision O1 for the owner, who owns the policy wording.
- *Is a freeze job that keeps failing while the API runs inside the
  envelope?* Yes. A closed week still unfrozen after two days is reported
  `late`.

### R1-1 — A trip created inside the window and deleted before the freeze is not counted as a first trip
- Trigger: a new user creates a trip, deletes it and has no other when the week is frozen → the week's first-trip count leaves them out, and a pending week's count can go down
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 3, envelope, U1 acceptance and U3 state it; recording deleted trips is ruled out by the issue's "nothing new recorded")

### R1-2 — "First seen" is false for Stripe subscriptions copied by the store_subscription migration
- Trigger: an account that subscribed before migration 9be3e89ea3b6 and got a later webhook → its week is frozen without it in `paid`
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Guard (D9)
- Revisit when: —
- Guard: such weeks are frozen `late`; the late note and the admin guide say paid starts before that migration may be low
- Override: —
- Outcome: guard added (plan: Decision 5, U3)

### R1-3 — Accounts older than the `created_at` column have sign-up time 0 and get frozen as a week of 1969
- Trigger: the freeze job's first run on a database with such accounts → a `funnel_cohort` row for 1969-12-29 is stored for good
- Scores: trigger=plausible, impact=cosmetic, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Guard (D9)
- Revisit when: —
- Guard: accounts with `created_at <= 0` are in no cohort; `weeks` means calendar weeks; U1 acceptance covers both
- Override: —
- Outcome: guard added (plan: Decisions 1 and 6, U1 acceptance)

## Round 2 — 2026-12-08, reviewed at 393455b9 (fixes only)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table.

### R2-1 — The "closed and still unfrozen after two days" rule marks every empty closed week as late, for good
- Trigger: the admin opens the card when a listed week has no sign-up → it is never frozen, so it is `late` on every read
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 5 and U1 acceptance — only a week with sign-ups can be late)

### R2-2 — The R1-2 guard only covers weeks frozen late
- Trigger: an account signs up shortly before the store-subscription migration and its row is touched after day 21 → its week is frozen on time without it in `paid`, with no flag
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Guard (D9)
- Revisit when: —
- Guard: the admin guide states the caveat for any week whose sign-ups predate the migration, late or not
- Override: —
- Outcome: guard added (plan: Decision 5, U3)

### R2-3 — The U2 implementer is not given what the late note must say
- Trigger: the U2 implementer builds the card from Decisions 6 and 7 → a generic "late" label
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: done anyway as the missing half of R1-2's guard, which already required the note to say it (plan: Decision 7, U2 acceptance)

## Round 3 — 2026-12-08, reviewed at 6be48c5c (fixes only)

No findings.

## Unit review U1 — 2026-12-08, reviewed at 7d6f472e (unit/715-u1)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table.

### U1R1-1 — A week is frozen the moment it closes, so an export or payment still in flight is left out for good
- Trigger: a user who signed up late on a Sunday requests a video in the last hour of their window and it is still running when the freeze job runs → the week is frozen without them in `exported`, not marked late
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: a week closes one day after its last window ends (`FUNNEL_GRACE_DAYS`), and `late` starts one day after closing so that the poster retention is still respected; tests for the grace day and for a job finishing after the window
- Override: —
- Outcome: guard added (74acc1f1); the fix commit was re-reviewed on its own with no findings

## Integrated review I1 — 2026-12-08, reviewed at 6fb3e1d1 (feat/715-admin-funnel against origin/main)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table.

### I1-1 — No test pins that the hourly freeze job is registered
- Trigger: a later developer removes or renames the scheduler registration of `freeze_job` → weeks stop being frozen and no test fails
- Scores: trigger=theoretical, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: —

## Delivery

Split not shown to the owner before dispatch: silent run (owner's instruction of 2026-12-07).

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Funnel cohorts on the server: table, freeze job, report route | Opus | S4 | 1 (+ guard commit) | once to the orchestrator ("paid" would have counted store trials; decided: `trialing` is excluded) | yes | U1R1-1 (guard), I1-1 (rejected) |
| U2 | The Funnel card in the admin screen | Sonnet | — | 1 | no | yes | — |
| U3 | Admin guide | Sonnet | — | 1 | no | yes | — |

Checks on the integrated branch (6fb3e1d1): full Python suite 9185 passed,
39 skipped; `flutter analyze` clean; `flutter test` 3317 passed. The
migration `d3f7b2a9c541` sits on `c8e1a4d7f2b6`.
