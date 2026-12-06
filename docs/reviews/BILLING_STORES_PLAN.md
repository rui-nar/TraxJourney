# Review ledger — One plan, three stores (#482, #581)

Subject: docs/plans/BILLING_STORES_PLAN.md
Envelope: plan section "Review envelope" + REVIEW.md defaults

## Round 1 — 2026-10-17, reviewed at 7ee461e2 + uncommitted plan draft

### R1-1 — Checkout expiry does not cover the first purchase
- Trigger: a user with no Stripe customer opens /checkout in two tabs and pays both → two subscriptions and two Stripe customers on one account
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/shared, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R1-2 — /me does not say whether the Stripe portal exists
- Trigger: an App Store subscriber with no Stripe customer opens the web plan page → "Manage billing" shows, /portal answers 409, generic error
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R1-3 — store_account_token never minted for an account without a subscription row
- Trigger: a new user opens the plan page on iOS → /me reports token "" → the purchase carries no token; a notification before the client call matches nothing
- Scores: trigger=concrete, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R1-4 — Play purchases acknowledged only on the client route
- Trigger: a user buys on Android, the app is killed before /play/purchases, and the phone is not reopened for three days → Google refunds and revokes the purchase
- Scores: trigger=plausible, impact=wrong-visible, detect=logged, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — a few lines, and an unasked refund must not ship at v1; D13 claimed a guarantee the plan did not keep
- Outcome: fixed

### R1-5 — iOS deployment target 13.0, StoreKit 2 needs 15
- Trigger: a user on iOS 13/14 buys → StoreKit 1 receipt, server answers 400, paid with no plan
- Scores: trigger=concrete, impact=wrong-visible, detect=logged, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R1-6 — A canceled-but-granting Stripe row of a higher tier hides a live store row
- Trigger: a user's Stripe Tier 3 is cancelled immediately (still granting), they buy Tier 1 in the App Store → web shows Stripe tiles; tapping one gives a generic checkout error
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: /checkout answers 409 subscribed_elsewhere to an account whose governing row is Stripe; a user reports a checkout error while holding a store subscription
- Guard: —
- Override: —
- Outcome: open

### R1-7 — No subscription disclosure on the store purchase screens
- Trigger: the owner submits the iOS build → App Review rejects under 3.1.2 (price per period, auto-renewal, Terms and Privacy links missing)
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R1-8 — U7 depends on U6 in the same wave
- Trigger: the orchestrator runs U7 in parallel with U6 → docs written against unintegrated code; acceptance cannot be checked
- Scores: trigger=concrete, impact=maintainability, detect=logged, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R1-9 — Unit format slips (U7 lacks X3; U4 points at the wrong precedent)
- Trigger: the U7 implementer needs a file outside Scope and has no instruction to stop; the U4 implementer looks in src/auth/ for google-auth verification and finds none
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

## Round 2 — 2026-10-18, reviewed at 7ee461e2 + uncommitted plan (round 1 fixes)

### R2-1 — Pre-checkout customer makes "Manage billing" show for accounts that never paid
- Trigger: a Free user opens web checkout and leaves without paying → the customer is already stored, portal_available is true, "Manage billing" opens an empty portal
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R2-2 — "Manage billing" not restricted to web
- Trigger: a web subscriber opens the iOS plan page → "Manage billing" launches the Stripe portal, against D9 and App Review 3.1.1
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R2-3 — U2 names a Podfile that does not exist
- Trigger: the U2 implementer finds no Podfile, stops or hand-writes one → breaks the next iOS build
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R2-4 — /me can create a row for an account deleted under it
- Trigger: the account is deleted on one device while another calls /me → an orphan subscription row with an unused token
- Scores: trigger=plausible, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: under the lock, check the account exists; if not, log WARNING and roll back
- Override: —
- Outcome: guard added

## Round 3 — 2026-10-18, reviewed at 7ee461e2 + uncommitted plan (round 2 fixes)

