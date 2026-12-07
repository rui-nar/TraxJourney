# One plan, three stores — Plan for #482 and #581

## Problem

**#482.** The `subscription` table holds one row per account, and that row
tracks one Stripe subscription. A customer can hold two live subscriptions
(two checkout tabs, or one made in the Stripe dashboard). Then:

- each live event takes over the row, so it follows whichever subscription
  spoke last;
- when the tracked one is cancelled (support refunds the duplicate), the row
  reads canceled and the account drops to Free while the other one still
  bills;
- the ordering guard compares event timestamps *across* subscriptions, so an
  out-of-order event of the survivor is dropped as stale;
- in that window `/checkout` no longer blocks a third purchase;
- nothing stops a second checkout while one is open.

**#581.** Paid plans are sold only through Stripe, and checkout opens in an
external browser on every platform (`docs/BILLING.md`, "Not in scope yet").
The App Store and Google Play require their own in-app purchase for digital
subscriptions sold in the app and restrict steering to outside payment. Owner
decision (2026-10-08): v1 sells through in-app purchase on iOS and Android,
and Stripe stays for web. The issue asks for one entitlement per account
across the three stores, and says to design it together with #482.

Both are on the v1.0 milestone: "no known bug that loses a plan".

## Current state

- `models/billing.py` — `Subscription`: one row per account. It mixes
  account-level facts (Stripe customer, admin comp, the #441 contract and
  consent fields) with the state of the one subscription it tracks (`plan`,
  `status`, `provider_subscription_id`, `current_period_end`,
  `cancel_at_period_end`, `pending_plan*`, `last_event_*`).
  `SubscriptionRefund` is the #441 refund ledger, keyed by Stripe
  subscription id.
- `src/billing/webhook_events.py` — pure Stripe event → `SubscriptionUpdate`
  / `ScheduleUpdate`. Already per-subscription; no change needed beyond
  what U1 lists.
- `src/billing/subscriptions.py` — `apply_update` writes the one row, with
  the takeover rule and the cross-subscription ordering guard that cause
  #482. `apply_schedule` ignores schedules of any other subscription.
  `lock_account` is the account write lock every billing writer takes.
- `src/billing/entitlements.py` — `plan_for` reads the one row;
  `plan_from_subscription` and `subscription_is_live` are pure.
- `api/billing.py` — `/me`, `/checkout` (blocks a live Stripe subscriber),
  `/change-plan`, `/portal`, `/withdraw`, `/webhook`.
- `src/auth/account_deletion.py` — cancels everything at Stripe for the
  row's customer, refunds inside the window, and refuses with
  `billing_changed` when the row moved under it.
- `api/admin.py` — `_billing_fields` reads plan and status off the row for
  the user list.
- `flutter_client/lib/src/billing/` — `BillingService` (REST calls),
  `plan_screen.dart`, `plan_picker.dart`, `upgrade_sheet.dart` (402
  upsell), `billing_section.dart` (Settings card). Every purchase opens a
  Stripe URL with `launchUrl(..., externalApplication)`, mobile included.
  No in-app purchase package is in `pubspec.yaml`.

## Decisions

**D1 — One row per subscription, in every store (owner, 2026-10-17).** A new
table `store_subscription` holds one row per (store, subscription). The plan
in force comes from the rows. `subscription` keeps only what belongs to the
account. *Rules out* keeping one row and asking Stripe for a survivor when
the tracked one ends: it fixes #482 for Stripe only, and in-app purchase
would then need its own parallel state.

`store_subscription` columns:

| Column | Meaning |
|---|---|
| `id` | primary key |
| `user_info_id` | FK `userinfo.id`, indexed |
| `store` | `stripe`, `app_store` or `play` |
| `external_id` | Stripe subscription id; Apple `originalTransactionId`; Play purchase token. Unique with `store` |
| `customer_id` | Stripe customer id; "" for the app stores. Indexed |
| `product_id` | Stripe price lookup key, or the store product id |
| `plan`, `status`, `current_period_end`, `cancel_at_period_end` | as today, Stripe's status vocabulary (D4) |
| `pending_plan`, `pending_plan_at` | a change agreed now and applied later, for this subscription |
| `last_event_id`, `last_event_at` | the ordering guard, **per row** (D3) |
| `environment` | `production` / `sandbox` for the app stores, "" for Stripe |
| `created_at`, `updated_at` | |

`subscription` keeps `user_info_id`, `provider_customer_id`,
`admin_override_plan`, the contract fields, `terms_*`, `updated_at`, and
gains `store_account_token` (D7). It loses `plan`, `status`, `provider`,
`provider_subscription_id`, `current_period_end`, `cancel_at_period_end`,
`pending_plan`, `pending_plan_at`, `last_event_id` and `last_event_at`, in
the same migration that copies them into `store_subscription`. Dead
columns that look authoritative are how the next bug starts.

**D2 — The governing row.** A pure function picks it, in
`src/billing/entitlements.py`:

1. among the rows whose `plan_from_subscription(...)` is not Free, the
   highest tier (`PAID_PLANS` order); then the latest
   `current_period_end`; then the latest `updated_at`;
2. if no row grants a plan, the most recently updated row, so `/me` can
   still say "canceled";
3. no rows: none.

`plan_for` is `admin_override_plan` if set, else the governing row's plan,
else Free. Everything that today reads "the" subscription reads the
governing row. Two rows granting at once is not an error: the user gets the
better plan, and D8 tells them.

