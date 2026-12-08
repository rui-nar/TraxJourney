# Admin funnel: sign-up → first trip → export → paid — Plan for #715

Silent run under the owner's instruction of 2026-12-07. Choices the owner has
not made are marked **orchestrator default, owner to confirm**.

## Problem

The launch plan's goal is paying subscribers. Nothing today says how many of
the people who sign up in a given week create a trip, make a poster or a
video, or start paying: the admin dashboard shows running totals and a
seven-day sign-up count. The owner wants this without adding a tracking
tool, and the privacy policy promises totals that are not linked to an
account or a device.

## Current state

- `GET /api/admin/stats` (`api/admin.py:311–383`) returns `totals` and one
  row per user. The admin screen (`flutter_client/lib/src/admin/
  admin_screen.dart`, `_buildContent` `:507–599`) stacks `_SectionCard`s.
- Every timestamp below is a float of epoch seconds.
- Sign-up: `UserInfo.created_at` (`models/user.py:63`). Admins are flagged
  (`is_admin`); nothing else distinguishes an account.
- First trip: `DBProject.user_info_id`, `created_at`
  (`models/project_db.py:44, 52`). Nothing records whether a trip was
  imported. No trip is created at sign-up.
- Poster: `DBPosterJob` (`user_info_id`, `status`, `created_at`); success is
  `done`. **Rows are deleted thirty days after they finish**
  (`sweep_poster_jobs`, `src/poster/poster_job_runner.py:318–350`).
- Video: `DBVideoJob` (`user_info_id`, `kind` `video | preview`, `status`,
  `created_at`). Rows are kept; a finished video becomes `expired`.
- Paid: `StoreSubscription` (`models/billing.py:73`), one row per external
  subscription, `created_at` set when the server first hears of it, then
  `plan` and `status` **overwritten in place**; `environment` is
  `production | sandbox | ""`. `Subscription.contract_started_at` is the
  latest Stripe contract only. No column says when an account first paid.
- Deleting an account hard-deletes its profile, trips, jobs and billing rows
  (`src/auth/account_deletion.py`).

So a report computed on the fly from these tables is right only for recent
weeks: poster use disappears after a month, a subscription's first state is
overwritten, and a deleted account vanishes from its week.

## Decisions

1. **A cohort is the accounts that signed up in one week**, Monday 00:00 UTC
   to the next. Admin accounts are left out, and so are accounts with no
   sign-up time (`created_at <= 0`: accounts older than the column, which
   `/stats` already treats as unknown) (R1-3).

2. **Each account is observed for 21 days from its own sign-up**
   (`FUNNEL_WINDOW_DAYS`, a constant). The trial lasts 14 days; this leaves a
   week to decide. A step counts for an account only if it happened inside
   that account's window. *Orchestrator default, owner to confirm.*
   *Rules out* 30 days: poster rows are deleted 30 days after they finish,
   which would be before a 30-day cohort closes.

3. **The steps**, each counted on its own (not as a subset of the one
   before):
   - `signed_up`: accounts in the cohort.
   - `first_trip`: owns at least one trip created inside the window. Created
     and imported trips are not told apart: nothing stored tells them apart.
     A trip deleted before the week is frozen leaves no trace and is not
     counted — an account that tried a trip and deleted it reads as "no
     first trip", and a pending week's count can go down (R1-1). Recording
     a deleted trip would be new recording about a person; the report says
     so instead.
   - `exported`: requested at least one poster that finished (`done`) or one
     video (`kind = video`, `done` or `expired`) inside the window. Previews
     do not count.
   - `paid`: has at least one `StoreSubscription` row first seen inside the
     window, not from a sandbox, whose status is not `none`, `incomplete`,
     `incomplete_expired` or `trialing` (a store's own trial is not a
     payment; none is offered today — delivery escalation, U1). A plan granted by an operator and the trial are
     not payments.

4. **A cohort is closed one day after its last account's window has
   ended**: week end + 21 days + 1 day (`FUNNEL_GRACE_DAYS`). The day lets
   a poster or video requested at the very end of a window finish, and a
   payment awaiting confirmation settle, before the week is frozen
   (U1R1-1). Steps are still counted only inside each account's 21 days. Until then it is `pending`: its counts are shown, its rates
   are not. A closed cohort with no sign-ups has no rates either.

5. **A closed cohort is frozen: its totals are stored once and served from
   the store from then on.** A table `funnel_cohort` (`week_start` — a date,
   unique —, `window_days`, `signed_up`, `first_trip`, `exported`, `paid`,
   `frozen_at`, `late`). An hourly job freezes every closed week that has
   sign-ups in it and no row yet. This is what keeps poster use, a
   subscription's first state and deleted accounts from changing a number
   after the fact. The rows hold totals per week and nothing about an
   account. `late` is set when a week is frozen more than one day after it
   closed (poster rows of its earliest accounts start to expire then) — the first run after this ships, or after an outage: its poster
   count may be low, accounts and trips deleted since are missing, and —
   for weeks before the `store_subscription` migration (`9be3e89ea3b6`),
   whose copied rows carry the time of their last event, not their first —
   paid starts may be low (R1-2). The report says so. A closed week with
   sign-ups that is still unfrozen one day after closing is reported
   `late` too; a week with no sign-ups is never late (R2-1). The caveat
   about paid starts holds for any week whose sign-ups predate that
   migration, late or not; the admin guide says so (R2-2).
   *Rules out* computing every week on the fly (wrong after a month, see
   above) and keeping poster rows forever (changes a retention the privacy
   policy describes).