No findings. The review stops here (REVIEW.md §6).

## Unit U1 review, round 1 — 2026-10-18, reviewed at feat/bs-u1 289ad0b2 (diff from f0c414be)

### U1R1-1 — A released schedule no longer clears the pending downgrade
- Trigger: a subscriber with a scheduled downgrade; the schedule is released in Stripe → the event carries no `subscription` (moved to `released_subscription`) → dropped → /me keeps promising a tier change Stripe will not make
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### U1R1-2 — /change-plan compares with the governing plan, not the live subscription being changed
- Trigger: Tier 3 goes unpaid (still granting), user buys Tier 1, asks to upgrade to Tier 3 → 409 already_on_plan
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — a one-line comparison against the subscription being changed
- Outcome: fixed

### U1R1-3 — Two first events of a dashboard-created subscription race to insert the same row
- Trigger: support creates a subscription in the dashboard → created and updated arrive together with no account lock → IntegrityError, 500, Stripe redelivers
- Scores: trigger=plausible, impact=degraded-ux, detect=logged, later=cheap, fix=S/shared, confidence=verified
- Decision: Defer (D10)
- Revisit when: an IntegrityError on store_subscription (store, external_id) appears in webhook logs, or dashboard-created subscriptions become routine
- Guard: —
- Override: —
- Outcome: open

### U1R1-4 — Deleting an account with only an abandoned checkout needs Stripe and says "paid plan"
- Trigger: a Free user abandons a checkout, later deletes the account while Stripe is unreachable → 502 mentioning a paid plan
- Scores: trigger=plausible, impact=cosmetic (triager; reviewer said degraded-ux), detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a user complains the deletion mentions a plan they never had, or deletion 502s appear for accounts with no Stripe subscription row
- Guard: —
- Override: —
- Outcome: open

## Unit U1 review, round 2 — 2026-10-18, reviewed at feat/bs-u1 56d0efb8 (diff from 289ad0b2)

### U1R2-1 — A late-delivered schedule event erases a newer schedule's pending change
- Trigger: a subscriber cancels a scheduled downgrade while the API is restarting → released(A) is retried by Stripe after the user schedules a new downgrade B → the retry clears B's pending plan → /me shows nothing pending while Stripe downgrades at period end
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: — (user approved Fix now, 2026-10-19)
- Outcome: fixed (714fe47d), reopened by U1R3-1/U1R3-2

## Unit U1 review, round 3 — 2026-10-19, reviewed at feat/bs-u1 714fe47d (diff from 56d0efb8)

### U1R3-1 — The schedule-id guard refuses the newer schedule while the stale one is on record
- Trigger: downgrade A pending; user cancels during an API restart (released(A) queued) → schedules B → B's events are refused → the released(A) retry clears pending → /me shows nothing while Stripe downgrades to B
- Scores: trigger=plausible, impact=silent-wrong, detect=logged, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (12a2d229)

### U1R3-2 — A stale schedule revived after its release blocks every later schedule
- Trigger: created(A) fails during a restart and is queued → user cancels A → the created(A) retry sets A's pending change → every later schedule B is refused until the plan moves
- Scores: trigger=plausible, impact=silent-wrong, detect=logged, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (12a2d229)

Same root cause as each other: the row cannot tell which schedule Stripe has attached now. Round 3 is the cap (REVIEW.md §6).

User, 2026-10-19: fix by re-reading the subscription's current schedule from Stripe on every schedule event (the event is only a signal; a later-started fetch wins), replacing the schedule-id guard; and a fourth unit-review round on that fix.

## Unit U1 review, round 4 (asked for by the user) — 2026-10-19, reviewed at feat/bs-u1 12a2d229 (diff from 714fe47d)

U1R3-1 and U1R3-2 confirmed closed (the reviewer traced both sequences and all 720 orderings in the tests). Lock discipline and the Stripe SDK reading checked, no finding.