**D3 — Ordering per row.** Duplicate and stale checks compare an event only
with the row of its own subscription. A live event never takes over another
subscription's row, and an ending event never touches another row. That
removes the takeover rule and the cross-subscription guard together.

- Stripe: `last_event_at` is the event's `created`, as today.
- App Store: the `signedDate` of the signed payload applied.
- Play: the time taken just before the `subscriptionsv2.get` call whose
  answer is applied. A later-started fetch reads newer or equal state.

An event is applied when `event_at >= last_event_at`; equal is allowed,
since applying the same state twice is harmless.

**D4 — One status vocabulary: Stripe's.** App Store and Play states are
mapped onto Stripe's statuses on the way in. `plan_from_subscription`,
`subscription_is_live` and the deletion's "may still bill" set then work
unchanged on every row.

| App Store (`status`) | Play (`subscriptionState`) | Stored status | Grants until |
|---|---|---|---|
| 1 Active | `ACTIVE` | `active` | renews |
| 1 Active, auto-renew off | `CANCELED`, expiry in the future | `active`, `cancel_at_period_end` | `expiresDate` / `expiryTime` |
| 4 Billing grace period | `IN_GRACE_PERIOD` | `past_due` | grace end / expiry |
| 3 Billing retry | `ON_HOLD` | `unpaid` | no longer (period already ended) |
| — | `PAUSED` | `paused` | no longer |
| 2 Expired | `EXPIRED`, or `CANCELED` with expiry past | `canceled` | `current_period_end`, already past |
| 5 Revoked (refund, Family Sharing loss) | revoked (`EXPIRED` after `SUBSCRIPTION_REVOKED`) | `canceled` | `current_period_end` = revocation time |
| — | `PENDING` | `incomplete` | no |
| — | `PENDING_PURCHASE_CANCELED` | `incomplete_expired` | no |

A state not in the table is logged at WARNING and not applied.

**D5 — Product ids are ours, fixed, and the same everywhere.** Like Stripe
lookup keys (#154), so no id is copied into configuration:

- App Store: `traxjourney.tier_1.monthly` … `traxjourney.tier_3.monthly`,
  all in one subscription group, ranked tier 3 highest. Apple then handles
  upgrade (immediate) and downgrade (at renewal) itself.
- Play: subscription `traxjourney.tier_1` … `traxjourney.tier_3`, each with
  one base plan `monthly`. Tier changes use Play's replacement modes:
  `CHARGE_PRORATED_PRICE` up, `DEFERRED` down.

`src/billing/plans.py` gains `store_product_id(store, plan)` and
`plan_for_store_product(store, product_id)`. An unknown product grants
Tier 1 and logs a WARNING, the rule an unknown Stripe price already
follows. Prices are set in each console to match `price_label` (owner
step).

**D6 — Own verification (owner, 2026-10-17).** No RevenueCat. The server
talks to each store.

- **App Store:** Apple's `app-store-server-library` (PyPI, permissive licence, maintained by
  Apple). It verifies signed payloads against Apple's root certificates,
  which we vendor, and calls the App Store Server API with an In-App
  Purchase key. *Rules out* our own JWS chain check: getting it subtly
  wrong grants plans to forged payloads, and the library is the reference
  implementation. Sandbox and production are both accepted (Apple's
  reviewers and TestFlight buy in the sandbox, against the production
  server), and the row records which (`environment`). Sandbox purchases
  need an Apple sandbox tester or a TestFlight build, which only the owner
  hands out.
- **Play:** `google-auth` (already a dependency) for the service-account
  token and for checking the Pub/Sub push token, plus `requests` for the
  Android Publisher API (`purchases.subscriptionsv2.get`,
  `purchases.subscriptions.acknowledge`, `purchases.subscriptions.cancel`).
  *Rules out* `google-api-python-client`, a large dependency for three
  calls. License-tester purchases (`testPurchase`) are recorded as
  `sandbox`.
- A store whose configuration is missing is not offered (D10), and its
  endpoints answer 404, like Stripe's today. With all three unset nothing
  changes for a self-hoster.

**D7 — Purchases are tied to the account that made them.** Each account gets
`store_account_token`: a random UUID (`str(uuid.uuid4())`, with hyphens,
which StoreKit requires), not derived from the account id. The client passes
it as `applicationUserName`, which becomes `appAccountToken` on iOS and
`obfuscatedAccountId` on Play. When a purchase is verified:

- token present and owned by another existing account → **409**
  `owned_by_other_account`; nothing is written;
- token present and owned by no account (deleted) or by the caller, or
  token absent (a restore of an older purchase) → bound to the caller,
  unless a row for that `(store, external_id)` already belongs to another
  account, which is also 409 `owned_by_other_account`;
- a row already bound to the caller is updated.

Notifications find their row by `(store, external_id)`, then by token. A
notification that matches neither is logged at INFO and acknowledged: the
client re-sends unfinished purchases on its next launch.

**D8 — One entitlement across stores, and the app says so when there are
two.** Prevention:

- `/checkout` refuses with **409** `subscribed_elsewhere` (and `store`)
  while any row of another store is live. A live Stripe row keeps
  today's 409.
- Every account that starts a checkout has its Stripe customer *before*
  the first session (R1-1). Today a first purchase passes only
  `customer_email`, so its session names no customer and cannot be found,
  and each paid session creates a customer of its own. `/checkout` now
  reads the account's customer; if there is none, it creates one at Stripe
  outside the lock (`Customer.create` with `metadata.user_info_id` and the
  idempotency key `traxjourney-customer-<user_info_id>`, so two tabs at
  once get the same one). It then stores it under the lock, the way
  `new_customer` is stored today, keeping one already stored meanwhile.
  Every session is then created with `customer=`.
