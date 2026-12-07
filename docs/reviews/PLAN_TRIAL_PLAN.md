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

## Delivery

Split not shown to the owner before dispatch: silent run (owner's instruction of 2026-12-07).

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Grants and the plan in force | Opus | S4 | | | | |
| U2 | Start the trial at sign-up | Opus | S5 | | | | |
| U3 | An over-plan account cannot add data | Opus | S5 | | | | |
| U4 | `/me` and the admin view report the trial | Opus | S4 | | | | |
| U5 | Trial e-mails | Opus | S5 | | | | |
| U6 | Client: show the trial and the pause | Sonnet | — | | | | |
| U7 | Documentation and terms | Sonnet | — | | | | |