### U1R4-1 — A plan move does not advance schedule_checked_at
- Trigger: a schedule read starts just before a scheduled downgrade takes effect; the plan-move event lands first → the read restores a pending change dated in the past, shown in /me's per-subscription list until the transition's own schedule event re-reads
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — stamp schedule_checked_at on a plan move
- Outcome: fixed (44008245, by decoupling)

### U1R4-2 — docs/BILLING.md still documents the removed apply_schedule
- Trigger: a maintainer reads "How it holds together" and finds a function that no longer exists, and no word that schedule events are re-read from Stripe
- Scores: trigger=concrete, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (2d1c4981)

## Unit U1 review, round 5 (asked for by the user) — 2026-10-19, reviewed at feat/bs-u1 2d1c4981 (diff from 12a2d229)

### U1R5-1 — The plan-move stamp uses arrival time, so a late plan-move event wipes a newer schedule's pending change
- Trigger: a subscriber upgrades while the API restarts (the update is queued), then schedules a downgrade; the read records it; the retried upgrade lands as a plan move → pending cleared and stamped → the correct read is refused → /me shows nothing pending while Stripe downgrades at period end
- Scores: trigger=plausible, impact=silent-wrong, detect=logged, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (44008245)

User, 2026-10-19: decouple — pending is written only by the Stripe schedule read; subscription events never clear it; the U1R4-1 stamp is removed; /me shows a pending change only while its date is in the future and its tier differs from the current plan. One short review round after.

## Unit U1 review, round 6 (asked for by the user) — 2026-10-19, reviewed at feat/bs-u1 44008245 (diff from 2d1c4981)

No findings. U1R5-1 and U1R4-1 confirmed closed; no other reader shows or acts on a stored pending change unfiltered. Unit review closed.

## Unit U3 review, round 1 — 2026-10-20, reviewed at feat/bs-u3 921e76f3 (diff from 122f7ec4)

The re-read-on-notification deviation (notifications are a signal; status is read from the App Store Server API) raised no finding.

### U3R1-1 — A non-"good" OCSP answer turns a genuine purchase into a 400 logged as a refusal
- Trigger: a user buys on iOS while Apple's OCSP responder answers tryLater/unauthorized or a malformed 200 → 400 "Invalid transaction", WARNING "refused"; the purchase lands only on the next app launch
- Scores: trigger=plausible, impact=degraded-ux, detect=logged, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — an odd OCSP answer becomes a retry (502), not a refusal
- Outcome: fixed (1eac8799)

### U4R1-1 — The push's OIDC check fetches Google's certificates on the event loop
- Trigger: every Pub/Sub push → the certificate fetch runs on the event loop before the threadpool → every async route waits one HTTPS round trip (up to 120 s if Google is slow)
- Scores: trigger=concrete (triager; reviewer said plausible), impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (7a3570d8)

### U4R1-2 — A second acknowledge refused by Google becomes a 502 on a successful purchase
- Trigger: the client route and the purchase push both read PENDING and both acknowledge; the second is refused → the app gets 502 for a recorded, charged purchase; the plan shows after the next launch
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — a refused second acknowledge re-reads the purchase; already acknowledged counts as success
- Outcome: fixed (7a3570d8)

### U4R1-3 — Nothing sets the Pub/Sub push ack deadline above the handler's worst case
- Trigger: the push subscription keeps the 10 s default; a slow Google read exceeds it → Pub/Sub redelivers while the first handler runs → redundant reads and acknowledges
- Scores: trigger=plausible, impact=degraded-ux, detect=logged, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — documentation only: U7 adds "set the push subscription ack deadline to 60 s" to the Play owner steps
- Outcome: open

## Unit U4 review, round 2 — 2026-10-22, reviewed at feat/bs-u4 7a3570d8 (diff from 7160f645)

