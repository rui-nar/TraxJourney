# Review ledger — Trial of a paid plan for new accounts (#718)

Subject: docs/plans/PLAN_TRIAL_PLAN.md
Envelope: the plan's "Review envelope" section, plus REVIEW.md defaults

## Round 1 — 2026-12-07, reviewed at 270ef4c0

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.

Envelope questions, answered by the orchestrator (owner to confirm) and written
into the plan's envelope: trial e-mails go to unverified addresses like other
account e-mails; either enforcement mode may be live when the first trials end.

### R1-1 — A subscriber whose paid tier is weaker than the running trial sees the trial tier as current and cannot change plan on the web
- Trigger: a new user buys Tier 1 through Stripe during the Tier 2 trial, opens the plan page on the web → Tier 2 is marked current with no button; "Choose Tier 1" gets 409 already_on_plan and an error
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: `/me` gains `subscribed_plan`; U6 step 4 and acceptance)

### R1-2 — The trial-ended e-mail can announce a pause that does not happen
- Trigger: a server with quotas not enforced, or a Tier 1 subscriber holding 2 trips, reaches the end of a trial → the e-mail says adding is paused but nothing is refused
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: one rule `over_plan.reasons` in U1, used by U3, U4 and U5; U5 step 6 gated on enforcement and the plan in force)

### R1-3 — An account over its plan only by trip length gets no notice, and the wording talks about trips
- Trigger: a user imports one 60-day trip during the trial; the trial ends → `over_plan` is false, no notice, yet every add to that trip is refused, with a message about trips
- Scores: trigger=concrete, impact=wrong-visible (triager, from degraded-ux), detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: `over_plan_reasons` includes `trip_days`; one message per resource in U3; notice and e-mail name the reasons)

### R1-4 — Most routes U3 starts refusing have no upgrade prompt in the client; a Polarsteps import shows the raw 402 body
- Trigger: an ex-trial user over the Free plan adds a memory, journal entry, segment, encounter or person → an error banner and no plan offer; a Polarsteps import lists each step as failed with the raw exception text
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Defer (D8)
- Revisit when: #716 is delivered (it gives every quota refusal the upgrade sheet), and in any case before `BILLING_ENFORCE_QUOTAS` is on in production
- Guard: —
- Override: —
- Outcome: open (the Definition of done no longer promises the offer; #716 carries it)

### R1-5 — `TRIAL_DAYS=0` silences the notices for trials already running
- Trigger: the owner sets `TRIAL_DAYS=0` while accounts are mid-trial → they keep the plan until `ends_at`, then drop to Free with neither e-mail
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: one WARNING per sweep counting the trials that will get no notice (U5 step 1), with a test
- Override: —
- Outcome: guard added (in the plan; lands with U5)

### R1-6 — U4's Scope stops at `_billing_fields`, but the grants query belongs in its two callers
- Trigger: the U4 implementer follows the Scope line → stops under X3 or edits outside the bound
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U4 Scope names `stats` and `search_users`)

## Round 2 — 2026-12-07, reviewed at 12699335 (the round 1 fixes)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.

### R2-1 — The upgrade sheet sends a subscriber on a trial to checkout, which refuses
- Trigger: a user with a live Tier 1 subscription during the Tier 2 trial hits a limit and taps a plan in the upgrade sheet → "Could not start checkout" on every tile
- Scores: trigger=concrete (triager, from plausible), impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: the 402 body carries `subscribed` instead of `on_trial`; U1 step 5, U6 step 3)

### R2-2 — "Current card is subscribedPlan" un-marks an admin-granted plan and offers to sell it
- Trigger: an account comped to Tier 3 with no subscription opens the plan page → no card is current and "Choose Tier 3" starts a paid checkout
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U6 step 4 applies only while `trialGrantsPlan`)

### R2-3 — `subscribed_plan` absent on an older server defaults to "free"
- Trigger: a client with U6 talks to a server without U4; a live subscriber opens the plan page → offered the plan they already have, 409
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: a rollback past U4 is planned while U6 clients are live, or a mobile build with U6 ships before the server
- Guard: —
- Override: —
- Outcome: never happened (the R2-2 fix removes the case: without `trial_grants_plan` the old rule applies)