- `/checkout` then expires that customer's open checkout sessions before
  opening a new one (#482's third box). A second tab's page dies instead of
  becoming a second subscription, the first purchase included.
- The mobile plan page offers no purchase while `/me` reports a live
  subscription in any store.

Detection: a purchase the store has already charged is never refused for
being a duplicate. The money is taken, so the server records it, logs a
WARNING, and `/me` reports `duplicate: true` with every subscription. The
plan page and the Settings card then show a banner: you are paying twice,
here is where each subscription is managed. This is what #581's "an
account can never hold two paid subscriptions without the app saying so"
means. `duplicate` counts live rows that will renew (live and not
`cancel_at_period_end`), so a duplicate the user has already cancelled
stops showing.

**D9 — Managing happens in the store that sold it (owner, 2026-10-17: text
only, no link to another store).**

- `/change-plan` refuses with **409** `managed_in_store` (and `store`) when
  the governing live row is not Stripe. `/portal` still opens for an
  account with a Stripe customer: invoices of an earlier Stripe
  subscription stay reachable.
- On iOS and Android, a plan sold by another store is described in text:
  "Your plan is managed on the web. Sign in at traxjourney.com to change
  it." / "…in the App Store on your iPhone or iPad." / "…in Google Play on
  your Android device." No button, no link.
- A plan sold by the store of the device the app runs on gets **Manage
  subscription**, which opens the store's own page:
  `https://apps.apple.com/account/subscriptions`, or
  `https://play.google.com/store/account/subscriptions?sku=<product>&package=<package>`.
- On web, a store plan gets the same text, and no Stripe change or cancel
  button.

**D10 — What `/me` and `/plans` add.** All additive; every existing field
keeps its meaning, now computed from the governing row (E5).

`GET /api/billing/me` adds:

- `store`: the governing row's store, or "";
- `subscriptions`: every row that is live or still grants a plan, each as
  `{store, plan, plan_name, status, current_period_end,
  cancel_at_period_end, pending_plan, pending_plan_at, product_id}`;
- `duplicate`: D8;
- `purchase_channels`: the stores this server can verify right now, a
  subset of `["stripe", "app_store", "play"]`;
- `store_account_token`: D7, "" when billing is off. With billing on, `/me`
  creates the account's `subscription` row (under the account lock) when
  there is none, so every account has a token before its first purchase
  (R1-3). Today nothing creates the row before `/checkout`.
- `portal_available`: true when the account has a Stripe customer **and**
  at least one Stripe `store_subscription` row, live or ended (R1-2,
  R2-1). A customer alone is not enough: D8 creates it before the first
  checkout, so an abandoned checkout leaves one with nothing behind it.
  The web client keys **Manage billing** on this field, not on `status`.
  iOS and Android never show it (D9).
- If the account is gone once the lock is taken (deleted meanwhile), `/me`
  creates no row and logs a WARNING (R2-4 guard), as `/checkout` already
  checks under its lock.

`GET /api/billing/plans` adds `store_products: {"app_store": id, "play":
id}` per paid plan, empty for Free.

New endpoints (all 404 when that store is not configured):

| Route | Auth | Body | Purpose |
|---|---|---|---|
| `POST /api/billing/app-store/transactions` | user | `{signed_transaction}` | verify a StoreKit 2 transaction, bind it (D7), fetch its status from the App Store Server API, upsert the row. Answers `BillingMeOut` |
| `POST /api/billing/app-store/notifications` | signed payload | App Store Server Notifications v2 | apply |
| `POST /api/billing/play/purchases` | user | `{product_id, purchase_token}` | fetch it with `subscriptionsv2.get`, bind it (D7), acknowledge it, upsert the row. Answers `BillingMeOut` |
| `POST /api/billing/play/notifications` | Pub/Sub OIDC token | Pub/Sub push envelope | refetch the token named; when it is bound to an account (D7) and its `acknowledgementState` is pending, acknowledge it (R1-4); apply |

Errors: 400 for a payload that fails verification, 409
`owned_by_other_account`, 502 when the store cannot be reached (the client
keeps the purchase unfinished and retries).

**D11 — Refunds and withdrawal stay with whoever sold it.** Apple and Google
are the seller of record for in-app purchases, and their refund and
withdrawal processes apply. The #441 withdrawal button and ledger stay
Stripe-only. A contract is still a Stripe contract, judged among the
customer's Stripe subscriptions (unchanged). A store refund arrives as a
revocation (D4) and ends the plan at that moment.

**D12 — Account deletion with a store subscription (owner, 2026-10-17).**

- Stripe: every customer the account has (the account row and every Stripe
  row) gets `cancel_all_for_customer`, as today for one.
- Play: every row that may still bill is cancelled with
  `purchases.subscriptions.cancel`, before the lock, like Stripe. A failure
  refuses the deletion with 502 `subscription_cancel_failed`.
- App Store: the server cannot cancel it. Deletion goes ahead. Beforehand,
  the delete dialog says that the App Store subscription keeps renewing
  until it is cancelled in the App Store, with a **Manage subscription**
  button on iOS and the text alone elsewhere. Later notifications for it
  match no account and are logged at INFO.
- `billing_changed` now compares the set of `(store, external_id, status)`
  rows and the customer ids. It refuses only on a new customer, or a row
  that appeared or moved to a status that may still bill. As today, its own
  cancellations landing are not a reason to refuse.

**D13 — The client purchase flow.** The Flutter `in_app_purchase` plugin,
with StoreKit 2 on iOS so the transaction comes as a JWS.

- The purchase stream is listened to from app start, so an unfinished
  purchase (the app was killed, the server answered 502) is delivered
  again and re-sent. On Android the plugin does not replay an
  unacknowledged purchase by itself, so at start the client also queries
  past purchases and re-sends any not yet acknowledged (R1-4).
- iOS 15 is the minimum: StoreKit 2, whose JWS the server verifies, does not
  exist before it, and the plugin would fall back to StoreKit 1 receipts the
  server refuses (R1-5). The deployment target rises from 13.0.
- A purchase is completed (`completePurchase`) only after the server
  answered 200. A 409 `owned_by_other_account` is completed as well, with
  the message "This purchase belongs to another TraxJourney account": it
  will never succeed, and an unfinished one comes back on every launch.
- **Restore purchases** is on the plan page (Apple requires it) and sends
  every restored purchase through the same path.
- Prices shown are the store's localized `ProductDetails.price`, never
  `price_label`.
- Play is acknowledged by the server, on the purchase route and on any
  notification for a bound purchase (D10), so a client killed after paying
  cannot cost the user an automatic refund after three days.
- Every surface that starts a store purchase (plan page, upsell) shows the
  subscription disclosure App Review (3.1.2) and Play policy ask for: plan
  name, length (monthly), price per period from the store, that it renews
  until cancelled and how to cancel, and working links to `/terms` and
  `/privacy` (R1-7).

## Review envelope

REVIEW.md defaults apply, with these additions:

- **New untrusted input (E2).** App Store Server Notifications and Play
  Pub/Sub pushes arrive unauthenticated at the HTTP level. They are trusted
  only after the JWS chain check (Apple) or the OIDC token check (audience
  and service-account email, Google). Client-submitted transactions and
  purchase tokens are never trusted as they are: each is verified (Apple)
  or re-read from the store (Play) before anything is written.
- **New external services.** App Store Server API, Google Android Publisher
  API, Google's OAuth token endpoint. They can be slow, down or wrong like
  Stripe; none is called while the account lock is held.
- **Concurrency.** A client verification and a store notification for the
  same subscription can run at the same time in the one API process. D3's
  per-row guard and the account lock are the answer. Several devices of
  one account buying at once is in scope; several API hosts is not (E1).
- **Sandbox.** Sandbox and license-tester purchases are accepted on every
  deployment (D6). That only the owner can hand out sandbox access is part
  of the envelope.
- **Out of the envelope:** Family Sharing (off for every product, an owner
  console step), promotional and offer codes, annual plans, free trials,
  and Apple's or Google's external-purchase link entitlements.

## Boundaries crossed

- **Schema (F4).** One migration: create `store_subscription`, copy every
  `subscription` row that names a Stripe subscription into it, give every
  `subscription` row a `store_account_token`, drop the moved columns
  (`batch_alter_table`, SQLite). Rows with no subscription id copy nothing,
  and the migration logs how many. **Downgrade** recreates the columns and
  fills them from each account's governing Stripe row (D2's rule on the
  Stripe rows only). App Store and Play rows are lost on downgrade, and
  the migration's docstring and `docs/BILLING.md` say so.