U4R1-1 and U4R1-2 confirmed closed (timeout reaches the certificate fetch; a refused acknowledge on a still-pending purchase stays 502).

### U4R2-1 — The push body is read before authentication with no size bound for non-JSON content types
- Trigger: an anonymous POST to /api/billing/play/notifications with Content-Type text/plain and an endless body → the single API process buffers it until out of memory → every user's request fails while it restarts
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (44184a46, ef3af320)

Noted outside this subject: the Stripe webhook (api/billing.py) reads its body the same way. User, 2026-10-22: fix it in this delivery — added to U6.

## Unit U3 review, round 2 — 2026-10-22, reviewed at feat/bs-u3 1eac8799 (diff from 921e76f3)

No findings. U3R1-1 confirmed closed; the offline re-check can only refuse or answer 502, never verify. A revoked or since-expired Apple signing certificate now answers 502 instead of 400: judged theoretical (needs an Apple key compromise or a stale cached JWS) and only a retry, never a write. Unit review closed.

## Unit U4 review, round 3 — 2026-10-22, reviewed at feat/bs-u4 ef3af320 (diff from 7a3570d8)

No findings. U4R2-1 confirmed closed. Unit review closed.

## Unit U6 review, round 1 — 2026-10-22, reviewed at feat/bs-u6 a9428720 (diff from bea5602c)

The `stops` field added to billing_changed (a Play row that will not renew never refuses the deletion) raised no finding.

### U6R1-1 — A Play subscription restored mid-deletion is invisible to billing_changed
- Trigger: the user taps Resubscribe in the Play Store between the deletion's cancel and its lock → the row's state equals the settled one → the account is deleted while Play renews; later pushes are logged at INFO "matches no account"
- Scores: trigger=plausible (triager; reviewer said theoretical), impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=inferred
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — after the deletion commits, re-read each Play purchase it cancelled (outside the lock) and cancel again any that renews, WARNING; a Play push matching no account that is in force and renewing logs WARNING
- Outcome: fixed (d4a1b2d1)

### U6R1-2 — Stripe refusals say "nothing was cancelled" after Play was already cancelled
- Trigger: an account with a Play subscription and a Stripe contract in its window is deleted while Stripe is unreachable → Play renewal already stopped, then 502 "nothing was cancelled"
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — when Play subscriptions were cancelled, the Stripe refusals say so
- Outcome: fixed (d4a1b2d1)

Envelope question raised to the owner: should the Android delete dialog also warn that the Play subscription is cancelled at Google and must not be restored? User, 2026-10-22: yes — fix unit F1 (client) in wave 4.

## Unit U6 review, round 2 — 2026-10-22, reviewed at feat/bs-u6 d4a1b2d1 (diff from a9428720)

### U6R2-1 — The post-commit Play re-check can push a slow deletion past the app's 30 s timeout
- Trigger: Google's API is slow (10-15 s a call) → the re-check runs on the request thread after the commit → DELETE exceeds 30 s → the app shows the deletion failed although the account is gone; a retry answers 404
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — run the re-check after the response, in a background thread
- Outcome: fixed (1f9e4ba9)

### U6R2-2 — "Your Google Play subscription was cancelled" when nothing was cancelled
- Trigger: a cached-active Play row whose purchase already ended, plus a Stripe contract, deleted while Stripe is unreachable → the 502 says Play was cancelled
- Scores: trigger=plausible, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — say Play was cancelled only when a cancel went through
- Outcome: fixed (1f9e4ba9)

Envelope question raised to the owner: one Play app has one RTDN topic; if val and prod both subscribe, each logs WARNING for the other's renewing purchases, burying the U6R1-1 warning. User, 2026-10-23: only production subscribes to the Play notification topic; validation verifies through the app's own call. U7 documents it.

## Unit U6 review, round 3 — 2026-10-23, reviewed at feat/bs-u6 1f9e4ba9 (diff from d4a1b2d1)

