# Review ledger — Self-service password reset (#693)

Subject: docs/plans/PASSWORD_RESET_PLAN.md (branch feat/693-password-reset)
Envelope: plan section "Review envelope" (REVIEW.md defaults plus three additions)

## Round 1 — 2026-12-06, reviewed at 2d747beb

Triage approved by the owner, 2026-12-06.

Envelope questions (to the owner, not triaged):
- EQ1: non-enumeration for the whole auth surface (register answers 409 for a taken username) or for forgot-password only? Owner: forgot-password only; register revealing taken addresses is accepted.
- EQ2: installed builds drop the token change-password returns on the Settings path; acceptable that a Settings password change signs such a device out? Owner: acceptable.

### R1-1 — Epoch cache miss-load can overwrite a concurrent bump
- Trigger: a reset/change/admin reset commits while another request for that account is on its first cache miss → the miss stores the old epoch after remember() stored the new one → pre-reset tokens accepted again until restart
- Scores: trigger=plausible, impact=security, detect=silent, later=cheap, fix=S/local, confidence=verified (triage)
- Decision: Fix now (D3, F1)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in the plan)

### R1-2 — Account deletion never evicts the epoch cache
- Trigger: account deleted from one device → that request cached the epoch → another device's token keeps passing until restart or exp; the plan claims the opposite and its test can pass vacuously
- Scores: trigger=concrete, impact=security, detect=silent, later=cheap, fix=S/shared, confidence=verified
- Decision: Fix now (D3, F1)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in the plan)

### R1-3 — forgot-password writes the token in the request for local accounts only, so timing enumerates them
- Trigger: caller times forgot-password responses → local accounts pay a DELETE/INSERT/commit, others only SELECTs → registered password accounts identifiable
- Scores: trigger=plausible, impact=security, detect=silent, later=cheap, fix=S/local, confidence=verified (triage)
- Decision: Reject (D1) — owner answered EQ1 "forgot-password only": register already reveals registered addresses, so response-time enumeration is outside the envelope
- Revisit when: —
- Guard: —
- Override: —
- Outcome: open

### R1-4 — Settings password change discards the returned token, so the epoch bump signs that device out
- Trigger: user changes password in Settings → server bumps the epoch, client keeps the old token → every later request 401s; contradicts the DoD
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6) — store the token in settings_screen.dart (add to a client unit's scope); EQ2 decides installed builds
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in the plan)

### R1-5 — Session-ended callback doesn't check the 401 came on the current token
- Trigger: a request on the pre-bump token is in flight when change/reset stores the new token → its 401 fires logout → the new token is cleared
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: a user or QA pass is signed out right after a successful change or reset, or a U3/U4 test shows a late 401 on the old token clearing the new one
- Guard: —
- Override: —
- Outcome: open

### R1-6 — iOS association entry routes the reset link into installed builds without the route
- Trigger: iOS user on a pre-change build taps the reset link → app opens, old router sends a signed-out user to login → link unusable
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: an iOS build without the /reset-password route is installed by anyone other than the owner when this deploys (then D6, fix now: keep the path out of the association file until a build with the route ships)
- Guard: —
- Override: —
- Outcome: open

### R1-7 — Rate limiter keys grow without bound on an unauthenticated endpoint
- Trigger: caller floods forgot-password with distinct long address strings from rotating IPs → each adds a never-removed key → memory grows until restart
- Scores: trigger=plausible, impact=wrong-visible (triage corrected: an outage at worst), detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Guard (D9)
- Revisit when: —
- Guard: warn (never the keys) when the password-reset limiter passes each 10,000 keys, with the count and largest key length; U2 owns its own KeyedRateLimiter(3, 3600) with reset()
- Override: —
- Outcome: guard added (in the plan, U2)

## Round 2 — 2026-12-06, reviewed at c71526ea (round-1 fixes only)

Triage approved by the owner, 2026-12-06.

### R2-1 — forget() leaves no trace, so a late cache store puts a deleted account back
- Trigger: an account is deleted while its other device's first request since restart is on a cache miss (or a remember() lands just after forget()) → the miss stores the epoch it read before the deletion → the deleted account's token passes until restart or exp
- Scores: trigger=plausible, impact=security, detect=silent, later=cheap, fix=S/local, confidence=verified (triage)
- Decision: Fix now (D3, F1) — forget() leaves a tombstone a miss or remember() cannot overwrite (ids are never reused); test a store after forget()
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in the plan)

## Round 3 — 2026-12-06, reviewed at 484f0c0e (round-2 fix only)

No findings.