- **API contract (E5).** `/me` and `/plans` only gain fields. New error
  codes: `/checkout` 409 `subscribed_elsewhere`, `/change-plan` 409
  `managed_in_store`. Both keep a human `detail` that old clients already
  display. Old mobile builds keep opening Stripe checkout, which still
  works; they are not in the stores yet (#579/#582), so none should be
  installed outside testing.
- **Stored data.** Existing Stripe state moves table, as above. The #441
  ledger is untouched.
- **External contracts.** Product ids (D5) become fixed: renaming one later
  is a new product in each console and a migration of every row's
  `product_id`.

## Conventions

- Never call Stripe, Apple or Google while holding the account lock
  (`lock_account`). Read, release, call, then lock and re-read before
  writing, the shape `_handle_webhook` and `create_checkout` already have.
- Every write to a `store_subscription` row goes through one function,
  `subscriptions.apply_store_state(sess, user_info_id, state)`, which
  applies D3. No other code writes the table.
- Logs carry store, external id (Stripe id, or the last 8 characters of a
  Play token or Apple id), account id and event id. Never a whole purchase
  token, a signed payload or a key.
- New configuration is runtime environment variables, never build args,
  and goes into `.env.example`:
  - `APPLE_IAP_ISSUER_ID`, `APPLE_IAP_KEY_ID`, `APPLE_IAP_PRIVATE_KEY`
    (the `.p8` contents), `APPLE_APP_APPLE_ID`, and the bundle id from the
    existing Apple sign-in configuration;
  - `GOOGLE_PLAY_PACKAGE_NAME`, `GOOGLE_PLAY_SERVICE_ACCOUNT_JSON`,
    `GOOGLE_PUBSUB_AUDIENCE`, `GOOGLE_PUBSUB_SERVICE_ACCOUNT`.
- Pure translation (store payload → `StoreState`) is kept apart from I/O,
  as `webhook_events.py` is, and tested from recorded fixtures.

## Open decisions

1. **Legal wording for store purchases** (affects U7). The terms
   (`legal/terms.html`) and the withdrawal rules were written for Stripe as
   seller. U7 drafts the change: Apple or Google is the seller, and their
   refund and withdrawal processes apply. The owner approves it before the
   release that ships U3/U4. Not legal advice, as for #441.
2. **Store fees programmes** (no code). App Store Small Business Program
   and Google Play's 15% tier. Owner, before the first paid store
   release.
3. **Store prices** (no code). The same nominal price as Stripe, per
   currency, set by the owner in both consoles before release.

## Execution units

### Wave 1

#### U1 — One row per subscription (#482)

- **Goal:** Stripe subscription state lives in `store_subscription`, one row
  per subscription, and the plan in force comes from the governing row.
- **Scope:** `models/billing.py`, `alembic/versions/<new>_store_subscription.py`
  (new), `src/billing/subscriptions.py`, `src/billing/entitlements.py`,
  `src/billing/plans.py`, `src/billing/stripe_gateway.py`,
  `src/billing/gateway.py`, `src/billing/withdrawal.py`, `api/billing.py`,
  `api/admin.py`, `src/auth/account_deletion.py`, `tests/test_billing_*.py`,
  `tests/test_account_deletion_billing.py`, `tests/test_admin*.py` (only
  billing assertions), `tests/test_migration_store_subscription.py` (new),
  `tests/test_billing_multi_subscription.py` (new),
  `tests/helpers` fakes for the gateway if they live there.
- **Context:** D1, D2, D3, D5, D8 (Stripe parts), D10 (`/me` fields,
  `/plans`), D12 (Stripe part), Boundaries crossed. Follow
  `alembic/versions/3828d92db32c_withdrawal_per_contract.py` for a data
  migration with a real downgrade, and
  `tests/test_migration_withdrawal_per_contract.py` for its test.
  `apply_update` and `_handle_webhook` show the lock discipline.
- **Do:**
  1. Model `StoreSubscription` (D1), and the `subscription` columns removed
     and added. `store_account_token` gets a default factory, so new rows
     have one.
  2. Migration as Boundaries crossed. Check `alembic heads` shows one head.
  3. `subscriptions.py`: `StoreState` dataclass (the row's state fields
     plus `store`, `external_id`, `event_id`, `event_at`) and
     `apply_store_state` (D3). `apply_update` resolves the account as
     today, records consent and the contract on the account row as today,
     and writes the subscription through `apply_store_state`. Remove the
     takeover rule. `apply_schedule` targets the row of its own
     subscription. Lookups by customer search the account row and the
     Stripe rows.
  4. `entitlements.py`: `governing_row(rows, now)` pure, `plan_for` and
     `limits_for_user` on top of it, `duplicate(rows)` pure (D8).
  5. `plans.py`: `store_product_id`, `plan_for_store_product` (D5).
  6. Gateway: `ensure_customer(user_info_id, email)` (D8: `Customer.create`
     under the idempotency key) and `expire_open_checkouts(customer_id)`,
     reusing `cancel_all_for_customer`'s session listing. `/checkout` gets
     or creates the customer and stores it under the lock, expires its open
     sessions, then creates the session with `customer=`, every Stripe call
     outside the lock.
  7. `api/billing.py`: `/me` from the governing row plus D10's fields,
     `portal_available` included, creating the account row when billing is
     on and there is none (`purchase_channels` reports `stripe` only, until
     U6);
     `/checkout` refuses on any live row (D8); `/change-plan` 409
     `managed_in_store`; `/plans` adds `store_products`; withdrawal reads
     the contract from the account row and status from the contract's
     Stripe row.
  8. `api/admin.py` `_billing_fields` from the governing row, loading rows
     for the listed users in one query.
  9. `account_deletion.py`: D12's Stripe part and the new
     `billing_changed` comparison. Store rows (app_store, play) are left
     to U6, and must not be cancelled or refused on here.
- **Acceptance:** `tests/test_billing_multi_subscription.py`:
  `test_cancelling_one_of_two_live_keeps_the_plan`,
  `test_out_of_order_events_of_two_subscriptions_both_apply`,
  `test_ending_event_of_other_subscription_changes_nothing_else`,
  `test_checkout_refused_while_any_subscription_live`,
  `test_checkout_expires_open_sessions_first`,
  `test_first_checkout_creates_customer_before_session`,
  `test_two_first_checkouts_share_one_customer`,
  `test_me_creates_account_row_and_token`,
  `test_me_portal_available_needs_customer_and_stripe_row`,
  `test_me_does_not_create_row_for_deleted_account`,
  `test_governing_row_prefers_highest_tier_then_latest_period`,
  `test_duplicate_counts_only_rows_that_will_renew`,
  `test_schedule_event_sets_pending_on_its_own_row`,
  `test_me_keeps_existing_fields_from_governing_row`,
  `test_deletion_cancels_every_stripe_customer`.
  `tests/test_migration_store_subscription.py`: upgrade copies the state,
  gives every row a token, drops the columns; downgrade restores the
  governing Stripe row's state; a row with no subscription copies nothing.
  The whole existing billing, withdrawal, deletion and admin suites pass,
  changed only where they read the moved columns (each such change listed
  in the report). `uv run python -m pytest tests -q` passes.
- **Out of scope:** App Store and Play code; any client change; the refund
  ledger's schema.
- **Latitude:** local design.
- **Escalate if:** a #441 rule (contract, window, ledger) would change
  behaviour; a test asserting the old takeover rule seems to encode
  something other than #482's bug; a file outside Scope.
- **Depends on:** —

#### U2 — In-app purchase plumbing in the client

- **Goal:** the Flutter client has a testable seam over `in_app_purchase`,
  listening from app start, that turns store purchases into calls to the
  D10 endpoints.
- **Scope:** `flutter_client/pubspec.yaml`, `flutter_client/pubspec.lock`,
  `flutter_client/lib/src/billing/store_purchases.dart` (new),
  `flutter_client/lib/src/billing/purchase_sync.dart` (new),
  `flutter_client/lib/src/billing/billing_service.dart` (new methods
  only), `flutter_client/lib/main.dart` (start the listener),
  `flutter_client/ios/**` (the deployment target in
  `Runner.xcodeproj/project.pbxproj`, and any StoreKit 2 configuration),
  `flutter_client/test/billing/store_purchases_test.dart` (new),
  `flutter_client/test/billing/purchase_sync_test.dart` (new),
  `flutter_client/test/billing/billing_service_test.dart`.
- **Context:** D7, D10 (endpoint contract), D13. Follow `BillingService`
  and its test for the REST calls and the swapped `api` global; follow
  `test/helpers/fake_url_launcher.dart` for a fake standing in for a
  plugin.
- **Do:**
  1. Add `in_app_purchase` (and the platform packages if needed for
     StoreKit 2 and Play specifics).
  2. `StorePurchases`: an interface over products, buy, restore, change
     tier (Play replacement modes, D5), the purchase stream and complete,
     with `InAppStorePurchases` and `FakeStorePurchases`. Passes
     `store_account_token` as `applicationUserName`.
  3. `BillingService.verifyAppStore(signedTransaction)` and
     `verifyPlay(productId, purchaseToken)`, returning `BillingStatus`.
     Parse `/me`'s new fields into `BillingStatus` (absent fields default,
     so an older server still parses).
  4. `PurchaseSync`: listens to the stream; each purchased or restored
     item is sent to the server; completed per D13; failures left
     unfinished and reported on a `ValueNotifier` for the UI. On Android, at
     start, past purchases not yet acknowledged are re-sent (D13).
  5. Raise `IPHONEOS_DEPLOYMENT_TARGET` to 15.0 in all three build
     configurations of `Runner.xcodeproj/project.pbxproj` (D13). The repo
     has no Podfile: Flutter generates it at build time. Do not write one
     (R2-3).