### R2-4 — U3 acceptance asks every message to name numbers, but the storage message had none
- Trigger: the U3 implementer cannot write the test for the storage message
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: the storage message names used and limit)

### R2-5 — Decision 8 still quoted the old over-plan notice
- Trigger: the U6 or U7 implementer reads Decision 8 and follows the text Decision 6 forbids
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 8 points at U6 step 5)

## Round 3 — 2026-12-07, reviewed at 43514a40 (the round 2 fixes)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.
No Fix now decision: the plan review stops here (§6).

### R3-1 — The 402's `subscribed` describes the trip owner, but the upgrade sheet uses it for the caller's purchase flow
- Trigger: a companion with their own live subscription adds to a shared trip whose owner is over plan on a plan the owner does not pay for → the sheet goes to checkout, which refuses the companion's own subscription
- Scores: trigger=plausible, impact=wrong-visible (triager, from degraded-ux), detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: #716 reworks the upgrade sheet (tell a non-owner the limit is the owner's); a companion reports a failed checkout on a shared trip; in any case before `BILLING_ENFORCE_QUOTAS` is on in production
- Guard: —
- Override: —
- Outcome: open

## Unit review U1 — 2026-12-08, reviewed at 5a74d145 (diff from 02e33741)

DELIVERY.md §5 point 3 (a migration and stored data). Triage approved by the
orchestrator under the owner's delegation of 2026-12-07; decided straight
from the REVIEW.md §5 table, with no triager run.

### U1R1-1 — `over_plan.reasons` with the default plan measures a billing-off account against Tier 3's storage limit, not as unlimited
- Trigger: a future caller invokes `reasons(sess, owner_id)` without checking billing first, on a self-hosted server holding more than 50 GB → a pause that Decision 10 says must not exist. No current or planned caller does (U3, U4 and U5 all gate first)
- Scores: trigger=theoretical, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: —