U6R2-1 and U6R2-2 confirmed closed. No Fix now decision: the round closes the unit review (REVIEW.md §6).

### U6R3-1 — The background re-check's log lines lose the request's correlation ids
- Trigger: a Play purchase renews again after the deletion, or the re-check fails → its WARNING/ERROR carries request_id=- user_id=- (the account id is still in the text)
- Scores: trigger=plausible (triager; reviewer said concrete), impact=cosmetic, detect=logged, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a play-recheck WARNING/ERROR cannot be matched to its DELETE request by account id, or log tooling keys on request_id/user_id
- Guard: —
- Override: —
- Outcome: open

### U6R3-2 — A retried deletion stops mentioning the Play cancellation
- Trigger: Play + Stripe contract, Stripe down → 502 mentioning the Play cancel → retry with Stripe still down → the second 502 omits Play
- Scores: trigger=plausible, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: a user reports contradicting deletion messages about Play, or the retry path does more than reword the error
- Guard: —
- Override: —
- Outcome: open

## Integrated review, round 1 — 2026-10-29, reviewed at feat/billing-stores 8fcbb072 (diff from origin/main)

### I1-1 — The App Store notifications route buffers an unauthenticated non-JSON body without bound
- Trigger: an anonymous POST to /api/billing/app-store/notifications with text/plain and an endless body → the process runs out of memory
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed — F2 (9626c856)

### I1-2 — The Stripe withdrawal button shows on iOS and Android
- Trigger: a web subscriber opens the iOS plan page within 14 days → "Withdraw and get a refund" runs the Stripe withdrawal from the app
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed — F4 (0eb7135a)

### I1-3 — On-hold and paused store subscriptions vanish from /me.subscriptions
- Trigger: a store subscriber's payment fails past grace (unpaid/paused) → no Manage subscription button; tiles offer a purchase the store refuses
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — unpaid/paused store rows stay in /me; Manage shown, no purchase offered
- Outcome: fixed — F3 (993cd1a8, 44fc4372) + F4 (0eb7135a)

### I1-4 — Mobile tiles and the Play replacement direction use the governing plan
- Trigger: an admin comp or a Stripe + store duplicate → Android marks the wrong tier current, offers the held product, and sends an upgrade as DEFERRED
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (override)
- Revisit when: —
- Guard: —
- Override: user: Fix now — tiles and the Play replacement direction follow the device store's own subscription
- Outcome: fixed — F4 (0eb7135a)

### I1-5 — Play owner steps omit enabling the Android Publisher API
- Trigger: the owner follows BILLING.md on a fresh Cloud project → every Publisher read answers 403 → every license-tester purchase 502
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed — F5 (36d69a01, 49490736)

### I1-6 — Definition of done item 3 (real-device sandbox run, both stores) not done
- Trigger: none in code — an owner action that has not happened yet
- Scores: trigger=theoretical (triager), impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11) — kept as an open Definition-of-done item owed by the owner
- Revisit when: —
- Guard: —
- Override: —
- Outcome: open

Envelope questions raised to the owner: (1) is the unauthenticated-body cap a billing-webhooks policy or app-wide; (2) should Apple's sandbox Server Notifications URL point at production (App Review/TestFlight buy against production) rather than validation. User, 2026-10-29: (1) app-wide, in the JSON guard (fix unit F2); (2) production (docs, F5). Fix wave: F2 body cap, F3 /me in-force rows, F4 client (I1-2, I1-3, I1-4), F5 docs (I1-5, Apple sandbox URL).

## Integrated review, round 2 — 2026-10-29, reviewed at feat/bs 3182a1f5 (diff from 8fcbb072)

I1-1..I1-5 confirmed closed; the app-wide body cap (F2) raised no finding.

### I2-1 — A held (unpaid/paused) store tier is labelled "Current plan" while the header says Free
- Trigger: an Android subscriber pauses Tier 2 in Google Play (or payment fails past grace) → header "Free", Tier 2 tile "Current plan"
- Scores: trigger=concrete, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (F6, 7006acf3)