- **Acceptance:** `purchase_sync_test.dart`:
  `completes_after_server_accepts`, `leaves_unfinished_on_502`,
  `completes_and_reports_on_owned_by_other_account`,
  `restored_purchases_go_through_the_same_path`,
  `passes_account_token_as_application_user_name`,
  `android_start_resends_unacknowledged_past_purchases`. A grep of
  `flutter_client/ios` finds no deployment target below 15.0.
  `billing_service_test.dart`: the new `/me` fields parse, and their
  absence parses to defaults. Flutter suite passes in the test container.
- **Out of scope:** any screen; server code.
- **Latitude:** local design.
- **Escalate if:** StoreKit 2's JWS cannot be reached through the plugin;
  the plugin version needs a newer Flutter than the container's; a file
  outside Scope.
- **Depends on:** —

### Wave 2

#### U3 — App Store verification and notifications

- **Goal:** the server verifies StoreKit 2 transactions and applies App
  Store Server Notifications v2 to `store_subscription`.
- **Scope:** `pyproject.toml`, `uv.lock`,
  `src/billing/app_store.py` (new: config, verifier, API client),
  `src/billing/app_store_events.py` (new: pure translation),
  `src/billing/certs/` (new: Apple root certificates),
  `api/billing_app_store.py` (new router), `tests/test_billing_app_store*.py` (new),
  `tests/fixtures/app_store/` (new).
