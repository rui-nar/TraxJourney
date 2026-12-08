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