6. **One read, admin only:** `GET /api/admin/funnel?weeks=12` (1–52) →
   `{window_days, cohorts: [{week_start, signed_up, first_trip, exported,
   paid, pending, late, first_trip_rate, exported_rate, paid_rate}]}`,
   newest first: the last `weeks` calendar weeks, whether or not they have
   sign-ups. Frozen weeks come from the table, pending ones — and a
   closed week not yet frozen — are computed. Rates are fractions of
   `signed_up`, `null` when pending or when `signed_up` is 0. A separate
   route, not a field of `/stats`: `/stats` is loaded on every visit of the
   screen and already walks every user.

7. **The admin screen gets a "Funnel" card**: one row per week — week,
   sign-ups, and for each step the count and, for a closed week, the
   percentage; a pending week says "in progress" where the percentage would
   be; a late week carries a note that names what
   may be low: posters, deleted accounts and trips, early paid starts. No chart.

8. **Nothing new is recorded about a person.** No source of a sign-up, no
   page view, no visitor counting (the issue's constraint). Share-link
   visits are not part of this funnel.

## Review envelope

REVIEW.md defaults apply, with these additions:

- The freeze job and an admin's read can run at the same moment, and two
  workers could run the job together: the unique `week_start` makes the
  second insert fail harmlessly; the job treats that as done.
- An account deleted before its week is frozen is not counted, at any step.
  Accepted: it is what erasure means. A trip deleted before the freeze is
  not counted either (Decision 3).
- A frozen week with one or two sign-ups keeps its counts after those
  accounts are deleted. The row names no account and no exact date; it is
  treated as a total. Listed for the owner under O1.
- The freeze job failing while the API runs is inside the envelope: the
  week is computed on the fly and reported `late` after one day.
- The operator restores an old backup: weeks frozen after the backup are
  frozen again, marked `late`. Accepted.
- Scale: one query per step over the accounts of the weeks asked for; tens
  of thousands of accounts.
- The operator already sees one row per account in `/stats`; weekly totals
  give an admin nothing they could not count there.
- An older app ignores the new route; a new app against an older server
  gets 404 and hides the card.

## Boundaries crossed

- **Schema:** one new table, `funnel_cohort`, one Alembic migration on the
  current head (`c8e1a4d7f2b6`). It references no account, so account
  deletion does not touch it.
- **API contract (F4), additive:** one new admin route.
- **Stored data:** weekly totals are kept without a time limit.

## Conventions

- Python tests run in the `vlo-pytest` container; Flutter tests in the
  Flutter test container. No `flutter build`.
- User-visible commits carry an English `Release-Note:` trailer.
- After any merge of `main`: `alembic heads` shows one head. Another branch
  (#716) adds a migration on the same head; whichever merges second moves
  its `down_revision`.

## Open decisions

- **O1 — privacy policy.** `legal/privacy.html:222–224` describes metrics
  as totals not linked to an account or device, and `:391` gives them 30
  days. Weekly sign-up totals fit the first sentence but are kept longer.
  The same goes for a week with very few sign-ups, whose counts outlive
  the accounts. Whether the policy should say so is the owner's call; this plan changes
  no legal text. Before the report is used on production.
- **O2 — the 21-day window** (Decision 2).

## Execution units

### Wave 1

#### U1 — Server: cohorts, the frozen table, the route

- **Goal:** An admin can read, per sign-up week, how many accounts reached
  each step, with closed weeks frozen.
- **Scope:** `models/admin_db.py` (new; or the models module where a table
  with no owner fits — follow the tree) and its registration where models
  are imported for `metadata`; `alembic/versions/<new>_add_funnel_cohort.py`;
  `src/admin/funnel.py` (new); `api/admin.py` (the route and its response
  models only); `api/router.py` (registering the hourly job beside the
  existing sweeps only); `tests/test_admin_funnel.py` (new); an existing
  test only if it lists every table or every admin route.
- **Context:** Decisions 1–6, 8. `PlanGrant` and migration `c8e1a4d7f2b6`
  are the example for a small table and its migration;
  `tests/test_alembic_migrations.py` covers migrations.
  `sweep_poster_jobs` and its registration (`api/router.py:233`) and
  `tests/test_poster_sweep.py` are the example for an hourly job.
  `tests/test_admin.py` (`engine`, `_admin_app`, `_mk_user` with
  `created_at`, `admin_client`; `TestRecentSignups.test_windowing`;
  `TestBillingFields.ctx` for subscription rows) is the example for the
  route tests. `_counts_by_user` (`api/admin.py:202`) is the query style.
- **Do:**
  1. Model and migration.
  2. `funnel.py`: `week_start(ts)`; `compute(sess, week, now)` → the four
     counts for one week by Decision 3 (grouped queries, no per-user loop
     of queries); `is_closed(week, now)`; `freeze_closed(sess, now)` →
     inserts the missing rows for closed weeks that have sign-ups, sets
     `late`, tolerates a concurrent insert; `report(sess, weeks, now)` →
     Decision 6's list.
  3. Route `GET /api/admin/funnel`, `require_admin`, `weeks` validated
     1–52, default 12.
  4. Register `freeze_closed` hourly, at a minute no other sweep uses.
- **Acceptance:** `tests/test_admin_funnel.py`, on a seeded database:
  each step counted, and not counted when it falls one second outside the
  account's window; a trip owned by someone else, a preview video, a failed
  poster, a failed video, a sandbox subscription, an `incomplete`
  subscription, a `trialing` subscription, an operator-granted plan and the trial do not count; an
  `expired` video and a canceled subscription first seen inside the window
  do; an admin account and an account with `created_at` 0 are in no cohort, and
  no week of 1969 or 1970 is ever frozen; a trip created inside the window
  and deleted before the freeze is not counted; `weeks=3` returns exactly
  the last three calendar weeks, empty ones included; a closed week with sign-ups left
  unfrozen for three days is reported `late`, an empty one is not; a week still inside its window is
  `pending` with `null` rates; a closed week has rates; a closed week with
  no sign-ups has `null` rates and is not frozen; after `freeze_closed`,
  deleting a counted poster row and a counted account changes nothing in
  that week's numbers; a week frozen three days after closing is `late`; a week is still
  `pending` 21 days after its end and closed a day later; a video requested
  in the last hour of a window and finished after the window, before the
  freeze, counts;
  running `freeze_closed` twice inserts once; a non-admin gets 403;
  `weeks=0` and `weeks=53` are refused; migration upgrade → downgrade →
  upgrade. `pytest tests/test_admin_funnel.py tests/test_admin.py
  tests/test_alembic_migrations.py tests/test_account_deletion_owned_tables.py
  -q` passes; `alembic heads` shows one head; `pytest --collect-only -q`
  collects.
- **Escalate if:** a status or environment value found in the code does not
  fit Decision 3's "paid".
- **Not in scope:** `/stats`; any new recording.

#### U2 — Client: the Funnel card

- **Goal:** The admin screen shows the report.
- **Scope:** `flutter_client/lib/src/admin/admin_service.dart`,
  `admin_screen.dart`; `flutter_client/test/admin/admin_screen_test.dart`
  (or a new test file beside it).
- **Context:** Decisions 6, 7. The "Overview" `_SectionCard` and
  `_UserTable` are the layout examples; `_FakeAdminService` and `_pump` in
  `admin_screen_test.dart` are the test helpers; `getLogLevel` is the
  example of a second call loaded beside the stats.
- **Do:** `AdminService.getFunnel({int weeks = 12})`; load it beside the
  stats without failing the screen when it fails (a 404 hides the card);
  the card per Decision 7, percentages rounded to whole numbers.
- **Acceptance:** widget tests: a closed week shows counts and percentages;
  a pending week shows counts and "in progress", no percentage; a late week
  shows its note, which names posters, deleted accounts and trips, and
  paid starts; a closed week with no sign-ups shows no percentage; a
  failing or 404 funnel call leaves the rest of the screen working and no
  card. `flutter analyze` clean; `flutter test test/admin` passes.
- **Not in scope:** charts; export.

### Wave 2

#### U3 — Documents

- **Goal:** The admin guide says what the Funnel card counts and what it
  cannot know.
- **Scope:** `docs/ADMIN.md`.
- **Context:** all Decisions; the "What it shows" section.
- **Do:** a "Funnel" subsection: cohort, window, each step's exact meaning,
  pending and late weeks (and what a late week may undercount: posters,
  deleted accounts and trips, paid starts), that paid starts may be low for any week
  whose sign-ups predate the store-subscription migration, late or not, that deleted accounts and deleted trips are not counted, that
  totals are frozen and kept, and that nothing about where a sign-up came
  from is recorded.
- **Acceptance:** `pytest tests/test_docs_layout.py
  tests/test_text_files_are_utf8.py tests/test_no_legacy_brand.py -q`.

## Definition of done

- An admin sees, per sign-up week, sign-ups, first trips, exports and paid
  starts, with percentages only for closed weeks.
- A closed week's numbers do not change when poster rows expire, a
  subscription changes or an account is deleted.
- Nothing new is stored about a person.
- One Alembic head; the full Python suite, `flutter analyze` and
  `flutter test` pass.
