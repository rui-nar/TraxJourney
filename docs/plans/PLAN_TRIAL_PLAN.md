# Trial of a paid plan for new accounts — Plan for #718

Written during the silent run the owner asked for on 2026-12-07. Choices marked
**(orchestrator default, owner to confirm)** were taken without asking and are
listed again under Open decisions.

## Problem

The first thing an account coming from another travel journal does is import
its past trips. On the Free plan (1 trip, 10 days per trip, 500 MB) that import
is refused before the user has seen one of their own journeys on the map. The
owner decided on 2026-12-07:

- the Free limits stay as they are;
- a new account gets a time-limited trial of a paid plan, which raises the
  number of trips among the other limits;
- when the trial ends, everything the account holds stays accessible
  (viewable, shareable, exportable), but no further data can be added.

Nothing of this exists. No code grants a plan for a limited time, and an
account that holds more than its plan allows can still add data along most
paths.

## Current state

- `src/billing/entitlements.py:174` `plan_for`: billing off ⇒ top plan; else
  `Subscription.admin_override_plan` wins outright (no expiry); else the
  governing `StoreSubscription` row; else `free`.
- The limits only refuse growth past a limit: one more trip
  (`ensure_project_quota`), bytes that overflow (`ensure_storage_quota`), a
  date that lengthens a trip (`ensure_trip_span_quota`, which says so at
  lines 445–448). An account already over a limit keeps adding whatever does
  not grow that one number: a memory without a photo, an activity inside the
  trip's dates, a transport segment, an encounter, a person.
- Accounts are created in `api/auth.py`: `register` (289), `google_login`
  (389), `apple_login` (490), and the legacy path in `login` (268) for a
  `LocalUser` with no profile. `src/admin/bootstrap.py:42` seeds the admin.
  Only the Apple path is one transaction. No `Subscription` row exists at
  sign-up; `_ensure_account_row` (`api/billing.py:366`) creates it on the
  first `GET /api/billing/me`.
- `GET /api/billing/me` returns `BillingMeOut` (`api/billing.py:146–217`).
  `status` is `"none"` when no store row governs.
- A refusal is `QuotaExceeded` (`src/exceptions/errors.py:39`), mapped to 402
  `{detail, code: "quota_exceeded", resource, plan, limit, used, needed}` at
  `api/router.py:349`.
- Client: `isPaid => plan != 'free'` (`billing_service.dart:173`) and
  `showUpgradeSheet(subscribed: error.plan != 'free')` (`upgrade_sheet.dart`)
  both read any non-free plan as a paid subscription.
- The admin view computes the plan itself in `_billing_fields`
  (`api/admin.py:211–232`), not through `plan_for`.
- Periodic jobs are registered in `lifespan` (`api/router.py:177–258`) on an
  APScheduler; e-mails go through `src/email/` (English only).
- Alembic has one head, `b5d2f8a1c937`.
- Store-native trials and offer codes were left out of scope in
  `docs/plans/BILLING_STORES_PLAN.md`.

## Decisions

1. **The trial is a server-side grant that expires, with no payment method.**
   It behaves the same on web, Android and iOS, and it is not a purchase, so
   the 14-day withdrawal logic, the stores and Stripe are untouched.
   *Rules out:* store-native trials (Stripe `trial_period_days`, App Store
   introductory offers, Play free-trial phases): three implementations, a
   payment method up front, and an automatic first charge the owner did not
   ask for. **(orchestrator default, owner to confirm)**