- **Context:** D3, D4, D6, D7, D10, Conventions. Follow
  `src/billing/webhook_events.py` for pure translation from fixtures and
  `api/billing.py`'s `_handle_webhook` for lock discipline and running in
  the threadpool.
- **Do:**
  1. Add `app-store-server-library`. Vendor Apple Root CA G3 (and the
     others the library expects); the test pins their SHA-256.
  2. `app_store.py`: configured or not (Conventions variables); verify a
     signed transaction or notification, production first, then sandbox;
     `subscription_status(original_transaction_id)`.
  3. `app_store_events.py`: decoded notification or status → `StoreState`
     per D4, with `pending_plan` from the renewal info when
     `autoRenewProductId` differs.
  4. Router: the two D10 routes, each 404 when not configured. The
     transaction route verifies, binds (D7), fetches status, applies,
     answers `BillingMeOut`. Notifications: verify, check the bundle id,
     apply; a notification for no account is logged and answered 200.
  5. Register nothing in `api/router.py` and leave `purchase_channels`
     alone (U6 does both); tests mount the router.
- **Acceptance:** `tests/test_billing_app_store_events.py`: every row of
  D4's App Store column from fixtures, plus pending plan and revocation.
  `tests/test_billing_app_store_api.py`:
  `test_forged_payload_is_400_and_writes_nothing`,
  `test_wrong_bundle_id_is_refused`,
  `test_transaction_binds_to_caller`,
  `test_token_of_another_account_is_409`,
  `test_row_of_another_account_is_409`,
  `test_token_of_deleted_account_binds_to_caller`,
  `test_older_notification_after_newer_changes_nothing`,
  `test_upgrade_in_group_updates_the_same_row`,
  `test_notification_for_unknown_subscription_is_200_and_logged`,
  `test_routes_404_when_not_configured`,
  `test_store_down_is_502_and_writes_nothing`,
  `test_vendored_root_certificates_fingerprints`.
- **Out of scope:** account deletion; Play; client.
- **Latitude:** local design.
- **Escalate if:** the library cannot verify offline in tests (needs a
  network call); it pins dependency versions that conflict with ours; a
  file outside Scope.
