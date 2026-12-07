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
