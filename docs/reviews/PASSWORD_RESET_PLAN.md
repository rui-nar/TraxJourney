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

## U1 round 1 — 2026-12-06, reviewed at 6d99e57f (unit U1, before integration)

Triage approved by the owner, 2026-12-06.

Envelope question (to the owner, not triaged):
- EQ3: is an in-process backup restore (POST /api/backup/{date}/restore, no API restart) a supported operation the epoch cache must survive, or is "restart the API after a restore" an accepted operator step? Owner: a restart is expected after a restore.

### U1R1-1 — PUT /auth/me re-mints a token at the new epoch for a session the bump was meant to end
- Trigger: a holder of a stolen token loops PUT /auth/me while the owner changes the password → one request passes the epoch check before the bump, reads the bumped row, and returns a token with the new `sep` → the stolen session survives with a fresh 7-day token
- Scores: trigger=plausible, impact=security, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3, F1) — update_me refuses with the session-ended 401 when the row's epoch differs from the caller's `sep` (default 0); scope amendment: `update_me` in api/auth.py
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (6c066349)

### U1R1-2 — Backup restore without a restart leaves the epoch cache describing the replaced database
- Trigger: admin restores an older backup in process → cached epochs and tombstones are ahead of the restored rows → affected accounts log in then get 401 "Session ended" until restart; a deleted-then-restored account or a reused id stays tombstoned
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D1) — owner answered EQ3: a restart is expected after a restore; docs/ADMIN.md says so
- Revisit when: the owner answers EQ3 that in-process restore is supported, a restore runs on validation or production, or anyone reports "Session ended" or a login loop after a restore
- Guard: —
- Override: —
- Outcome: rejected; docs/ADMIN.md says to restart after a restore (6c066349)

## U1 round 2 — 2026-12-06, reviewed at 6c066349 (U1 fix only)

No findings.

## U2 round 1 — 2026-12-07, reviewed at dc50a2e2 (unit U2, before integration)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.

Envelope question: is a deployment with FORWARDED_ALLOW_IPS unset inside the envelope? Orchestrator default, owner to confirm: no — server config is trusted (E3); setting it is an operator precondition of the reset rate limit (production sets it, docs/DEPLOYMENT_VPS.md).

Delivery note: the iOS association entry (plan U2 Do step 5) was moved to U4 by the orchestrator, as commit 049a8555, because tests/test_apple_app_site_association.py requires the iOS paths to equal the Android manifest's, which U4 changes.

### U2R1-1 — U2's association test stayed behind when the entry moved to U4
- Trigger: the suite runs on feat/693-u2 → test_the_association_file_lists_reset_password fails
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7) — move the test to U4 with the entry
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (cdf6d858 removed it from U2; U4 carries the entry and the expected list, 35cfd775, c906c5fb)

### U2R1-2 — With FORWARDED_ALLOW_IPS blank, the per-IP reset limit is site-wide
- Trigger: a deployment leaves FORWARDED_ALLOW_IPS blank → every request has the gateway's IP → 10 reset requests per hour for everyone, silently
- Scores: trigger=plausible, impact=wrong-visible, detect=logged, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D1) — outside the envelope under the orchestrator's default above; if the owner overturns it, Defer (D10) with a docs note in .env.example and DEPLOYMENT_VPS.md
- Revisit when: —
- Guard: —
- Override: —
- Outcome: rejected

### U2R1-3 — A new password over 72 bytes gets a 500 (bcrypt 5 rejects it)
- Trigger: a user submits a passphrase over 72 bytes on reset (or register, or change-password) → bcrypt raises → 500, the token survives, every retry fails the same
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: a bcrypt ValueError (a 500 on register, change-password or reset-password) appears in the logs or a user reports it, or password rules (plan Decision 8) are taken up — then one 72-byte UTF-8 bound returning 422, shared by all three endpoints
- Guard: —
- Override: —
- Outcome: open

## Integrated round 1 — 2026-12-07, reviewed at b1cbc3af (feature diff vs origin/main 112e0eb1)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.

Envelope question: is a web build served from another origin than the API inside the envelope? CORSMiddleware sets no `expose_headers`, so such a client cannot read `WWW-Authenticate` and never signs out mid-session. Orchestrator default, owner to confirm: no — production web is same-origin and mobile has no CORS; a cross-origin web deployment is D1.

### I1-1 — A stale web tab's sign-out deletes the new session's stored token
- Trigger: a web user changes or resets the password in tab B while tab A is open on the old token → tab A's next request gets the session-ended 401 → `AuthService.logout()` removes the shared `traxjourney_jwt` key → tab B is signed out on its next reload
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: R1-5 is taken up (one fix covers both: remove the stored token only if it still equals the token that got the session-ended 401), or a web user or QA pass is signed out on reload after changing or resetting the password with another tab open
- Guard: —
- Override: —
- Outcome: open

### I1-2 — forgot-password never finds a legacy account whose username has an uppercase letter
- Trigger: a user registered before #110 with a mixed-case address (username stored as typed) asks for a reset → the lowercased address does not equal the stored username → no e-mail, neutral confirmation, log says "no account"
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: the guard fires, or the owner's read-only production query `SELECT count(*) FROM localuser WHERE username <> lower(username) AND username LIKE '%@%.%'` is non-zero
- Guard: when the exact username lookup finds nothing, a `func.lower(LocalUser.username) == address` lookup logs a warning with the account id only (never the address); nothing is sent
- Override: —
- Outcome: guard added (b8ab3df5)

## Integrated round 2 — 2026-12-07, reviewed at b8ab3df5 (the I1-2 guard only)

No findings.

## Delivery

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Session epochs: a stale token gets a session 401; password change and admin reset end other sessions; deletion leaves a tombstone | Opus | S4 | 1 | X3 (scope: tests/conftest.py autouse cache reset) | yes | R2-1, U1R1-1, U1R1-2 |
| U2 | forgot-password and reset-password, hashed tokens, both e-mails, rate limits, privacy policy | Opus | S4 | 1 | X3 (iOS association entry moved to U4) | yes | R1-7, U2R1-1, U2R1-2, U2R1-3, I1-2 |
| U3 | Client signs out on a session 401; Settings keeps the new token after a password change | Opus | S5 | 1 | — | yes | R1-5, I1-1 |
| U4 | "Forgot password?" link, forgot and reset screens, routes, iOS and Android app links | Opus | S5 | 1 | — | yes | R1-6, U2R1-1 |
| F1 | Guard I1-2: log a reset request that matches a legacy mixed-case login | Sonnet | — | 1 | — | yes | — |

Notes:
- Per-unit reviews (§5 point 3): U1 (2 rounds, clean after U1R1-1), U2 (1 round; its Fix now was the association test, settled by moving it to U4). U3 and U4 were not reviewed alone; the integrated review covered them.
- U3 accepted bypass (orchestrator default, owner to confirm): uploads and authenticated image fetches that do not go through `client.dart` do not trigger the mid-session sign-out; a follow-up issue tracks it.
- origin/main gained four migrations (#681, #701) during delivery; the unreleased `a3c9e1f7b254` was re-parented onto `9be3e89ea3b6` at the merge (b1cbc3af), keeping one head.
- `tests/test_android_release_config.py` arrived from main with the merge and pins the Android app-link prefixes; CI caught it, and its expected list gained `/reset-password` (U4 had no way to see it).
- Checks on the integrated branch: full server suite (container vlo-pytest), `alembic heads` (one head, `b5d2f8a1c937`), `flutter analyze` (clean) and `flutter test` (3125 passed).