- **Depends on:** U1.

#### U4 — Google Play verification and notifications

- **Goal:** the server verifies Play purchases, acknowledges them, and
  applies Real-time Developer Notifications to `store_subscription`.
- **Scope:** `src/billing/play_store.py` (new: config, OIDC check,
  Publisher API calls), `src/billing/play_events.py` (new: pure
  translation), `api/billing_play.py` (new router),
  `tests/test_billing_play*.py` (new), `tests/fixtures/play/` (new).
- **Context:** D3, D4, D5, D6, D7, D10, Conventions. Same examples as U3.
  For the OIDC check, follow the `google-auth` `verify_oauth2_token` use in
  `api/auth.py` (Google sign-in); for the service-account session, follow
  `scripts/play_upload.py` (`service_account` + `AuthorizedSession`).
- **Do:**
  1. `play_store.py`: configured or not; service-account session;
     `get(token)`, `acknowledge(product, token)`, `cancel(product, token)`;
     `verify_push(authorization_header)` checking audience, issuer, email
     and `email_verified`.
  2. `play_events.py`: `subscriptionsv2` resource → `StoreState` (D4).
     `linkedPurchaseToken` marks the linked row `canceled` with its period
     end kept. `testPurchase` → `sandbox`. Package name must match.
  3. Router: the two D10 routes. The purchase route fetches, binds (D7),
     acknowledges when pending, applies, answers `BillingMeOut`.
     Notifications: verify the push, decode, refetch, acknowledge when the
     purchase is bound to an account and still pending, apply; a
     `testNotification` answers 200.
  4. Register nothing in `api/router.py` and leave `purchase_channels`
     alone (U6 does both); tests mount the router.
- **Acceptance:** `tests/test_billing_play_events.py`: every row of D4's
  Play column, linked token, test purchase, foreign package.
  `tests/test_billing_play_api.py`: `test_push_without_valid_token_is_401`,
  `test_push_with_wrong_audience_is_401`, `test_purchase_binds_and_acknowledges`,
  `test_already_acknowledged_is_not_acknowledged_again`,
  `test_notification_acknowledges_bound_pending_purchase`,
  `test_notification_does_not_acknowledge_unbound_purchase`,
  `test_obfuscated_id_of_another_account_is_409`,
  `test_upgrade_cancels_the_linked_row`,
  `test_fetch_started_earlier_does_not_overwrite_later`,
  `test_routes_404_when_not_configured`,
  `test_store_down_is_502_and_writes_nothing`.
- **Out of scope:** account deletion (U6 uses `cancel`); App Store; client.
- **Latitude:** local design.
- **Escalate if:** an API answer has no field D4 needs; a file outside
  Scope.
- **Depends on:** U1.

#### U5 — Plan screens on three platforms

- **Goal:** iOS and Android buy, restore, change and manage through their
  store; web keeps Stripe; every platform shows which store manages the
  plan and warns about a duplicate.
- **Scope:** `flutter_client/lib/src/billing/plan_screen.dart`,
  `plan_picker.dart`, `plan_widgets.dart`, `upgrade_sheet.dart`,
  `billing_section.dart`, `flutter_client/lib/src/settings/settings_screen.dart`
  (the delete-account dialog only),
  `flutter_client/test/billing/*_test.dart`,
  `flutter_client/test/settings/*delete*_test.dart` (new or existing).
- **Context:** D8, D9, D12 (dialog), D13. `docs/BILLING.md` "Where the plan
  UI lives". Follow `plan_screen_test.dart` and
  `feedback: settings-screen widget tests` (pump narrow, no
  `pumpAndSettle` on `_saving`). Design tokens from `design_tokens.dart`.
- **Do:**
  1. Channel choice: web → Stripe as today; iOS/Android with their store in
     `purchase_channels` → `StorePurchases`; iOS/Android without it → the
     text "Plans can't be bought in this app", no link.
  2. Store tiers show store prices; buying while any subscription is live
     is not offered; tier change on Play passes the replacement mode.
  3. Restore purchases button (mobile). Manage subscription button for a
     plan of this device's store (D9 URLs).
  4. D9 text for a plan of another store, on every platform; no Stripe
     change or cancel on web for a store plan.
  5. Duplicate banner on the plan page and the Settings card (D8).
  6. Delete-account dialog: the App Store warning (D12) when `/me` lists a
     live `app_store` subscription that will renew.
  7. The 402 upsell (`upgrade_sheet`, `plan_picker`) routes through the
     same channel choice.
  8. **Manage billing** (the Stripe portal) shows only on web, and only
     when `/me` reports `portal_available` (D10). Never on iOS or Android
     (D9, R2-2).
  9. Every store purchase surface shows D13's subscription disclosure with
     working links to `/terms` and `/privacy`.
- **Acceptance:** widget tests: `ios_with_app_store_channel_shows_store_prices`,
  `android_without_play_channel_shows_text_without_link`,
  `web_stripe_unchanged`, `web_store_plan_shows_text_and_no_change_button`,
  `ios_stripe_plan_shows_text_without_link`,
  `no_purchase_offered_while_live_elsewhere`,
  `restore_button_present_on_mobile`,
  `manage_opens_store_page_for_own_store`,
  `duplicate_banner_on_plan_page_and_settings_card`,
  `delete_dialog_warns_about_app_store_subscription`,
  `upsell_uses_store_on_mobile`,
  `store_purchase_shows_subscription_terms_and_links` (plan page and
  upsell), `manage_billing_follows_portal_available` (web),
  `manage_billing_never_on_mobile_even_with_portal_available`. No widget in these tests finds a Stripe
  URL on iOS or Android. Flutter suite passes.