### U1R1-2 — `resolve_plan`'s `from_trial` depends on row order when two live grants of different sources tie on plan
- Trigger: once #717 adds a referral grant, an account with a live trial and a live referral grant of the same plan gets `from_trial` true or false by row order. Nothing creates a non-trial grant today
- Scores: trigger=theoretical, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: — (noted on #717 for whoever adds a second grant source)

## Unit review U2 — 2026-12-08, reviewed at bc0decf3 (diff from 4d1e5c07)

DELIVERY.md §5 point 3 (authentication and stored data). Triage approved by
the orchestrator under the owner's delegation of 2026-12-07; decided straight
from the REVIEW.md §5 table, with no triager run.

### U2R1-1 — A registration interrupted between its two commits can only be finished through the legacy login branch, which grants no trial
- Trigger: a new user registers while the API restarts or the profile insert times out on the write lock → the LocalUser survives, the retry gets 409, they sign in, the legacy branch creates the profile with no trial and nothing logged
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: a WARNING (account id only) in `login`'s legacy branch when billing is on and trials are configured, with a test
- Override: —
- Outcome: guard added (87af5914)

### U2R1-2 — No test fails if the trial is started on the Google or Apple sign-in path for an existing account without one
- Trigger: a later edit moves `_start_trial` out of the create branch → every pre-existing account gets a trial at its next sign-in and the suite stays green. No current code does this
- Scores: trigger=theoretical, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: —

## Integrated review, round 1 — 2026-12-08, reviewed at bae95d6d (diff against origin/main)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07; decided straight from the REVIEW.md §5 table, with no triager
run.

Envelope questions, answered by the orchestrator:

- *Trials of three days or less send the reminder at sign-up.* A short trial
  is a supported setting (LAUNCH_QA uses one): such a trial now gets no
  reminder (fix unit F2).
- *A plan drop while a multi-request client flow is running* (a Polarsteps
  import, a photo re-sync across the trial's last instant): outside the
  envelope, accepted like the storage equivalent.
- *The replace-import exemption is not limited to restoring.* Accepted as an
  honour rule under E2; written into Decision 6 and BILLING.md. Orchestrator
  default, owner to confirm.
- *A companion refused on an over-plan owner's trip gets the owner's wording
  and a purchase offer that would not lift the refusal.* Same deferral as
  R3-1, to #716; to be settled before `BILLING_ENFORCE_QUOTAS` is on in
  production.

### I1-1 — The trips-screen notice is read once and never refreshed
- Trigger: an ex-trial user over plan deletes trips on the trips screen, or buys a plan and comes back → the notice still says adding is paused
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (e9f9bd2f, unit F1)

### I1-2 — A trip-length-only reason is announced as an account-wide pause, but only the long trip is paused
- Trigger: a user with one too-long trip and room on trips and storage → the app and the "ended" e-mail say adding is paused for the account while adding to other trips works
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (e9f9bd2f client, 344662d0 e-mail and field descriptions; units F1, F2)

### I1-3 — BILLING.md lists new-trip imports under the over-plan check, but the code exempts them and trip creation
- Trigger: the owner or an operator reads BILLING.md → concludes an account over on storage cannot create or import a trip; the server accepts it
- Scores: trigger=concrete, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (344662d0 BILLING.md; plan Decision 6). `legal/terms.html` stays stricter than the code ("you cannot add … imports"): harmless to the user, left for the owner's review of the draft wording (O5)

## Integrated review, round 2 — 2026-12-08, reviewed at d5efb560 (the round 1 fixes)

Triage approved by the orchestrator under the owner's delegation of
2026-12-07; decided straight from the REVIEW.md §5 table.

### I2-1 — The trips-screen notice stays stale when the plan is changed through Settings, or after a replace import
- Trigger: an over-plan user opens Settings from the trips screen, buys a plan that covers the account and goes back → the notice still says adding is paused
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (223b5ade: the screen re-reads after any page it pushed closes and after an import)

### I2-2 — No test exercises "the list arrives after the notice is mounted"
- Trigger: a later edit removes the guard → two reads of `/api/billing/me` on every cold open, suite green. No current code does this
- Scores: trigger=theoretical, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: — (the test was added with the I2-1 fix all the same, 223b5ade)

## Integrated review, round 3 — 2026-12-08, reviewed at 08c5d3e3 (the I2-1 fix)

No findings. The review stops here (§6).

## Delivery

Split not shown to the owner before dispatch: silent run (owner's instruction of 2026-12-07).

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Grants and the plan in force | Opus | S4 | 1 | no | yes | U1R1-1, U1R1-2 (both rejected) |
| U2 | Start the trial at sign-up | Opus | S5 | 1 (+ guard commit) | no | yes | U2R1-1 (guard), U2R1-2 (rejected) |
| U3 | An over-plan account cannot add data | Opus | S5 | 2 | escalated twice to the orchestrator (existing tests encoding the old rule; restore exemption) | yes | I1-2, I1-3 |
| U4 | `/me` and the admin view report the trial | Opus | S4 | 1 | no | yes | — |
| U5 | Trial e-mails | Opus | S5 | 1 | no | yes | — |
| U6 | Client: show the trial and the pause | Sonnet | — | 1 (+ formatting commit) | no | yes; `plan_picker.dart` accepted as a scope extension | I1-1, I1-2 |
| U7 | Documentation and terms | Sonnet | — | 1 | no | no: one overstatement, fixed in F2 | I1-3 |
| F1 | Fix: notice refresh, trip-scoped wording (client) | Sonnet | — | 2 (second for I2-1) | no | yes | I2-1 |
| F2 | Fix: e-mail wording, short trials, BILLING.md | Sonnet | — | 1 | no | yes | — |

Checks on the integrated branch (bae95d6d, before the fix units): full Python
suite 9133 passed, 39 skipped; `flutter analyze` clean; `flutter test` 3301
passed. Single Alembic head `c8e1a4d7f2b6`. U5's and U2's unit-level models
were Opus as routed; no model escalation was needed.
After the fix units: `flutter analyze` clean and `flutter test` 3311 passed (F1's tree); the trial's Python test files pass on the merged branch.