User, 2026-10-29: approved as triaged. Fix unit F6 (client, Sonnet; continues F4's implementer).

## Integrated review, round 3 — 2026-10-29, reviewed at feat/billing-stores ff099186 (diff from 5fdb72f7)

I2-1 confirmed closed: the "Current plan" tile follows the device store's own live subscription and falls back to `status.plan`, the value the header shows; a held row still blocks buying. No findings. Round cap reached with a clean round.

## Integrated review, round 4 (asked for by the user) — 2026-12-06, reviewed at feat/billing-stores 6abee177 (merges d8f90ef7, 0c530e37, 6abee177)

Scope: the merges with main (335 commits) and #681, their hand edits, and how the billing code sits beside what main gained. Not the billing design.

### I4-1 — Re-parented migration 9be3e89ea3b6 keeps its id, so a database that already ran it skips main's migrations
- Trigger: the owner starts the merged build on a local database that a local checkout of the pre-merge branch already upgraded → `alembic upgrade head` finds it at head and applies nothing → `project.public_id` and the photo-upgrade tables are missing → trip routes answer 500
- Scores: trigger=theoretical (triager, from plausible), impact=wrong-visible, detect=logged, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D1) — the branch was never pushed and deploy images are built from pushed refs, so no validation or production database can be at 9be3e89ea3b6; a developer's local database is outside E1. Such a database is repaired by resetting it, or: stamp e5c3a7b91d24, upgrade to f4c8a2e6d1b9, stamp 9be3e89ea3b6
- Revisit when: —
- Guard: —
- Override: —
- Outcome: open

## Delivery

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | One row per subscription; governing row picks the plan; Stripe re-read for pending changes | Opus | S4 | 1 | X3 ×2 (4 test files; docs/BILLING.md procedure) — Scope widened | yes | U1R1-1..4, U1R2-1, U1R3-1..2, U1R4-1..2, U1R5-1, I1-3 |
| U2 | Client store purchase flow and purchase sync | Opus | S2 | 1 | — (blocked once on host memory; suite finished by the orchestrator) | yes | — |
| U3 | App Store verification and Server Notifications | Opus | S5 | 1 | — | yes | U3R1-1, I1-1 |
| U4 | Google Play verification, acknowledgement and RTDN | Opus | S5 | 1 | X3 (.env.example in U7's Scope; added after the wave) | yes | U4R1-1..3, U4R2-1 |
| U5 | Plan screens per platform | Sonnet | — | 1 | — | yes | I1-2, I1-4, I2-1 |
| U6 | Account deletion cancels Play and Stripe; Stripe webhook body cap | Opus | S5 | 1 | Escalate-if (`stops` field departs from D12) — owner approved | yes | U6R1-1..2, U6R2-1..2, U6R3-1..2 |
| U7 | Billing, iOS and Android docs; legal drafts | Sonnet | — | 1 | — | yes | I1-5, I1-6 |
| F1 | Android delete dialog warns about the Play cancellation | Sonnet | — | 1 | — | yes | — |
| F2 | App-wide request body cap (I1-1) | Opus | S4 | 1 | — | yes | — |
| F3 | /me lists unpaid and paused store rows (I1-3) | Opus | S4 | 1 | — | yes | — |
| F4 | Client fixes I1-2, I1-3, I1-4 | Sonnet | — | 1 | — | yes | I2-1 |
| F5 | Docs fixes I1-5; Apple sandbox URL | Sonnet | — | 1 | — | yes | — |
| F6 | Held store tier is not "Current plan" (I2-1) | Sonnet | — | 1 | — | yes | — |

Attempts count verification runs of the unit as built; fixes made after a unit review (U1 six rounds, U3 two, U4 three, U6 three) were each verified once and passed.