2. **A new table, `plan_grant`,** one row per grant: `user_info_id`, `plan`,
   `source` (`"trial"` for now), `starts_at`, `ends_at`, `created_at`,
   `reminder_sent_at`, `ended_notice_sent_at`. Unique on
   `(user_info_id, source)`: that constraint is what makes the trial once per
   account. *Rules out:* three columns on `Subscription` — that row is created
   lazily, and the referral offer (#717) needs the same expiring grant with
   another `source`.

3. **Which plan, how long: `tier_2` for 14 days,** from `TRIAL_PLAN` and
   `TRIAL_DAYS`, read per call like the other billing settings.
   `TRIAL_DAYS=0`, or a `TRIAL_PLAN` that is not a paid plan, turns trials
   off without a release. Tier 2 (10 trips, 365 days per trip, 20 GB) covers
   almost any import. **(orchestrator default, owner to confirm)**

4. **The trial starts when the account is created,** in the three sign-up
   paths (`register`, `google_login`, `apple_login`) and only while
   `billing_enabled()`. Not in the legacy branch of `login`, not for the
   seeded admin, not for accounts that already exist when this ships.
   `ends_at = starts_at + TRIAL_DAYS × 86400`, server clock. A failure to
   write the grant never fails the sign-up: it is logged at ERROR and the
   account starts on Free. *Rules out:* granting lazily on the first `/me`
   (the plan would be wrong for any request made before it).
   **(existing accounts get no trial: orchestrator default, owner to confirm)**

5. **The plan in force is the stronger of what the account pays for and its
   live grants.** `plan_for` becomes: billing off ⇒ top plan; admin override
   ⇒ that plan (unchanged); else the higher-ranked of the governing
   subscription's plan and any grant with `starts_at <= now < ends_at`. A
   grant can therefore never lower a paid plan, and buying Tier 1 during a
   Tier 2 trial keeps Tier 2 until the trial ends. The rule is one pure
   function.

6. **An account over its plan cannot add data; it can do everything else.**
   A new check, `ensure_can_add(sess, owner_id, project_id=None)`, raises
   `QuotaExceeded` when quotas are enforced and the owner
   - owns more trips than the plan allows, or
   - stores more bytes than the plan allows, or
   - (when `project_id` is given) that trip is longer than the plan allows.

   It is called by every route that creates trip or account data (list in
   U3). Reading, editing, deleting, sharing, commenting, exporting, posters
   and videos are not touched: deleting is how an account gets back inside
   its plan. The refusal reuses the existing resources (`projects`,
   `storage`, `trip_days`) with `needed = used`, so the upgrade sheet
   recommends the plan that covers what the account already holds. Each
   reason has its own wording (trips, storage, the length of this trip); none
   tells the user to remove trips when trips are not the reason.
   The rule applies to every over-plan account, whatever put it there (trial
   ended, subscription ended, downgrade): one rule, not one per cause.
   *Rules out:* a read-only flag set when the trial ends (a second source of
   truth that upgrading, deleting and the nightly reconcile would all have to
   clear). **(scope beyond ex-trial accounts: orchestrator default, owner to
   confirm)**
   *Restoring is not adding (added during delivery, U3):* an import in
   replace mode onto an existing trip — the JSON trip import and the ZIP
   import — is exempt from this check. It stays under the checks that were
   already there (storage for the incoming bytes; the trip-length check that
   stops a replacement making the trip longer). It is an honour rule: a
   replace is not checked for adding nothing. Without the exemption an
   over-plan account could not restore a trip from its own backup.
   Creating a trip — the plain create and an import as a new trip — is
   governed, as before, by the trip-count check (and a ZIP's incoming bytes
   by the storage check), not by this check: an account over on storage only
   can still create an empty trip or import a photo-less trip file; adding
   into it is then refused (I1-3). **(orchestrator defaults, owner to
   confirm)**

7. **What the API says.** `GET /api/billing/me` gains, additively:
   - `trial`: `null`, or `{plan, plan_name, ends_at}` while a trial grant is
     live;
   - `trial_grants_plan`: true when the plan in force comes from the trial and
     not from a subscription or an override;
   - `trial_ended_at`: unix seconds of a trial that is over, else `0`;
   - `over_plan_reasons`: the list of reasons Decision 6 would refuse for,
     out of `"projects"`, `"storage"` and `"trip_days"` (the last when at
     least one owned trip is longer than the plan allows). Empty when quotas
     are not enforced, so the client never announces a pause that does not
     happen;
   - `over_plan`: true when that list is not empty;
   - `subscribed_plan`: the plan the account pays for through a live
     subscription, `"free"` when there is none. During a trial it can be
     weaker than `plan`; it is what the plan page treats as the current
     subscription.

   One rule computes the reasons, `over_plan.reasons` (U1), and the refusal
   (U3), `/me` (U4) and the e-mail (U5) all call it.

   The 402 body gains `subscribed` (true when the refused account has a live
   subscription in any store), so the upgrade sheet knows whether to start a
   checkout or a plan change without guessing from `plan`, which during a
   trial is not what the account pays for. `plan` and `status` keep their meaning: during a trial with
   no subscription, `plan` is the trial's plan and `status` is `"none"`.

8. **What the user is told.**
   - In the app: a notice on the trips screen and on the plan page while the
     trial runs ("Tier 2 is included until 21 December. Nothing is charged
     when it ends."), and another when the account is over its plan
     ("Everything you have stays available. Adding is paused because this
     account holds more than your plan covers", followed by the reasons —
     the exact text is in U6 step 5). During a trial every paid plan stays buyable.
   - By e-mail: one message three days before the end and one at the end,
     sent by an hourly job, at most once each, skipped when the account pays
     for a plan at least as strong as the trial's. English, like every other
     e-mail. The "ended" message says adding is paused only when
     `over_plan.reasons` is not empty for the plan in force after the trial,
     which also means only when quotas are enforced.
   The wording never says "free trial" next to a price and never implies a
   charge, because nothing converts by itself.

9. **Admin.** `_billing_fields` resolves the plan through the same pure
   function and adds `trial_ends_at`; the admin chip shows
   "Tier 2 · Trial until <date>".

10. **Self-hosted servers.** With billing off nothing is granted, shown,
    refused or mailed.

## Review envelope

REVIEW.md defaults apply, with these additions:

- **A second account gets a second trial.** Nothing ties a trial to a person,
  an e-mail address that was deleted, or a device. Accepted: a trial's data
  stays in the account that made it, and a deleted account leaves no trace by
  design (privacy). Findings about trial farming through new accounts are
  outside the envelope.
- **Time is the server's clock.** No client input reaches the grant: not the
  plan, not the dates.
- **The notice job runs in the one API process (E1).** Two processes sending
  the same notice is outside the envelope.
- **Trial e-mails go to the account's address whether or not it was
  verified,** like the other account e-mails. (Reviewer's envelope question,
  answered by the orchestrator; owner to confirm.)
- **Either enforcement mode may be live when the first trials end.** Whether
  production enforces quotas is the owner's setting and not visible from the
  repository, so nothing in the plan may assume one mode.
- **Quotas off (`BILLING_ENFORCE_QUOTAS` unset):** a trial is granted and
  shown but nothing is refused, before or after it. That is the existing
  "measured, not enforced" mode and is not a defect.

## Boundaries crossed

- **Schema:** one new table, `plan_grant`, one migration on top of
  `b5d2f8a1c937`. Downgrade drops it. No existing row changes.
- **Stored data:** none changed. Account deletion deletes the account's
  grants.
- **API contract (E5):** `BillingMeOut` gains six fields and the 402 body
  one; all additive, and a client that ignores them still works: it shows the
  trial's plan name as the current plan and offers checkout. No mobile build
  is in the stores yet.
- **Behaviour change for existing accounts:** with quotas enforced, an
  account already over its plan can no longer add data (Decision 6). Before,
  it could add anything that did not grow the exceeded number.
- **Export formats:** none.

## Conventions

- Every new environment variable is added to `.env.example` in the same unit
  that reads it (`tests/test_env_example.py`).
- New functions that depend on time take `now: float | None = None`.
- Commits that change what a user sees carry a `Release-Note:` trailer in
  English (`docs/RELEASING.md`).
- After any rebase, `alembic heads` must print exactly one head.

## Open decisions

| # | Decision | Default taken | Affects | Decide by |
|---|---|---|---|---|
| O1 | Trial plan and length | Tier 2, 14 days (env) | U1 defaults, copy | Before the soft launch; a config change |
| O2 | Existing accounts | No trial | U2 | Before deploy |
| O3 | Over-plan pause applies to every over-plan account, not only after a trial | Yes | U3 | Before `BILLING_ENFORCE_QUOTAS` is on in production |
| O4 | App Store / Play acceptance of a trial that is not a store offer | Not confirmed by either store's published rules; `TRIAL_DAYS=0` switches it off | Launch QA (#583) | Before store submission |
| O5 | Terms wording for the trial (`legal/terms.html` is still marked DRAFT) | Drafted in U7 | U7 | Before launch |
| O6 | Groups, comments, likes and activity splits are not "adding data" | Exempt | U3 | Any time |

## Execution units

### Wave 1

#### U1 — Grants and the plan in force

- **Goal:** A stored, expiring grant exists and `plan_for` honours it without
  ever lowering a paid plan.
- **Scope:**
  - `models/billing.py` (new `PlanGrant` model only);
  - one new migration in `alembic/versions/`;
  - `src/billing/grants.py` (new);
  - `src/billing/over_plan.py` (new, `reasons` only);
  - `src/billing/entitlements.py`;
  - `src/exceptions/errors.py` (`QuotaExceeded` only);
  - `api/router.py` (`_quota_handler` only);
  - `src/auth/account_deletion.py` (the billing-table block only);
  - `.env.example`;
  - `tests/test_plan_grants.py` (new);
  - `tests/test_account_deletion_owned_tables.py`, only if it fails.
- **Context:**
  - Read Decisions 2, 3, 5 and 10.
  - Migration example: `alembic/versions/b5d2f8a1c937_add_passwordreset.py`
    (a table with a CASCADE foreign key and unique indexes).
  - `governing_row` and `plan_from_subscription` in `entitlements.py` are the
    examples of pure rules with a `now` argument.
  - Test fixture pattern: `tests/test_quota_enforcement.py:41–81` (`env`,
    `_enforcing`).
- **Do:**
  1. Add `PlanGrant` (`__tablename__ = "plan_grant"`) with the columns of
     Decision 2, a CASCADE foreign key to `userinfo.id`, an index on
     `user_info_id`, and `UniqueConstraint("user_info_id", "source")`.
  2. Add the migration; its `down_revision` is the current single head.
  3. In `src/billing/grants.py`:
     - `TRIAL = "trial"`;
     - `trial_config() -> tuple[str, int] | None`: plan and days from
       `TRIAL_PLAN` (default `tier_2`) and `TRIAL_DAYS` (default `14`); `None`
       when days ≤ 0, the plan is not in `PAID_PLANS`, or the value does not
       parse;
     - `live_grants(sess, user_info_id, now)`: rows with
       `starts_at <= now < ends_at`;
     - `trial_row(sess, user_info_id)`: the account's trial row or `None`;
     - `stronger(plan_a, plan_b) -> str`: pure, by `PLAN_ORDER`; an unknown
       plan ranks as `free`.
  4. In `entitlements.py`, add
     `plan_state(sess, user_info_id, now=None) -> PlanState`, a frozen
     dataclass with `plan` (the plan in force), `from_trial` (true only when
     no override applies and a trial grant outranks the paid plan),
     `subscribed_plan` (what the governing store row grants now, `free` when
     none does) and `subscribed` (a store row with a live status exists,
     `subscription_is_live`). Make `plan_for` return `plan_state(...).plan`.
     Billing off still returns the top
     plan first.
  5. Give `QuotaExceeded` a `subscribed: bool | None = None` keyword and fix
     its stale `resource` comment (it also carries `videos` and
     `video_height`). Make every `ensure_*` in `entitlements.py` pass
     `subscribed` from `plan_state`. `_quota_handler` adds `"subscribed"` to
     the 402 body when it is not `None` (`api/video.py` raises its own
     `video_height` refusal and is not in this unit's Scope).
  6. In `src/billing/over_plan.py`, add
     `reasons(sess, owner_id, project_id=None, plan=None, now=None) ->
     list[Reason]` where `Reason` is a small frozen dataclass
     (`resource`, `limit`, `used`). It returns, in this order: `projects`
     when the owner owns more trips than the plan allows; `storage` when it
     stores more bytes; `trip_days` when the trip `project_id` is longer than
     the plan allows or, with no `project_id`, when any owned trip is (then
     `used` is the longest one's length). A value exactly on a limit is
     inside the plan. `plan` defaults to the plan in force. It does **not**
     look at `quotas_enforced()`: callers decide that. Reuse `project_count`,
     `storage_used`, `trip_days_used`.
  7. Delete the account's `PlanGrant` rows in `delete_user_and_data`, next to
     `StoreSubscription`.
  8. Add `TRIAL_PLAN` and `TRIAL_DAYS` to `.env.example` in the billing block,
     commented like their neighbours.
- **Acceptance:** `tests/test_plan_grants.py` covers:
  - no grant ⇒ plan unchanged in every existing case;
  - live trial, no subscription ⇒ trial plan, `from_trial` true,
    `subscribed` false;
  - trial weaker than the paid plan ⇒ paid plan, `from_trial` false;
  - trial stronger than the paid plan ⇒ trial plan until `ends_at`, the paid
    plan from `ends_at` on (boundary instants included);
  - admin override present ⇒ the override, `from_trial` false;
  - billing off ⇒ top plan with a grant row present;
  - `trial_config` for unset, `0`, negative, non-numeric, `free`, unknown plan;
  - a second trial row for the same account violates the constraint;
  - a 402 from `ensure_project_quota` carries `subscribed` false for a
    trial-only account and true for a Tier 1 subscriber on a Tier 2 trial;
  - `over_plan.reasons`: inside the plan, exactly on each limit, over each
    limit alone and over all three (order), with and without `project_id`,
    with an explicit `plan`.
  Commands: `uv run python -m pytest tests/test_plan_grants.py
  tests/test_alembic_migrations.py tests/test_account_deletion_owned_tables.py
  tests/test_env_example.py tests/test_billing_plans.py
  tests/test_quota_enforcement.py -q`, and `uv run python -m pytest
  --collect-only -q` on the whole suite.
- **Out of scope:** creating grants at sign-up (U2); refusing anything with
  `over_plan.reasons` (U3);
  `/me` (U4); changing how the admin override wins.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed; `alembic heads` shows more
  than one head; `test_models_in_sync_with_migrations` cannot be made to pass
  without touching another model.
- **Depends on:** —

### Wave 2

#### U2 — Start the trial at sign-up

- **Goal:** An account created by e-mail registration, Google or Apple
  sign-in gets its trial grant; nothing else does.
- **Scope:** `api/auth.py` (`register`, `google_login`, `apple_login` only);
  `src/billing/grants.py` (add `start_trial` only);
  `tests/test_trial_signup.py` (new).
- **Context:**
  - Read Decision 4.
  - The three handlers and their commit points: `api/auth.py:289–331`,
    `:372–400`, `:480–533`.
  - Registration tests to imitate: `tests/test_registration_email.py`,
    `tests/test_google_auth.py`, `tests/test_apple_auth.py`.
- **Do:**
  1. `start_trial(sess, user_info_id, now=None) -> PlanGrant | None` in
     `grants.py`: returns `None` when billing is off, `trial_config()` is
     `None`, or the account already has a trial row; otherwise adds the row
     to the session (no commit).
  2. Call it in each of the three handlers only on the branch that has just
     created the `UserInfo`, before that branch's commit, so the grant lands
     with the profile. In `apple_login` it must stay inside the single
     existing commit.
  3. Wrap the call so that an exception is logged at ERROR with the account
     id and does not fail the sign-up; the session must still be usable for
     the handler's own commit (use a SAVEPOINT, `sess.begin_nested()`).
- **Acceptance:** `tests/test_trial_signup.py`:
  - each of the three paths creates exactly one trial row with the configured
    plan and `ends_at - starts_at == days × 86400`;
  - signing in again (all three paths) creates no second row and does not
    move the dates;
  - billing off, `TRIAL_DAYS=0`: no row;
  - the legacy `login` branch and `seed_admin`: no row;
  - `start_trial` raising: the sign-up still returns 200 and the account
    exists.
  Command: `uv run python -m pytest tests/test_trial_signup.py
  tests/test_registration_email.py tests/test_google_auth.py
  tests/test_apple_auth.py tests/test_email_verification.py -q`.
- **Out of scope:** trials for existing accounts; an admin "grant a trial"
  control; requiring a verified e-mail.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed; the grant cannot join the
  Apple path's single commit.
- **Depends on:** U1.

#### U3 — An over-plan account cannot add data

- **Goal:** Every route that creates trip or account data refuses with 402
  when the owner is over the plan, and nothing else changes.
- **Scope:**
  - `src/billing/over_plan.py` (add `ensure_can_add` only);
  - `api/memories.py`, `api/journal.py`, `api/activities.py`, `api/strava.py`,
    `api/segments.py`, `api/people.py`, `api/encounters.py`,
    `api/project_transfer.py` — only the create handlers listed below;
  - `tests/test_over_plan.py` (new).
- **Context:**
  - Read Decision 6 and Open decision O6.
  - `ensure_trip_days_quota` (`entitlements.py:400`) is the example: same
    signature style, same early return when quotas are not enforced, same
    owner (`resolve_trip(...).user_info_id`, `_owner_id_of`,
    `person_owner_dir_id`).
  - `project_count`, `storage_used`, `trip_days_used`, `plan_state` and
    `limits_for` already exist; import them, do not copy them.
- **Do:**
  1. `over_plan.ensure_can_add(sess, owner_id, project_id=None, now=None)`:
     returns at once when quotas are not enforced; otherwise raises
     `QuotaExceeded` for the first of U1's `reasons(...)` with
     `needed = used`, `subscribed` from `plan_state`, and one message per
     resource:
     - `projects`: "This account has <used> trips and your plan covers
       <limit>. Everything you have stays available. To add more, choose a
       plan or remove some trips.";
     - `storage`: "This account stores <used> of photos and your plan covers
       <limit>. Everything you have stays available. To add more, choose a
       plan or remove some photos." (sizes formatted like the plan cards,
       `plans._format_bytes`);
     - `trip_days`: "This trip is <used> days long and your plan covers
       <limit>. Everything in it stays available. To add to it, choose a
       plan.".
     Without a `project_id` only the account-level reasons apply (do not
     refuse a person because some other trip is long).
  2. Call it, before any write and before any background task is queued, in:
     - `POST /api/memories/` (not on the early returns that adopt an existing
       memory), `POST /api/memories/{id}/photos`,
       `POST /api/memories/{id}/photos/from-url`,
       `POST /api/memories/{id}/photos/resync`;
     - `POST /api/journal/`, `POST /api/journal/{id}/photos`,
       `POST /api/journal/{id}/photos/from-url` (owner = the trip's owner);
     - `POST /api/projects/{trip_id}/activities`, `…/import-gpx`,
       `…/import-gpx-tracks`;
     - `POST /api/projects/{trip_id}/strava/sync`;
     - `POST /api/projects/{trip_id}/segments`;
     - `POST /api/people/`, `POST /api/people/{id}/avatar` (account level:
       no `project_id`);
     - `POST /api/encounters/`;
     - `POST /api/projects/import` and `/import-zip` when they replace an
       existing trip (a new trip is already refused by
       `ensure_project_quota`).
  3. Leave alone: every PUT, PATCH and DELETE; comments and likes; groups;
     activity split; photo replace; the Immich upgrade job; posters, videos,
     shares, invites.
- **Acceptance:** `tests/test_over_plan.py`, with billing and enforcement on:
  - one parametrised test per route in step 2: an owner over the trip limit
    gets 402 with `code == "quota_exceeded"` and `needed == used`, and no row
    or file was written;
  - the same routes succeed for an owner exactly on every limit;
  - a companion adding to an over-plan owner's trip is refused;
  - a GET, a PUT (memory title), a DELETE (a trip) and a share-link creation
    succeed for the over-plan owner, and after deleting down to the limit the
    create succeeds;
  - enforcement off: nothing is refused;
  - storage over the limit refuses a text-only memory;
  - a trip longer than the plan refuses an activity inside its dates, with
    the trip-length message, while a person can still be added;
  - each of the three messages names the right numbers.
  Commands: `uv run python -m pytest tests/test_over_plan.py
  tests/test_quota_enforcement.py tests/test_trip_days_quota.py
  tests/test_import_trip_days_quota.py tests/test_usage_accounting.py -q`.
- **Out of scope:** the from-url background tasks swallowing a storage
  refusal (#716); journal photo storage being charged to the writer; any
  change to `ensure_*` in `entitlements.py`.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed; a listed route has no way
  to know the trip's owner before it writes; an existing test encodes the old
  "over-plan accounts may add" behaviour (report it, do not bend it).
- **Depends on:** U1.
- **Known gap (R1-4, deferred):** the client offers the upgrade sheet only
  for some of these routes; the others show the server's message as an error.
  #716 gives every refusal the upgrade sheet.

#### U4 — `/me` and the admin view report the trial

- **Goal:** The API reports a running trial, an ended one and the over-plan
  state; the admin view shows the same plan `plan_for` computes.
- **Scope:** `api/billing.py` (`BillingMeOut` and the function that fills
  it); `api/admin.py` (`_billing_fields`, its response model, and its two
  callers `stats` and `search_users`, for the grants query only);
  `tests/test_billing_trial_api.py` (new); `tests/test_billing_api.py` and
  `tests/test_billing_me_in_force.py`, only if a shape assertion breaks.
- **Context:**
  - Read Decisions 7 and 9.
  - `withdrawal_open` / `withdrawal_closes_at` in `BillingMeOut` are the
    example of an additive pair with documented defaults.
  - The store routes (`api/billing_app_store.py:144`,
    `api/billing_play.py:124`) return the same model through the same filler:
    confirm they pick the new fields up without being edited.
- **Do:**
  1. Add `trial: TrialOut | None = None`, `trial_grants_plan: bool = False`,
     `trial_ended_at: float = 0.0`, `over_plan: bool = False`,
     `over_plan_reasons: list[str] = []`, `subscribed_plan: str = "free"` to
     `BillingMeOut`, each with a description.
  2. Fill them: `trial` while the trial row is live; `trial_grants_plan` from
     `plan_state`; `trial_ended_at` when the row exists and has ended;
     `over_plan_reasons` from U1's `over_plan.reasons(sess, user_info_id)`
     (resources only) when quotas are enforced, else empty; `over_plan` from
     that list; `subscribed_plan` from the governing store row through
     `plan_from_subscription`, `"free"` when no row grants a plan.
  3. `_billing_fields`: resolve the plan with the same rule as `plan_state`
     (pass the grants in; keep it free of extra queries per user beyond one
     grants query for the page), add `trial_ends_at`.
- **Acceptance:** `tests/test_billing_trial_api.py`:
  - no trial ⇒ the six fields at their defaults and every existing key
    unchanged;
  - live trial ⇒ `plan == "tier_2"`, `status == "none"`, `trial.ends_at`
    set, `trial_grants_plan` true;
  - trial plus a stronger subscription ⇒ `trial_grants_plan` false;
  - ended trial with 3 trips ⇒ `plan == "free"`, `trial is None`,
    `trial_ended_at > 0`, `over_plan` true and
    `over_plan_reasons == ["projects"]` with enforcement on, false and empty
    with it off;
  - ended trial with one 60-day trip ⇒ `over_plan_reasons == ["trip_days"]`;
  - Tier 1 subscription during a Tier 2 trial ⇒ `plan == "tier_2"`,
    `subscribed_plan == "tier_1"`;
  - billing off ⇒ defaults;
  - admin search and stats show the trial plan and `trial_ends_at`.
  Command: `uv run python -m pytest tests/test_billing_trial_api.py
  tests/test_billing_api.py tests/test_billing_me_in_force.py
  tests/test_admin_auth.py -q`.
- **Out of scope:** `/api/billing/plans`; an admin control to grant or end a
  trial.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed; the store routes do not
  share the filler.
- **Depends on:** U1.

#### U5 — Trial e-mails

- **Goal:** An account on a trial is told by e-mail three days before it ends
  and when it has ended, once each.
- **Scope:** `src/billing/trial_notices.py` (new); `src/email/templates.py`;
  `src/email/templates/trial_ending.{txt,html}.jinja2` and
  `trial_ended.{txt,html}.jinja2` (new); `api/router.py` (one `add_job` in
  `lifespan`); `tests/test_trial_notices.py` (new).
- **Context:**
  - Read Decision 8.
  - Job example: `sweep_poster_jobs` (`src/poster/poster_job_runner.py:318`)
    and its registration at `api/router.py:227`.
  - E-mail example: `send_verification_email`
    (`src/auth/email_verification.py:102`) and its templates; capture in
    tests as `tests/test_email_verification.py:46–60` does.
- **Do:**
  1. `sweep_trial_notices(now=None) -> int`: no-op when billing is off or
     trials are off. When billing is on and trials are off, first count the
     trial rows with `ends_at > now - 7 days` that still miss a stamp; if
     there are any, log one WARNING per sweep ("trials disabled; N running or
     recently ended trials will get no notice") — the guard for R1-5. For
     each trial row with `reminder_sent_at == 0` and
     `ends_at - 3 days <= now < ends_at`: stamp `reminder_sent_at`, commit,
     then send "ending". For each with `ended_notice_sent_at == 0` and
     `now >= ends_at`: stamp, commit, then send "ended". Stamp first, so a
     crash never sends twice.
  2. Skip the send (but still stamp) when the account has no e-mail address,
     or pays for a plan at least as strong as the trial's.
  3. An ended trial more than 7 days old when first seen is stamped without
     sending (a server that was down must not mail stale news).
  4. Never raises: one failing account is logged and the sweep goes on.
  5. Register it hourly in `lifespan`, API role only, next to the other
     billing job.
  6. Templates state the plan name, the end date (UTC, written out), that
     nothing is charged, that everything stays available, and link to
     `/settings/plan` on `FRONTEND_ORIGIN`. The "ended" message says adding
     is paused only when `quotas_enforced()` and U1's
     `over_plan.reasons(sess, user_info_id)` is not empty for the plan in
     force after the trial, and it names those reasons (trips, photo
     storage, trips longer than the plan covers).
- **Acceptance:** `tests/test_trial_notices.py`: each window boundary; each
  notice sent once across repeated sweeps; skip-but-stamp cases; the stale
  case; billing off; trials off with a running trial logs the WARNING and sends
  nothing; the "ended" text with enforcement off, with a Tier 1 subscriber
  holding 2 trips (no pause sentence), and with a Free account holding one
  60-day trip (pause sentence naming trip length); a mailer that raises for one account does not stop the
  next; the rendered text contains the plan name and the date and no
  unrendered `{{`.
  Command: `uv run python -m pytest tests/test_trial_notices.py -q`.
- **Out of scope:** localisation; a start-of-trial e-mail; unsubscribe
  handling (these are service messages about the account's plan).
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed; `legal/privacy.html` does
  not cover service e-mails about the account (report the sentence).
- **Depends on:** U1.

### Wave 3

#### U6 — Client: show the trial and the pause

- **Goal:** The app shows a running trial, lets the user buy any plan during
  it, and explains the pause when the account is over its plan.
- **Scope:** `flutter_client/lib/src/billing/` (`billing_service.dart`,
  `plan_screen.dart`, `billing_section.dart`, `plan_widgets.dart`,
  `upgrade_sheet.dart`, and one new file `trial_notice.dart`);
  `flutter_client/lib/src/projects/projects_screen.dart` (the notice slot
  only); `flutter_client/lib/src/admin/admin_screen.dart` (`_PlanChip` /
  `_PlanCell` only); tests under `flutter_client/test/billing/`,
  `test/projects/` and `test/admin/`.
- **Context:**
  - Read Decisions 7–9 and `design_tokens.dart` (all new UI uses the tokens).
  - The "Limits are being measured but not enforced yet" note
    (`plan_screen.dart:385–391`) is the example of a notice driven by a `/me`
    field; `adminOverride`'s "Granted" chip (`plan_widgets.dart:282`) is the
    example for the admin chip.
  - Existing tests to extend: `billing_service_test`, `plan_screen_test`,
    `billing_section_test`, `plan_picker_test`, `projects_quota_test`,
    `admin_screen_test`.
- **Do:**
  1. Parse `trial`, `trial_grants_plan`, `trial_ended_at`, `over_plan`,
     `over_plan_reasons`, `subscribed_plan` in the billing status (absent ⇒ defaults, for an older server) and `subscribed`
     in `QuotaError` (nullable: absent on an older server and on a
     `video_height` refusal).
  2. `isPaid` becomes false when `trialGrantsPlan` and `status == 'none'`.
     Check every use listed in the plan's Current state: the label
     "See plans & upgrade", the post-checkout retry loop, and the
     delete-account warning must treat a trial-only account as not paying.
  3. `showUpgradeSheet`: `subscribed` is `error.subscribed` when the server
     sent it, and the old `error.plan != 'free'` when it did not. A
     subscriber on a trial must reach `change-plan`, a trial-only account
     `checkout` (R2-1).
  4. `PlanChoices`: only while `trialGrantsPlan` is true, the "current" card
     for purchase purposes is `subscribedPlan` instead of `plan`. In every
     other case it stays `plan`, as today — an admin-granted plan is still
     marked current and not offered for sale (R2-2), and a server that does
     not send the new fields changes nothing (R2-3). During a trial with no
     subscription no card is current and every paid plan has its buy button
     (Stripe on web, the store on mobile). With a subscription weaker than
     the running trial
     (Tier 1 bought during a Tier 2 trial), Tier 1 is the current card and
     Tier 2 and Tier 3 offer the change — the plan page must never send
     `change-plan` for the plan the subscription already has (R1-1).
  5. `TrialNotice` widget, two states:
     - running: "<plan> is included until <date>. Nothing is charged when it
       ends." with a "See plans" action;
     - over plan: "Everything you have stays available. Adding is paused
       because this account holds more than your plan covers:" followed by
       one line per entry of `over_plan_reasons` ("more trips than the plan
       includes", "more photo storage than the plan includes", "a trip longer
       than the plan covers"), with the same action.
     Shown at the top of the trips screen and of the plan page. No notice
     when neither applies. Dates use the app's existing date formatting.
  6. Admin chip: "<plan> · Trial until <date>" when `trial_ends_at` is in the
     future.
- **Acceptance:** widget and unit tests for: parsing with and without the new
  fields; `isPaid` in the four combinations of trial and subscription; buy
  buttons present for all paid plans during a trial; a Tier 1 subscription
  during a Tier 2 trial shows Tier 1 as current and a working change to
  Tier 2; both notices and their absence, the over-plan one for each reason; the upgrade sheet opened from a 402 with `subscribed` false (checkout),
  true (plan change) and absent (old rule); an admin-granted Tier 3 with no
  trial still shows Tier 3 as current with no buy button; the admin
  chip. Command: the Flutter suite in the test container
  (`flutter test test/billing test/projects test/admin test/settings`), then
  `flutter analyze`.
- **Out of scope:** the landing page; onboarding copy; localisation of the
  new strings beyond what the touched files already do.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed; the trips screen has no
  place for a notice without restructuring it.
- **Depends on:** U4.

#### U7 — Documentation and terms

- **Goal:** The trial and the over-plan pause are documented for operators
  and stated in the terms.
- **Scope:** `docs/BILLING.md`; `legal/terms.html`; `docs/LAUNCH_QA.md`.
- **Context:** Decisions 1–10; `docs/BILLING.md` sections "What the plans
  limit" (13), "Turning it on" (89), "Grace and cancellation" (322), "Not in
  scope yet" (1239); `legal/terms.html` section 7 (121–190, "Going over a
  limit" at 174–177); `tests/test_legal_pages.py` (date format, no
  placeholders).
- **Do:**
  1. `docs/BILLING.md`: a "Trial" section (what is granted, when, the two
     settings and how to switch it off, the plan-in-force rule, the e-mails,
     the admin view) and an "Over the plan" section (the rule, the routes it
     covers, what stays allowed); update "Not in scope yet" (store-native
     trials stay out); list the owner steps (set `TRIAL_*`, confirm
     enforcement, raise the trial with App Review).
  2. `legal/terms.html` section 7: a paragraph on the trial (no payment
     method, nothing charged at the end, once per account, may be changed or
     withdrawn for new accounts) and rewrite "Going over a limit" to the new
     rule. Update "Last updated". Keep the DRAFT marker.
  3. `docs/LAUNCH_QA.md`: checks for sign-up → trial shown, purchase during
     trial on each store, trial end with more than one trip.
- **Acceptance:** `uv run python -m pytest tests/test_legal_pages.py -q`; no
  sentence in the three files contradicts Decisions 1–10 (checked by reading).
- **Out of scope:** `legal/privacy.html` unless U5 reported a gap; the terms'
  existing omission of the video limits.
- **Latitude:** none.
- **Escalate if:** a file outside Scope is needed.
- **Depends on:** U3, U4, U5.

## Definition of done

- A new account on a billing-enabled server is on Tier 2 for 14 days without
  giving a payment method, on web, Android and iOS, and can import several
  long trips.
- After 14 days the account is on Free; every trip, memory and photo is still
  readable, shareable and exportable; creating or importing anything is
  refused with a message that says why and what stays available (the upgrade
  sheet on every such refusal is #716); deleting down to the
  Free limits, or upgrading, lifts the refusal.
- A paid plan is never lowered by a trial, before, during or after it.
- The user is told in the app during the trial and by e-mail before and at
  its end.
- `TRIAL_DAYS=0` switches trials off; a billing-off server shows no trace of
  them.
- One Alembic head; the whole Python suite and the Flutter suite pass.