- **Out of scope:** server; legal text; the store consoles.
- **Latitude:** local design (layout and wording within D9's sense).
- **Escalate if:** a decision needs a field `/me` does not have; a file
  outside Scope.
- **Depends on:** U2.

### Wave 3

#### U6 — Store subscriptions in deletion, and wiring

- **Goal:** account deletion cancels Play subscriptions and lets App Store
  ones run with the user warned; the store routers are live.
- **Scope:** `src/auth/account_deletion.py`, `api/router.py`,
  `api/billing.py` (`purchase_channels` only),
  `tests/test_account_deletion_billing.py`,
  `tests/test_account_deletion_stores.py` (new),
  `tests/test_router*.py` if routes are enumerated there.
- **Context:** D12, Conventions. U1's Stripe deletion path is the example.
- **Do:**
  1. Play rows that may still bill: `cancel` before the lock; failure →
     502 `subscription_cancel_failed`, nothing deleted.
  2. App Store rows: no call; INFO log naming the subscription.
  3. Store rows go with the account.
  4. Register `api/billing_app_store.py` and `api/billing_play.py`;
     `purchase_channels` reports each configured store.
  5. The Stripe webhook (`POST /api/billing/webhook` in `api/billing.py`)
     reads its body unbounded before the signature check. Read it as a
     stream capped at a fixed limit (e.g. 256 KiB) and answer 413 past it,
     as `apple_callback` in `api/auth.py` does (U4R2-1, owner 2026-10-22).
- **Acceptance:** `test_play_subscription_cancelled_before_deletion`,
  `test_play_cancel_failure_refuses_deletion_and_keeps_everything`,
  `test_app_store_subscription_does_not_block_deletion`,
  `test_store_rows_removed_with_account`,
  `test_notification_after_deletion_is_200_and_writes_nothing`,
  `test_purchase_channels_reports_configured_stores`,
  `test_stripe_webhook_refuses_an_oversized_body_with_413` (a non-JSON
  body over the cap is refused without being read whole). Whole suite passes.
- **Out of scope:** client; docs.
- **Latitude:** local design.
- **Escalate if:** `billing_changed` from U1 refuses a deletion because of
  its own Play cancellation; a file outside Scope.
- **Depends on:** U1, U3, U4.

### Wave 4

#### U7 — Documentation, legal draft, configuration

- **Goal:** `docs/BILLING.md`, the platform guides, `.env.example` and a
  legal draft describe what U1–U6 built.
- **Scope:** `docs/BILLING.md`, `docs/IOS.md`, `docs/ANDROID.md`,
  `.env.example`, `legal/terms.html`, `legal/privacy.html`.
- **Context:** every decision; the merged U1–U6 code. Follow the existing
  BILLING.md voice: facts, owner steps numbered, no marketing.
- **Do:**
  1. BILLING.md: replace "Not in scope yet" on in-app purchase with: the
     data model (D1, D2), the stores and their endpoints, status mapping
     (D4), product ids (D5), account binding (D7), duplicates (D8), who
     manages what (D9), refunds (D11), deletion (D12), the downgrade loss.
  2. Owner steps: App Store Connect (subscription group, three products,
     Family Sharing off, In-App Purchase key, Server Notifications v2 URL
     for production and sandbox); Play Console (three subscriptions with
     base plan `monthly`, service account with financial permissions, RTDN
     topic and push subscription with OIDC auth to the D10 URL and an
     acknowledgement deadline of 60 s (U4R1-3), license testers); environment variables; a sandbox test script per store.
     `docs/IOS.md` states iOS 15 as the minimum and why (D13).
     Only the production deployment subscribes to the Play notification topic
     (one topic per app); validation verifies purchases through the app's
     own call only (owner, 2026-10-23, after U6R2's envelope question). The
     "Deleting an account" procedure covers a live Play subscription on a
     server where Play is not configured (409 `billing_unavailable`).
  3. Legal: a marked draft for Open decision 1, and the privacy policy's
     list of what Apple and Google send us.
- **Acceptance:** every environment variable read by the new code appears
  in `.env.example` (checked with a grep listed in the report); every
  D10 route appears in BILLING.md's endpoint table; `tests/test_brand.py`
  and any docs test pass.
- **Out of scope:** code.
- **Latitude:** none.
- **Escalate if:** the code differs from a decision; the legal draft needs
  a choice not in Open decision 1; a file outside Scope must change (X3).
- **Depends on:** U1–U6.

## Definition of done

- Two live Stripe subscriptions on one account: cancelling either leaves the
  plan of the other in force, and events of the two in any order give the
  same result (U1 tests).
- `/checkout` refuses while any subscription in any store is live, and
  opening it expires the customer's other open sessions.
- On a real iOS device (sandbox) and a real Android device (license
  tester), a user can buy, restore, upgrade, downgrade and cancel, and
  `/me` follows each step within one notification. A refund ends the plan.
- A plan bought in one store is described on the other platforms by text
  only, with no link to another store, and offers no second purchase.
- An account with two subscriptions that will renew shows the duplicate
  banner on every platform.
- Deleting an account cancels its Stripe and Play subscriptions and warns
  about an App Store one beforehand.
- With no store configured, `/me` reports `purchase_channels` without it,
  its routes answer 404, and a self-hosted instance behaves as before.
- `docs/BILLING.md` documents all of it, and the owner steps are complete
  enough to configure both consoles from them.
