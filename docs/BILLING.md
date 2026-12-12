# Billing and tier plans

Issue #121. Four plans — **Free** plus three paid tiers — with payments through
Stripe on the web, and through the App Store and Google Play in the mobile apps
(#581, see [In-app purchase](#in-app-purchase)).

**Self-hosting is not affected.** With no payment provider configured there is
no billing: the payment endpoints return 404, no paywall exists anywhere in the
client, and every account has unlimited trips and storage. The landing page's
"Self-hosted · AGPL · Unlimited projects, users" is enforced by
`billing_enabled()` returning False, not by good intentions.

## What the plans limit

| | Free | Tier 1 | Tier 2 | Tier 3 |
|---|---|---|---|---|
| Trips | 1 | 2 | 10 | unlimited |
| Photo storage | 500 MB | 5 GB | 20 GB | 50 GB |
| Days per trip | 10 | 100 | 365 | unlimited |
| Videos per month | 1 | 10 | 30 | unlimited |
| Video resolution | 720p | 1080p | 1080p | 1080p |

Every number is an environment variable (`FREE_MAX_TRIP_DAYS`,
`TIER_2_MAX_STORAGE_MB`, …), read per request — retuning them is a container
restart, not a release. So are the plan names and price labels, so the tiers can
be renamed or repriced without one either.

The pricing bullets shown in the app are **generated from these limits**, not
written alongside them: when both were maintained by hand they drifted apart
within a day.

Nothing else is gated, apart from the export mark described below.
Strava/Polarsteps sync, posters, sharing, companions and encounters are on
every plan. The video limits count renders started in the
current UTC calendar month (failed ones don't count); 1080p is the renderer's own
maximum, so a deployment without billing renders at it too.

### Only advertise what exists

Any other pricing bullet (`_EXTRA_FEATURES` in `src/billing/plans.py`) is a
promise to someone paying for it. `tests/test_plan_features_backed.py` fails CI
on any bullet that is not one of:

- a limit line, generated from the limits above;
- listed in that test with the routes that implement it. The list is the gate,
  and a reviewer reads each addition. The routes show where the feature lives
  and must still exist, but they do not prove it does what the line says;
- on `MARKETING_ONLY_FEATURES` in `plans.py`, which only the owner adds to.

The paid tiers used to list weekly or daily backups and priority support
(#432). None of it existed: every plan, Free included, shares one daily copy
of the whole server database on the same host, and there is no support tier.
Those lines come back when per-user backups, restore and a support channel are
built.

### Days per trip

A trip's length is its **calendar span — first day to last, inclusive, counting
the empty days in between**. A three-week ride with a rest week in the middle is
21 days, not 14: those days are still days of the trip, and the app shows them
as such.

The span is derived, not stored (`src/billing/trip_days.py`): it is the range
covered by the declared `trip_start`/`trip_end` *and* the dates of every
activity, memory, journal entry and transport segment in the trip. Anything that
would push the first or last day outwards is checked — creating or re-dating a
memory or journal entry, importing activities, adding a segment, declaring trip
dates.

Two rules keep this from being obnoxious:

* Dating something **inside** the existing span is always allowed, however full
  the plan is.
* A change is only ever refused if it makes the trip **longer**. A trip that was
  already over the limit when enforcement was switched on stays fully editable —
  it just cannot grow — and clearing a date is never refused.

Both rules are about this check alone. A trip that is already longer than the
plan covers is also *over its plan*: adding to it is paused whatever the date
(see [Over the plan](#over-the-plan)), while editing what it holds stays
allowed.

### Whose allowance

Storage and trip length are attributed to the **trip owner**: a companion
uploading photos to a shared trip, or dating a memory outside its span, spends
the owner's allowance, because it is the owner's trip and the owner's directory
the files land in. This holds for memory photos and for journal photos alike: a
companion's journal stays private to them, but its photos are stored in, and
counted against, the trip owner's storage (#726). The owner gets those bytes
back when the companion leaves the trip, is removed from it or deletes their
account, or when the owner deletes that companion's journal, which deletes its
entries and photos unread.

Videos are the exception: on a shared trip the **requester** renders and is
charged — a companion's render counts against the companion's own monthly quota
and resolution limit (`ensure_video_quota` in `src/billing/entitlements.py`).
Rendered videos are not counted as photo storage.

### The TraxJourney mark on exports

A poster, a trip video's end card and a share image carry the line
`Made with TraxJourney · traxjourney.com` (#713). The text is defined once per
language, `BRAND_MARK` in `src/brand.py` and `kBrandMark` in
`flutter_client/lib/src/core/brand.dart`. The address is the product's home,
not the server's `FRONTEND_ORIGIN`, so a self-hosted server that keeps the mark
still points at the project.

**Who may remove it.** `brand_mark_removable()` in `src/billing/entitlements.py`
is the one rule, and `GET /api/billing/me` and the video plan response report it
as `brand_mark_removable`:

* Billing off: yes, like every other limit.
* Billing on: only an account with a paid plan **of its own**. That is a
  subscription, or an administrator's override to a paid plan. An override to
  Free does not count, even over a live subscription.
* **A trial does not remove the mark.** Every new account starts in a trial, and
  that is when first exports are made, so counting it would switch the feature
  off for the exports it exists for. A subscriber whose trial outranks the plan
  they bought can remove it: the subscription is theirs.
* The rule does not look at `BILLING_ENFORCE_QUOTAS`. The mark is a plan
  feature, not a quota, so it applies as soon as `BILLING_ENABLED` is on.

**What the client sends.** The mark is shown by default, for everyone, and
nothing remembers the choice between exports. The poster and video dialogs offer
"Show the TraxJourney mark" only when `brand_mark_removable` is true. An older
server that does not send the field gets no switch, and the client sends
nothing.

**Poster and video: enforced on the server.** A request that says
`brand_mark: false` from an account that may not remove the mark is not refused
(no 402): the server renders with the mark and stores `true`. The requester is
the person asking for the export, so on a shared trip a companion's own plan
decides, as it does for video height. A request without the field, from an older
client, gets the mark.

**What is stored.** A poster's `request_json.config.brand_mark` is always
stored. A video's `request_json` has `brand_mark` only when it is `false`, so
existing rows and requests stay as they were. There is no migration. Jobs queued
before an upgrade carry no `brand_mark` and render with the mark.

**Share image: enforced in the client only.** The image is drawn on the device
and never reaches the server, so a modified client can drop the mark. That is
accepted: the client is AGPL and the image is the user's own map screenshot.
When the billing status has no `brand_mark_removable`, or it is false, the
client draws the mark.

**The map credit is not a plan feature.** Posters and videos print
`© Mapbox © OpenStreetMap` and share images `© Esri` on every plan, with the mark
on or off, and there is no option for it. On a video it is on the end card only.
On a poster the mark and the credit share one line at the bottom right, and a
title card dragged into that corner is moved up to clear it. On a share image
they sit in a strip along the bottom of the map area, above the elevation chart
if one is included.

The paid plan cards list "Exports without the TraxJourney mark".
`tests/test_plan_features_backed.py` only checks that the routes behind that
line exist, so the poster and video API tests also prove the gate (Free cannot
remove the mark, paid can).

## Turning it on

Two switches, deliberately separate:

```
BILLING_ENABLED=1          # sell plans; measure usage; show the plan UI
BILLING_ENFORCE_QUOTAS=1   # start refusing writes past the limit (402)
```

Enable the first one alone at first. Usage counters fill in, `/api/billing/me`
reports real numbers, and nobody is blocked. Flip the second only once you have
looked at what existing accounts actually use — otherwise everyone who grew
past 500 MB before the limits existed is locked out the moment you deploy.

## Trial

A new account starts on a trial of a paid plan, with no payment method and
nothing charged when it ends (#718). It is a server-side grant, not a purchase:
it behaves the same on web, Android and iOS, and the stores, Stripe and the
14-day withdrawal logic never see it. (Stripe's own `trialing` subscription
status, and store-native trials, are unrelated and not used.)

**What is granted.** One `plan_grant` row per account (`source = "trial"`,
`plan`, `starts_at`, `ends_at`, and the two notice stamps). The unique
constraint on `(user_info_id, source)` is what makes it once per account: a
trial that is over is never restarted. Dates come from the server clock only.
Deleting the account deletes its grants.

**When.** At the moment the account is created, in the three sign-up paths:
e-mail registration, Google and Apple sign-in, and only while billing is on.
Not for the legacy password sign-in of an account that has no profile yet, not
for the seeded admin, and not for accounts that existed before the trial
shipped. A failure to write the grant never fails the sign-up: it is logged at
ERROR and the account starts on Free.

**The two settings.** Read per call, like the other billing settings, so a
change is a container restart:

```
TRIAL_PLAN=tier_2   # tier_1, tier_2 or tier_3; blank = tier_2
TRIAL_DAYS=14       # blank = 14
```

`TRIAL_DAYS=0` (or less, or anything that is not a whole number), or a
`TRIAL_PLAN` that is not a paid plan, **switches trials off**: nobody new gets
one and no notice is sent. Trials already running keep running to their
`ends_at`, because the grant is stored. The notice sweep logs one WARNING per
hour while trials that are running or ended within 7 days still owe a notice
and trials are off, so switching them off is never silent.

**The plan in force.** `plan_state` / `plan_for` in `src/billing/entitlements.py`
decide, in this order: billing off gives the top plan; an admin override wins
outright; otherwise the stronger of the plan the governing subscription grants
and any grant with `starts_at <= now < ends_at`. On a tie the paid plan is the
one in force (`trial_grants_plan` is false). A grant therefore never lowers
a paid plan, and a plan bought during a stronger trial takes over when the
trial ends. During a trial with no subscription `plan` is the trial's plan and
`status` is `"none"`.

**What `/api/billing/me` adds.** All additive: `trial` (`{plan, plan_name,
ends_at}` while it runs, else `null`), `trial_grants_plan` (the plan in force
comes from the trial), `trial_ended_at` (unix seconds, `0` when there is no
ended trial), `subscribed_plan` (what the account pays for, `free` when
nothing; during a trial it can be weaker than `plan`), `over_plan` and
`over_plan_reasons` (see [Over the plan](#over-the-plan)). A 402 from a quota
check gains `subscribed` (a live subscription exists in any store), so the
client knows whether to start a checkout or a plan change. With billing off
none of this is shown.

**E-mails.** `sweep_trial_notices` (`src/billing/trial_notices.py`) runs hourly
in the API process, at most once per message per account: one three days
before the end and one at the end. Each is stamped on the grant row and
committed before it is sent, so a crash loses a notice and never sends it
twice. An account with no e-mail address, or one that already pays for a plan
at least as strong as the trial's (a live subscription or an admin override), is
stamped and not mailed. An ended trial first seen more than 7 days after its
end is stamped and not mailed, so a server that was down does not send stale
news. The messages are English, say nothing is charged, and link to
`/settings/plan`. The "ended" message says adding is paused only when quotas
are enforced and the account is over the plan in force after the trial, and
names the reasons. When the only reason is trip length, it says that adding to
a trip longer than the plan covers is paused, not that adding to the account
is. A trial whose whole length (`ends_at - starts_at`) is not longer than the
reminder window (3 days, so `TRIAL_DAYS` of 3 or less) gets no reminder, which
would arrive at sign-up: the reminder is stamped and not mailed. The "ended"
message is unaffected.

**Admin view.** The user list and the statistics resolve the plan through the
same combining rule as `plan_for` (`resolve_plan`) on what the account's
records hold, without the billing-off shortcut, and report `trial_ends_at` (`0` unless the trial is
what grants the plan). The chip reads "Tier 2 · Trial until <date>".

**Quotas not enforced.** With `BILLING_ENFORCE_QUOTAS` unset a trial is granted
and shown, but nothing is refused before or after it: the existing "measured,
not enforced" mode.

**Self-hosted.** With billing off nothing is granted, shown, refused or mailed.

## Over the plan

An account that holds more than its plan allows cannot add data; it can do
everything else (#718). The rule does not care what put the account there: a
trial that ended, a subscription that ended, a downgrade, or limits that were
lowered. Nothing is deleted. It only applies while `BILLING_ENFORCE_QUOTAS` is
on.

**The rule.** `over_plan.reasons` (`src/billing/over_plan.py`) lists, in this
order, the limits of the plan in force that the trip owner is over:

- `projects`: owns more trips than the plan allows;
- `storage`: stores more bytes than the plan allows;
- `trip_days`: the trip being added to (or, with no trip given, any trip the
  owner holds) is longer than the plan allows.

A value exactly on a limit is inside the plan. `ensure_can_add` raises the 402
`quota_exceeded` for the first reason, with `needed = used`, so the upgrade
sheet recommends the plan that covers what the account already holds. Each
reason has its own wording (trips, photo storage, the length of this trip), and
none tells the user to remove trips when trips are not the reason. `/me`
(`over_plan_reasons`) and the "ended" e-mail share one rule,
`over_plan.reasons`, and differ in two ways: the routes pause only the
too-long trip for `trip_days` (the e-mail then says so, in a trip-scoped
sentence), and creating a trip goes through the trip-count, trip-length and
incoming-bytes checks rather than this rule (see below). Without a trip, only the account-level reasons apply: a
person is not refused because some other trip is long.

**Routes it covers** (the ones that create trip or account data, checked
before anything is written or any background task is queued; the owner is the
trip's owner, so a companion adding to an over-plan owner's trip is refused):

- memories: create, and the photo upload, from-URL and resync routes;
- journal: create, and the photo upload and from-URL routes;
- activities: create, GPX import, GPX tracks import, and the Strava sync;
- transport segments: create;
- people: create and avatar upload (account level);
- encounters: create;

**Creating a trip is not on that list.** A new trip (`POST /api/projects/`, a
trip-file import, a ZIP import as a new trip) is governed by the trip-count
check (`ensure_project_quota`), by the trip-length check on the incoming trip
(`_trip_days_check`) and, for a ZIP, by the storage check on the incoming
bytes. `ensure_can_add` is not asked. So an account over on storage only can
still create an empty trip, or import a photo-less trip file as a new trip;
adding into that trip is then refused, because storage pauses every add.

**How far a reason reaches.** `projects` and `storage` pause every add on the
account. `trip_days` pauses adding to the too-long trip only: the account's
other trips still accept data.

**What stays allowed.** Reading; every edit and delete (deleting is how an
account gets back inside its plan); sharing, invites, comments, likes, groups,
activity splits, photo replacement, the Immich upgrade job, exports, posters
and videos (videos have their own monthly limit). Restoring is not adding: an
import in replace mode onto an existing trip is exempt from this check, so an
account over its plan can still restore a trip from its own backup. It stays
under the checks that were already there (storage for the incoming bytes, and
the trip-length check that stops a replacement from making the trip longer).
This is an honour rule: a replace is not checked for adding nothing, only for
not making the trip longer and for the incoming bytes.

Deleting down to the plan's limits, or buying a plan that covers what the
account holds, lifts the refusal at once: nothing is flagged or stored.

### What the user sees at a refusal

#716. Every refusal above reaches the user as the upgrade sheet or, when the
limit is not theirs, as an explanation. Nothing is shown as raw exception text.

**Whose limit it is.** The 402 body carries `account_id`, the account the
check measured: the trip owner's for trip data, the caller's for a new trip and
for videos. The client compares it with the signed-in account.

- The caller's own account (or no `account_id`, as from an older server): the
  upgrade sheet, with the plan recommended from `needed`.
- Another account, typically a companion adding to the owner's trip: the
  **owner dialog**, with no plan picker, since a purchase by the companion
  cannot lift the owner's limit. It says the trip's owner has reached a limit
  of their plan and that only they can change it, then one line composed by the
  client from `resource`, `limit` and `used` ("Their plan covers 3 trips; the
  account has 5."). The server's `detail` is written to the payer, so it is
  never shown to anyone else.

**Where it opens.** Creating or changing a memory, a journal entry, a transport
segment, a person or an encounter, importing a GPX file, and editing the
trip's dates all open the sheet or the owner dialog once. The dialog stays open
with its input and shows no error banner. A refused date edit is rolled back to
the dates the server holds.

**Video limits.** The catalogue's `limits` carry `max_videos_per_month` and
`max_video_height` beside the three older ones, and the `video_height` refusal
carries `subscribed`. The client can therefore recommend the cheapest plan that
covers a refused video; a refused 1080p render on Free recommends Tier 1.

#### Photos fetched from a URL

`POST /api/memories/{id}/photos/from-url` answers 202 and downloads later, so
the response cannot say what became of the photo. The `photo_fetch` table
(`models/project_db.py`, `src/utils/photo_fetches.py`) keeps one row per
memory and URL, and a row exists only while the fetch is running or a plan
left the photo out. The key is the URL exactly as posted, hashed with SHA-256
(`url_hash`); two URLs that differ only in their query string are two rows.

| Status | Meaning | Counts as | Ends |
|---|---|---|---|
| `queued` | a first fetch is running | pending for one hour | row deleted when it ends, however it ends (stored, duplicate, failed), or `left_out` when storage refuses the photo; swept after one day |
| `left_out` | a plan kept the photo out | left out for thirty days | deleted when a later post stores the photo; swept after thirty days |
| `retrying` | a left-out URL was posted again and is running | pending while fresh (one hour), left out after | deleted when the photo is stored; `left_out` again if the retry is refused or fails, or if it goes stale |

- **Refused in the background.** When the download finds storage full, the row
  becomes `left_out` and keeps the size of the photo that did not fit
  (`bytes`, from the refusal's `needed - used`).
- **Refused by the route.** A from-url post that the route itself refuses with
  a plan refusal (the account or the trip is over its plan) is recorded as
  `left_out` before the 402 goes out, in a transaction of its own so that the
  refusal does not undo it. The refusal brings no size of its own: the record
  keeps the size of the `left_out` or `retrying` row it replaces, and has none
  when there was no such row or it had no size. The route writes this
  record, and the `queued` one, on the request path — in the thread pool,
  not on the event loop: a write that waits for SQLite's lock delays that
  post only.
- **Posting again.** A post replaces that URL's row by a delete and an insert,
  so a re-sync never counts a photo twice. A row's id is never reused
  (`sqlite_autoincrement`), so a task that finishes after its row was replaced
  finds its id gone and records nothing. A `queued` post over a `left_out` or
  `retrying` row becomes `retrying` and keeps its size; a failed retry
  therefore never makes a missing photo look fetched.
- **Cleanup.** Deleting a memory, a trip or an account deletes its rows. A
  daily sweep (03:45 UTC, `photo_fetch_sweep`) deletes `queued` rows older than
  a day and `left_out` or `retrying` rows older than thirty days; readers
  ignore them before that.

`GET /api/projects/{trip_id}/photo-fetches` (any member of the trip, never
cached) reports it:

```json
{"pending": 0, "left_out": 4,
 "memories": {"123": {"pending": 0, "left_out": 4}},
 "quota": {"detail": "…", "code": "quota_exceeded", "resource": "storage",
           "plan": "free", "limit": 500, "used": 500, "needed": 504,
           "account_id": 7}}
```

`memories` lists only memories with a non-zero count. `quota` is present when
`left_out` is above zero: it has the fields of a 402 body, built by the same
code (`quota_body`) for the first refusal of the over-plan check on the trip,
then of the storage check for the largest size recorded on the left-out rows
(one byte when none has a size). It is absent when both pass, which means the
account now has room for what was left out. `pending` is how the app knows the
background fetches have finished.

#### Importing from Polarsteps

- **It stops at an account-level refusal.** A `quota_exceeded` with any
  `resource` but `trip_days`, on a memory or on a photo, ends the run: nothing
  further is started and what is in flight finishes. Steps never started stay
  selected.
- **It continues past `trip_days`.** Each step is judged on its own date, so
  later steps inside the covered span still fit. Refused steps are grouped
  under one line, "outside the days your plan covers".
- **Unless the trip is already longer than the plan covers.** Every addition
  to such a trip is refused, whatever its date; the refusal then reports the
  trip's length as `used`, above `limit`. That ends the run like an
  account-level refusal, with "This trip is longer than your plan covers."
  The pending-sync dialog follows the same rule.
- **It waits for the photos.** The import screen stays open while the summary
  reports `pending`, polling every three seconds for up to five minutes. It
  then says what happened: memories added, steps not imported with the reason,
  photos left out, and "Some photos are still being fetched" if the five
  minutes ran out. "Close" leaves the fetches running. Then it opens the sheet
  or the owner dialog. An older server answers 404 on the summary: the screen
  does not wait and reports what the run itself saw.
- **"Complete the import"** is offered after a run that left something out,
  and on a later visit once the Polarsteps trip is chosen again while the
  summary reports `left_out` above zero. It reloads the steps listing (which is
  what ties a step to the memory it became), keeping the user's selection,
  re-syncs in merge mode every step whose memory has photos left out. After an
  import on the same screen, it then imports the selected steps not yet
  imported: those the run failed or never started. On a later visit, where no
  import has run on the screen, the selection is only the pre-selection of
  every new step, so it imports no step and creates no memory; those steps stay
  selected for the Import button. Both are idempotent (step id for memories,
  content hash for photos), so completing never duplicates. It
  is never started automatically; if the reload fails nothing starts and the
  action stays.
- **The trip screen** reads the summary when a trip loads and when its photo
  polling ends; the polling also stops once `pending` reaches 0. When
  `left_out` is above zero, a banner says how many photos were left out and why,
  with "Complete the import" and, for the payer, "See plans". It is shown only
  to those who may edit the trip, and goes away when the rows do.
- The pending-sync dialog follows the same stop rule and checks the status of
  its photo uploads.

Every trip member can read the summary and so learns that the owner's storage
is full; a 402 on that trip already tells them.

**Rolling back.** The previous server ignores the table, and the migration's
downgrade drops it. The counts are lost; accepted. A new client against an
older server gets 404 from the summary and behaves as before: three-minute
polling, no banner, no `account_id` (read as its own limit) and no video
limits.

#### Known limits

Out of scope of #716, to be tracked as issues:

- the album-upgrade banner keeps its own "Upgrade your plan" route;
- the pending-sync dialog uploads each step's photos from the device, not
  through the from-url route: a photo it could not store is not recorded as
  left out, so the banner and "Complete the import" do not know about it.
  Its memories carry their Polarsteps step id (#728), so "Re-sync photos" on
  the import screen reaches them.

Also known:

- The from-url route writes its record on the request path, not in the
  background, so a slow or failing write slows or fails the post itself — not
  other requests. (When the write of a `left_out` record fails, it is logged
  and the 402 still goes out.)
- The two photo upload routes (memories and journal) still read the database
  on the event loop before they hand the file to the thread pool.

## Stripe setup

1. **Products and prices** — run the provisioner against the account:

   ```bash
   export STRIPE_SECRET_KEY=sk_test_...
   python scripts/stripe_catalog.py            # show what it would do
   python scripts/stripe_catalog.py --apply    # create or update
   ```

   It is idempotent (re-running an unchanged catalogue reports `ok` and touches
   nothing) and refuses an `sk_live_` key unless you also pass `--live`. Product
   names and descriptions come from `src/billing/plans.py`, so a Stripe product
   cannot advertise limits the server will not grant.

   **You do not need to copy any `price_...` id anywhere.** Each price is
   stamped with a lookup key (`traxjourney_tier_2_monthly_eur`) and the server
   resolves by that at runtime, caching for ten minutes. Lookup keys are ours and
   identical in every account, so one configuration is correct in a sandbox, in
   test mode and in live — while a price id belongs to exactly one account.
   Setting `STRIPE_PRICE_TIER_N` still works and wins, as a pin or an escape
   hatch.

   Note that **sandboxes are separate accounts**, not the same thing as test
   mode: products, prices, webhook endpoints and portal configuration all have to
   be provisioned in each one.

   A price the server cannot map to a tier grants **Tier 1** and logs a warning.
   Free would be wrong — the customer is paying for something — and granting the
   top tier would turn a config typo into an invisible revenue leak. Re-run the
   provisioner, or lift the account with the admin plan override.
2. **Webhook endpoint** — point it at `https://<host>/api/billing/webhook` and
   subscribe to:
   - `checkout.session.completed`
   - `customer.subscription.created`
   - `customer.subscription.updated`
   - `customer.subscription.deleted`
   - `invoice.payment_failed`
   - `subscription_schedule.created`
   - `subscription_schedule.updated`
   - `subscription_schedule.released`
   - `subscription_schedule.canceled`
   - `subscription_schedule.completed`
   - `refund.failed`
   - `refund.updated`
   - `charge.refund.updated`

   The three `refund` events report a withdrawal refund that failed *after*
   Stripe accepted it (a closed card, say). The installed SDK (stripe 16.0.0,
   API 2026-09-30.endive) knows all three; `refund.failed` is the dedicated
   one, and the other two carry the refund with its new status. Without them,
   such a refund stays recorded as done
   (see [Owed refunds](#owed-refunds)).

   The `subscription_schedule.*` family is what a downgrade looks like before it
   happens (see [Changing tier](#changing-tier)). Without them the app cannot
   tell anyone that the change they just asked for is coming.

   Copy the signing secret (`whsec_...`) into `STRIPE_WEBHOOK_SECRET`.
3. **Customer portal** — provisioned by the same script as the catalogue, in the
   same run. It is not optional and not a dashboard task: in-app tier switching
   opens a portal flow, and Stripe refuses the flow unless the configuration
   lists the price being switched to. `scripts/stripe_catalog.py --apply`
   creates or updates a configuration marked
   `metadata.managed_by=scripts/stripe_catalog.py`; a configuration it did not
   create is left alone.
4. **Secret key** → `STRIPE_SECRET_KEY`.
5. **Terms of service URL** — Dashboard → Settings → Public details →
   *Terms of service*: `https://<host>/terms`. **Checkout fails without it**:
   every session requires the buyer to tick the terms box
   (`consent_collection.terms_of_service=required`, see
   [Refunds and withdrawal](#refunds-and-withdrawal)), and Stripe refuses that
   unless the account has this URL. Set it in each sandbox and in live, before
   deploying #441.

   The server cannot check this ahead of time: Stripe's account API does not
   expose the setting (`Account.business_profile` has no terms URL; checked
   against stripe 16.0.0). A missing URL shows up on the first checkout. That
   request fails with 502, and the log gets an ERROR naming this setting,
   recognised by Stripe blaming `consent_collection` or mentioning "terms of
   service". After deploying, open one checkout in each account to confirm.
   There is no switch to turn consent off.

All of these are **runtime** environment variables. Never pass them to
`docker build` — the published image is public.

### Local testing

```bash
export BILLING_ENABLED=1 BILLING_ENFORCE_QUOTAS=1
export STRIPE_SECRET_KEY=sk_test_...
python scripts/stripe_catalog.py --apply     # once per account; no ids to copy
stripe listen --forward-to localhost:8000/api/billing/webhook
# copy the whsec_... it prints into STRIPE_WEBHOOK_SECRET, then restart the server
```

Check out with card `4242 4242 4242 4242`, then confirm `GET /api/billing/me`
reports the tier you bought.

## Endpoints

| Route | Auth | Purpose |
|---|---|---|
| `GET /api/billing/plans` | none | Plan catalogue for the pricing UI. `purchasable` is true only for a paid plan on a deployment with billing on; the landing page quotes its hosted price from the cheapest purchasable plan and shows none otherwise. `store_products` names each paid plan's App Store and Play product ids. Each plan's `limits` include `max_videos_per_month` and `max_video_height` |
| `GET /api/projects/{trip_id}/photo-fetches` | trip member | Background photo fetches still running and left out, with the refusal that applies ([Photos fetched from a URL](#photos-fetched-from-a-url)) |
| `GET /api/billing/me` | user | Plan, limits, usage, and the account's subscriptions in every store ([What `/me` adds](#what-me-and-plans-add)) |
| `POST /api/billing/checkout` | user | → Stripe Checkout URL; body carries the `plan` to buy. 409 `subscribed_elsewhere` while a subscription of another store is live |
| `POST /api/billing/change-plan` | user | → Stripe URL that *moves* a live subscription to another `plan`. 409 `managed_in_store` when the governing subscription is not Stripe's |
| `POST /api/billing/portal` | user | → Stripe Customer Portal URL |
| `GET /api/billing/withdraw` | user | What withdrawing now would refund (estimate, from Stripe) |
| `POST /api/billing/withdraw` | user | Withdraw: cancel now, refund the unused period (inside 14 days) |
| `POST /api/billing/webhook` | signature | Stripe callbacks. The body is read up to 256 KiB, 413 beyond it, before the signature is checked |
| `POST /api/billing/app-store/transactions` | user | A StoreKit 2 transaction (`{signed_transaction}`): verified, bound to the caller, its status read from the App Store Server API, stored. Answers `/me`. 404 unless the App Store is configured |
| `POST /api/billing/app-store/notifications` | signed payload | App Store Server Notifications v2. A signal: the subscription's status is read again from the App Store Server API. 404 unless the App Store is configured |
| `POST /api/billing/play/purchases` | user | A Play purchase (`{product_id, purchase_token}`): read from Google, bound to the caller, stored, acknowledged. Answers `/me`. 404 unless Play is configured |
| `POST /api/billing/play/notifications` | Pub/Sub OIDC token | Play Real-time Developer Notifications (Pub/Sub push). The named purchase is read again from Google; a bound, unacknowledged one is acknowledged. The body is read up to 64 KiB, 413 beyond it. 404 unless Play is configured |
| `PUT /api/admin/users/{id}/plan` | admin | Comp an account, or clear a comp |
| `GET /api/admin/billing/owed-refunds` | admin | Refunds owed that Stripe would not make ([Owed refunds](#owed-refunds)) |
| `POST /api/admin/billing/owed-refunds/{subscription_id}/settle` | admin | Mark one settled (a tombstone; deleted if the account is gone) |

A refused action returns **402** with the numbers the client needs:

```json
{"detail": "…", "code": "quota_exceeded", "resource": "trip_days",
 "plan": "free", "limit": 10, "used": 10, "needed": 30,
 "subscribed": false, "account_id": 7}
```

`subscribed` and `account_id` are present when the check knows them.
`account_id` is the account whose limit was measured, so the client can tell
its own limit from the trip owner's ([What the user sees at a
refusal](#what-the-user-sees-at-a-refusal)). `resource` is `projects`, `storage`, `trip_days`, `videos` or `video_height`.
`needed` is what the refused action would have required — the client uses it to recommend the *cheapest* tier
that would have allowed it, rather than always pushing the most expensive.

## How it holds together

- Every request body, of any content type, is capped before a route runs (larger
  caps for the upload routes); the store notification routes and the Stripe
  webhook have their own, tighter caps.
- `src/billing/plans.py` — the catalogue, the limits, `cheapest_plan_with`, and
  the price lookup keys both the provisioner and the server derive from. Pure.
- `src/billing/trip_days.py` — trip length. The arithmetic is pure; one function
  reads the database and does nothing else.
- `src/billing/entitlements.py` — which plan is in force, and the quota checks.
  The plan comes from the account's `store_subscription` rows
  ([Which row governs](#which-row-governs)). `plan_from_subscription` is pure; the `ensure_*` helpers raise `QuotaExceeded`,
  which `api/router.py` maps to 402.
- `src/billing/webhook_events.py` — provider event → state. Pure, so every rule
  is tested against recorded payloads with no network. Which tier a subscription
  grants is read off the payload's price (`lookup_key`, then `metadata.plan`)
  rather than compared against configured ids, so it resolves correctly even for
  an account whose price ids were never configured here.
- `src/billing/subscriptions.py` — applies those updates idempotently, to the
  row of the subscription they name. Stripe delivers at least once and out of
  order; a repeated event id is dropped, and an event older than the last
  applied one *of that row* cannot move state backwards. The stores' states
  are applied by the same code (`apply_store_state`).
  Schedule events are only a signal: the webhook re-reads the subscription's
  current schedule from Stripe (`gateway.pending_change`) outside the account
  lock, noting when the read started, and `apply_pending_change` keeps the
  read that started later — an earlier read landing late changes nothing.
  That read is the only writer of the pending change: a plan move leaves it
  alone, and `entitlements.pending_to_show` hides it when it is reported once
  its date has passed or the plan already matches. Neither shares the
  subscription events' ordering guards.
- `src/billing/app_store.py`, `app_store_events.py` — the App Store: Apple's
  `app-store-server-library` checks a signed payload up to Apple's root
  (vendored in `src/billing/certs/`) and calls the App Store Server API;
  `app_store_events.py` translates a status into a row's state. Pure apart from
  the first.
- `src/billing/play_store.py`, `play_events.py` — Google Play: the Android
  Publisher calls (read, acknowledge, cancel), the Pub/Sub push token check,
  and the pure translation of a purchase into a row's state.
- `src/billing/stripe_gateway.py` — the only module that imports the Stripe SDK,
  lazily, so a self-hosted instance never loads it. `resolve_price_id` turns a
  plan into a price id by lookup key, cached for ten minutes — long enough to
  keep it off the hot path, short enough that a reprice (which moves the lookup
  key to a new price) is picked up without a deploy. Resolution is lazy for the
  same reason the import is: billing disabled must mean no Stripe call at all.
- `src/billing/usage.py` — the storage counter. Every photo write adds its bytes
  and every delete subtracts them, because walking the filesystem (what the
  admin dashboard does) is far too slow to put on an upload path. A nightly job
  (03:30 UTC) re-walks each user's tree and corrects any drift.

### Changing tier

Issue #153. **Checkout cannot change a plan** — in subscription mode it always
*creates* a subscription, so sending a subscriber there bills them twice
(issue #163). `/api/billing/checkout` refuses a live subscriber for that reason;
`/api/billing/change-plan` is where they go instead.

It returns a Customer Portal session opened straight on the confirm-change
screen (`flow_data.type=subscription_update_confirm`). The change is Stripe's to
carry out, not ours: the prorated amount, tax, 3DS re-authentication on an
upgrade and the receipt all already work there, and reimplementing them is how
you end up charging the wrong number. Nothing is written when the session is
created — the result arrives as a `customer.subscription.updated` webhook like
every other state change.

| Direction | When it applies | What the customer pays |
|---|---|---|
| Up a tier | immediately | the difference, prorated, on the spot |
| Down a tier | at the end of the paid period | nothing now; the lower price from then on |
| To **Free** | at the end of the paid period | nothing; this is a cancellation |

"Down" waiting for the period to end is the same rule as a cancellation: they
paid for that time, so they keep it. It is expressed as
`schedule_at_period_end` on `decreasing_item_amount` in the portal
configuration, in `scripts/stripe_catalog.py` — in code, so it can be reviewed,
rather than in a dashboard toggle nobody can diff.

**A scheduled change is not the plan in force.** Stripe records it as a
subscription *schedule*, and the subscription keeps reporting the old tier until
the phase runs. The subscription's row (`store_subscription.pending_plan` /
`pending_plan_at`) mirrors that, stored beside `plan` rather than in it — writing it into `plan` would downgrade
the account the moment they asked, which is the opposite of what they were
promised. `/api/billing/me` reports both, and the app says "Switching to Tier 1
on 3 September" instead of looking untouched.

The promise is hidden once the plan matches it or its date has passed, and is
re-read from Stripe on the next schedule event — buying a different tier
outright releases the schedule, and that read then clears it.

### Grace and cancellation

`active`, `trialing` and `past_due` all keep the paid plan — a failed renewal
opens a retry window at Stripe, and cutting access off on day one of it loses
customers who only need to update a card. A cancelled subscription keeps the
plan until `current_period_end`: they paid for that time.

An admin comp (`admin_override_plan`, on the account's `subscription` row) is
stored *beside* provider state, not on top of it, so a webhook can never silently wipe it. It accepts any plan id, so
it doubles as the fix for a mis-mapped price.

### Deleting an account

Both deletion routes (`DELETE /api/auth/me` and the admin's
`DELETE /api/admin/users/{id}`) stop billing at Stripe and Google Play
**before** removing any row (issue #429, `cancel_live_subscription` and
`cancel_play_subscriptions` in `src/auth/account_deletion.py`; #581, D12):

- **Google Play is cancelled first**, then Stripe: Play's cancel only stops
  renewal, so a Stripe step refusing afterwards leaves less undone than the
  other way round. Every Play row that is not over (a cancelled one included,
  since the user may have restored it in the Play Store) is cancelled with
  `purchases.subscriptions.cancel`. A cancel Google refuses is checked by
  reading the purchase again: one that will not renew by now is success. A
  failure refuses the deletion with **502** `subscription_cancel_failed`, with
  **409** `billing_unavailable` when this server no longer has Play configured
  (see below). When a Stripe step then refuses after a Play cancel went
  through, the message says the Play subscription was cancelled. Google's
  cancel ends renewal, not the paid period: Play keeps the plan until it runs
  out, and the account is gone by then;
- **after the commit**, a background thread reads each cancelled Play
  purchase again (`recheck_play_cancellations`). One the user restored in the
  Play Store in the meantime is cancelled again, and logged at **WARNING**
  (`renews again after the deletion's cancel`). It never raises and does not
  delay the response: a failure is logged at ERROR with the order id, for the
  owner to cancel in the Play Console. A Play push for a purchase that matches
  no account and will renew is logged at WARNING too;
- **the App Store cannot be cancelled by the server.** The deletion goes
  ahead and the subscription keeps renewing until the user cancels it in the
  App Store. The delete dialog says so beforehand: on iOS with a **Manage
  subscription** button, as text elsewhere; on Android the dialog warns that
  the Play subscription is cancelled with the account and must not be
  restored. Later notifications for the subscription match no account and are
  logged at INFO;
- when the account has a Stripe customer, Stripe is asked rather than our
  cached row: the customer's open checkout sessions are expired, then every
  subscription that has not ended is cancelled **immediately**, not at period
  end. Every customer the account has counts: the account row's and that of
  each Stripe row. The customer itself is kept — its invoices are the
  accounting record;
- a row with no customer falls back to its stored subscription id;
- inside the current contract's [withdrawal window](#refunds-and-withdrawal),
  the deletion is a withdrawal: it is recorded on the refund ledger *before*
  anything is cancelled (`record_deletion_withdrawal`). Once the cancellation
  has landed, the contract's subscription gets its pending invoice items
  removed and its unused part refunded through the ledger (issue #441,
  `refund_inside_window`). Every *pending* refund of the customer is
  completed too, whichever contract it belongs to: it was asked for in time.
  Outside the window it only cancels;
- if the withdrawal cannot be recorded, the cancellation fails, or a refund
  fails transiently, the deletion is refused with **502**; with **409** `refund_in_progress` while a withdrawal
  is refunding the same subscription; and with **409** when a subscription may
  still bill but this deployment has no gateway configured (Stripe) or no Play
  configuration (a Play row). Nothing is deleted
  in any of these cases, and retrying is safe: the retry finds the ledger row
  and refunds once, also after the deadline — a withdrawal recorded before a
  failed cancellation included.
- if a refund is **owed** — Stripe refused it for good, there is nothing to
  refund against, or part was paid from the customer's balance — the deletion
  **goes ahead**. The owed refund is kept and outlives the account (see
  [Owed refunds](#owed-refunds)); it is not retried. Owner decision,
  2026-09-26: a refund Stripe will never make must not make an account
  undeletable.
- Stripe is called without holding any database lock. The deletion then takes
  the account's write lock and re-reads the billing row. It refuses with
  **409** `billing_changed` (rolling back; the retry cancels it) only when the
  change could leave something billing: a new customer (a first purchase
  completing), or a subscription row that appeared or whose new status can
  still bill. It compares the set of `(store, external_id, status)` rows and
  the customer ids; a Play subscription that will not renew is what the
  deletion's own cancel leaves there, so it is no reason to refuse. The
  `customer.subscription.deleted` its own cancellation triggers is not a
  reason to refuse. If a concurrent deletion of the same account got the lock
  first, the second one finds the account gone and reports success.
  Webhooks naming an account take the same lock before reading anything, so a
  start event arriving mid-deletion waits and then sees the account gone. That
  wait (and the Stripe call a webhook may make) runs in the threadpool, off the
  event loop.

A first purchase has no customer until it is paid, so a checkout page opened
before the deletion cannot be found then. If it is paid afterwards,
`checkout.session.completed` / `customer.subscription.created` arrive naming a
deleted account and a customer no account holds; the webhook cancels that
subscription on arrival and logs a warning.

Account ids are never reused (`userinfo` is `AUTOINCREMENT`, migration
`6abe17b5d61f`), so the `user_info_id` in Stripe metadata names its buyer or
nobody — with one exception. The migration can only start the sequence above
the *current* highest id: an account deleted before the migration with an id
above that is not remembered anywhere, and its id is handed out once more to
the next account registered. Late events for such an account, if any
subscription of it was left running, would name that newcomer.

#### When deletion is refused with 409 "billing is not configured here"

The account's cached subscription status says it may still bill, but this
deployment cannot ask the provider or cancel anything: it has no Stripe keys
(a Stripe row), or no Google Play configuration (a Play row, code
`billing_unavailable`). This happens when billing, or Play, was switched off
after the account subscribed.
There is deliberately no force-delete: the one safe way out is to confirm at
Stripe that nothing bills any more, then record that here. A user deleting
their own account is only told to contact the administrator; the admin panel's
refusal and a server-log warning point here.

1. Find the account and its billing row in the deployment's database (the
   file `DATABASE_URL` points at, `traxjourney.db` by default):

   ```sql
   SELECT id, email FROM userinfo WHERE email = 'user@example.com';
   SELECT provider_customer_id FROM subscription WHERE user_info_id = <id>;
   SELECT store, external_id, customer_id, status
     FROM store_subscription WHERE user_info_id = <id>;
   ```

2. In the Stripe dashboard of the account this deployment used, open each
   customer listed (`provider_customer_id`, and the `customer_id` of every
   `stripe` row), or search for each `external_id` of a `stripe` row, and
   make sure **every** subscription is canceled. Cancel any that is not,
   and expire any open checkout session.

3. Only then, record it (back up the database first):

   ```sql
   UPDATE store_subscription SET status = 'canceled'
    WHERE user_info_id = <id> AND store = 'stripe';
   ```

4. Delete the account again. With a customer on record and a status that
   has ended, deletion no longer needs the gateway.

**A live Play subscription.** If the refusal names a Play subscription (the
server log says `Play subscriptions … may still renew and Google Play billing
is not configured`), the server cannot cancel it. Either restore the Play
configuration for the deletion (set the four `GOOGLE_*` variables and
`BILLING_ENABLED`, restart, delete again: the server then cancels it itself),
or cancel it by hand and record that:

1. In the Play Console (Orders), find the subscription by the last 8
   characters of its purchase token, which the log line shows, and cancel it.
2. Record it as in step 3 above (back up the database first), with
   `store = 'play'` in place of `store = 'stripe'`.
3. Delete the account again.

An **App Store** row never blocks a deletion: the server cannot cancel it,
whatever its status. Ask the user to cancel it in the App Store.

## Refunds and withdrawal

Issue #441. The owner set this policy on 2026-09-23 and refined it on
2026-09-26. It is **not legal advice** and is due for legal review.
`legal/terms.html` (PR #427) states the same thing in the customer's words.

| When | What happens | Refund |
|---|---|---|
| Withdraw by the end of the 14th day after the subscription started | cancelled immediately | the unused part of the current period, pro rata |
| Cancel after that | stops renewal; the plan runs to the end of the paid period (the portal's `at_period_end`, unchanged) | none |
| Delete the account inside the window | cancelled immediately | the unused part, pro rata |
| Delete the account after it | cancelled immediately | none |

- **The deadline** is the end of the 14th calendar day after the day the
  subscription started, in UTC: 23:59:59.999 UTC on (start date + 14 days). The
  time of day of the purchase does not matter. `withdrawal_window_closes_at`
  returns the first instant after it, midnight UTC, which is what
  `/api/billing/me` sends as `withdrawal_closes_at`. The app names the day
  before it, in UTC.
- **Per contract.** The window belongs to a *contract*: a subscription that
  became paid while no other subscription of the customer was in force
  (`active`, `trialing`, `past_due`, `unpaid`, `paused`).
  `Subscription.contract_started_at` and `contract_subscription_id` record it.
  - It starts from a subscription event with status `active`, always at the
    subscription's own `start_date`, so the day never depends on which event
    arrives first. The checkout event starts nothing.
  - Whether another subscription is in force is asked of Stripe
    (`subscriptions_in_force`, before the account's lock). The one
    subscription our row tracks can be moved by the next event, so it cannot
    answer this; it is only the fallback when the gateway is not asked. If
    Stripe cannot be reached, the webhook answers 502 and Stripe redelivers
    it.
  - Renewals and plan changes keep the same subscription id, so they never
    move it. A new subscription after the previous one fully ended opens a
    new window.
  - Each subscription is judged **once**, on its first paid event
    (`contract_checked_subscription_id`). One bought while another was in
    force is never made the contract later, when the other has ended: a
    contract cannot start late.
  - It is recorded after the webhook ordering guards, so a stale event can
    never move it. The consent is recorded before them (the checkout event
    carrying it routinely arrives "late").
- **Existing subscribers.** Migration `3828d92db32c` gives every subscription
  still in force when this shipped (`active`, `trialing`, `past_due`, `unpaid`,
  `paused`) a contract started at `1.0`.
  - **Their window is closed**, and their renewals cannot open one.
  - Rows whose subscription had ended, or was never paid (`incomplete`,
    `incomplete_expired`), have no contract, so their next subscription opens
    a window.
  - A purchase date cannot be recovered offline. Anyone who bought in the 14
    days before this shipped and asks to withdraw is refunded by hand, in the
    Stripe dashboard.
- **Express consent.** Checkout requires the buyer to tick the terms box
  (`consent_collection.terms_of_service=required`). The `custom_text` beside
  it and by the pay button says the subscription starts immediately and states
  the withdrawal right. The wording is versioned by `WITHDRAWAL_TERMS_VERSION`
  in `src/billing/refunds.py`: bump it whenever the text in
  `stripe_gateway._consent_text` changes.
  - **Why at Stripe, not in the app.** The box is on the page that concludes
    the contract, so a purchase without consent cannot exist. Every client gets
    it at once, including mobile builds nobody has updated. An in-app checkbox
    would need a server-side check that breaks older clients, or be skippable
    by them.
  - **Proof.** Stripe keeps each session's `consent`. We also store the latest
    one on the `Subscription` row: `terms_accepted_at` (when the completed
    checkout arrived) and `terms_version` (read from the session's metadata).
- **The request is the withdrawal.** A withdrawal (or a deletion) is made in
  time when the user *asks* inside the window. The terms say so.
  - **Recorded before the cancellation** (`request_withdrawal`, review
    finding R5-1). The ledger row is created — or, on a retry, claimed — before
    Stripe is asked to cancel, with `requested_at` (when the request arrived)
    and the contract's invoice frozen. The invoice is read from Stripe then,
    before a renewal could make another one the latest. If Stripe cannot be
    read, the request answers 502 and nothing is cancelled.
  - Every request, and every retry, then **cancels again**. Cancelling is
    idempotent: an ended subscription counts as done. So a cancellation that
    failed, or whose answer was lost, near the deadline is completed by the
    retry — even days after the deadline — as the same withdrawal. The user
    is told so ("it still counts after the 14 days"), and the plan page keeps
    offering the withdrawal while the row is `pending`.
  - Each attempt stamps `cancel_attempted_at` just before the cancel call.
    The refund needs `requested_at` inside the window, and Stripe's `ended_at`
    no later than the latest `cancel_attempted_at` + 10 minutes
    (`CANCEL_BOUND_SECONDS`). A cancel is one SDK call (at most 45 s), so a
    request at 23:59:59.9 whose cancellation lands just after midnight is
    refunded, and so is a retry the next day.
  - **The app never refuses after it has cancelled.** A cancellation Stripe
    records more than the bound after the attempt means something went wrong:
    it is not refunded automatically but recorded as owed, for the owner to
    check. Stripe not yet showing the subscription ended is a failure to
    retry (502), not a refusal.
  - **A renewal is never refunded automatically** (review finding R5-1). If the cancellation kept failing and the subscription
    **renewed** — Stripe's `ended_at` is after the frozen invoice's period,
    or, when no invoice could be frozen, the latest invoice began after the
    request — nothing is sent to Stripe. The refund is recorded as **owed**:
    the unused part of the frozen invoice, measured at `requested_at`, and
    the reason says the renewal was charged after the withdrawal was asked
    for. The owner refunds both by hand. This is why the request can stay
    open after the deadline without opening a window on a renewal: only the
    contract's invoice, frozen with the request, is ever refunded
    automatically. (Round 2 refused such late completions outright — the
    user was left cancelled-or-renewing with nothing; R5-1 replaced that.)
  - No row is created for an account that no longer exists; this is checked
    under its lock. A withdrawal that lost a race with the deletion answers 404.
    The lease is timed from the claim itself.
- **The amount** is read from Stripe, never from our cached row. It is the
  unused fraction of the period on the contract's invoice, measured at the
  subscription's `ended_at` (at `requested_at` for a renewal, above) and
  rounded **down** to whole cents. It is taken
  of the invoice's **total** (after coupons, including tax), not only of what
  the card paid.
  - Of that amount, the card gets back at most what it paid; a share paid
    from the customer's balance is **owed** (see below).
  - It is frozen in the ledger at the first computation, with the invoice.
  - A free period refunds nothing, and Stripe is not asked to: a trial, a
    coupon, or a 100%-off promotion code.
- **The ledger** (`subscription_refund`, one row per subscription) makes every
  refund happen once:

  ```
  pending ──> done
     └────> owed ──(owner)──> settled
  ```

  1. **Claim** the row under the account's lock, with a lease and a fencing
     token (`claim_token`). A live lease refuses with 409 `refund_in_progress`.
     A `done`, `owed` or `settled` row is **final**: it is answered from the
     ledger and Stripe is not asked again.
  2. **Plan and freeze**, from Stripe (`refund_plan`, read-only): the amount,
     and how it splits — `to_refund` back to the card now, `owed` by hand.
     Refunds already made on the payment (by hand in the dashboard, say) count
     as paid back. The invoice can be credited at most its total less every
     non-void credit note.
  3. Remove the subscription's pending invoice items, and **issue** a credit
     note for exactly the frozen `to_refund` (`issue_refund`), outside the lock.
  4. **Record** `done`, or `owed` when anything is owed, under the lock. The
     write only happens while the request still holds the claim: a request
     whose lease ran out cannot overwrite what the next holder recorded.

  A failure between the steps leaves a `pending` row, and repeating the
  request finishes it. The withdrawal and the deletion both finish **every**
  pending row of the customer, whichever contract it belongs to.
- **Pending upgrade prorations are removed.** An upgrade does not invoice its
  prorated difference at once (`create_prorations`); it waits as a pending
  invoice item. Withdrawal and deletion delete the subscription's pending items
  (`InvoiceItem.list(customer, pending=True)`, filtered to that subscription),
  so nothing is charged on some later invoice.
- **Refunds are credit notes.** `CreditNote.create(invoice, amount,
  refund_amount, metadata)` refunds the invoice's payment. It is also what
  reverses the VAT in Stripe Tax's reports, and it gives the customer a
  document. The same path is used whether or not `STRIPE_AUTOMATIC_TAX` is on.
  - Verified against the installed SDK (stripe 16.0.0): `amount` is
    documented as the credit note's total and `refund_amount` as the amount
    refunded to the invoice's charge.
  - Not verified against a live account: how Stripe splits `amount` between
    the line and its tax on a tax-inclusive, `automatic_tax` invoice. Check
    one credit note in the sandbox once Stripe Tax is on.
- **Never twice.**
  - The ledger is the first line of defence.
  - The second: the refund key `traxjourney-unused-period-refund-<subscription
    id>` is stamped in the credit note's metadata. A (non-void) credit note of
    the invoice carrying it is the refund. The planner then reports it, and
    how much is still owed beside it, counting refunds made by hand.
- **Provider idempotency key:** `refund key:attempt`. The frozen `to_refund`
  is what is sent, so a replay under a key carries identical parameters.
  `attempt` goes up only when Stripe answers `IdempotencyError`; the credit
  note is then retried once, in the same request, under the next key. A
  second conflict is a transient failure, never an owed refund.
- **How a Stripe error is classified** (by exception class, stripe 16.0.0),
  the same way for every call a refund makes (the basis, the pending items,
  the plan, the credit note):
  - `InvalidRequestError` / `CardError` with a definite refusal code are
    **permanent**, and the refund is owed. The codes are `charge_disputed`,
    `charge_already_refunded`, `charge_not_refundable`,
    `charge_expired_for_capture`, `refund_disputed_payment`,
    `amount_too_large` and `amount_too_small`. These names come from Stripe's
    error-code reference and were not checked against a live account.
  - A **deleted customer** (`resource_missing` naming the customer): nothing
    can be refunded through it any more, so the refund is owed, with the
    reason. If the amount was not known yet, the reason says to read it off
    the subscription's last invoice. Its pending items count as none, the way
    `cancel_all_for_customer` treats a deleted customer.
  - Any other `resource_missing` means our ids name something Stripe does not
    know: most likely a key for another Stripe account. It is logged at
    **ERROR** as a probable misconfiguration and is transient.
  - `IdempotencyError`: retried under a new key, as above.
  - `AuthenticationError` / `PermissionError`: a misconfigured key, logged at
    ERROR and **transient**. Nothing is owed; fix the key.
  - Everything else is **transient**, answers 502, and is retried under the
    same key: `RateLimitError`, `APIConnectionError`, `APIError` and other
    5xx, and request errors without such a code.
  - A deletion refused because a refund failed transiently is logged at
    **ERROR**: if Stripe keeps refusing in a way the app does not recognise,
    the deletion stays blocked until someone looks. Search the log for
    `Deletion of account … refused`, fix the cause (usually the key), and ask
    the user to retry. Or refund by hand and settle the row, as below.
- **Timeouts and the lease.** The SDK is configured with a 15 s HTTP timeout
  and 2 network retries (`stripe_gateway.HTTP_TIMEOUT_SECONDS`,
  `MAX_NETWORK_RETRIES`), so one call lasts at most 3 × 15 = 45 s. A refund
  makes at most about 14 calls:
  - 2 for the basis;
  - up to 4 for the pending items;
  - 4 for the plan;
  - 2 to issue, plus 2 on an idempotency retry.

  That is 630 s. The lease is 15 minutes (`withdrawal.LEASE_SECONDS`), and a
  request that died holding a claim delays the retry by at most that. (The
  SDK's defaults, 80 s × 3, would allow 240 s per call.)
- **Locking.** Stripe is never called while the account's lock is held. The
  lock is taken to claim, to freeze, and to record. The withdrawal then records
  the ended subscription as `customer.subscription.deleted` will report it
  (status `canceled`, plan Free), so the reloaded plan page does not show the
  paid plan until the webhook lands.
- **Deletion with no contract start on record.** If the paid webhook has not
  arrived yet, deletion takes the start from Stripe: the customer's most
  recently started subscription that was paid for. It reads our row's columns
  fresh.


### Owed refunds

A refund is **owed** when part or all of it cannot go back to the card
automatically. It is recorded in `subscription_refund` with `state = 'owed'`
and the amount in `owed`, logged at **ERROR** (`OWED REFUND: …`), and returned
to the user as `owed_cents`. The cases are:

- Stripe refused for good (a disputed charge, say);
- the Stripe customer was deleted;
- the invoice was paid from the customer's credit balance, or marked paid by
  hand, so there is nothing to refund against;
- part of it was paid from the balance;
- the invoice was already credited another way;
- the cancellation landed more than 10 minutes after it was attempted;
- the subscription **renewed** while its cancellation kept failing (see
  [the request is the withdrawal](#refunds-and-withdrawal));
- the refund **failed after Stripe accepted it** — status `failed` or
  `canceled` — reported by `refund.failed` / `refund.updated` /
  `charge.refund.updated`.
  - The ledger stores the refund id the credit note made (`refund_id`), and
    the event is matched by it.
  - A `done` or `owed` row moves to `owed`, growing by the failed amount. A
    `settled` row becomes `owed` for **the failed amount only**: what was
    settled by hand stays settled, and the reason keeps how much that was.
  - The id then moves from `refund_id` to `failed_refund_id` (migration
    `26b1b2cd05bf`). Stripe reports one failure in several events; a
    redelivery, or another event for the same failure, matches
    `failed_refund_id`, changes nothing, and is logged at **INFO** as
    "already recorded". It is not a refund to make again: it is on the owed
    list already.
  - A failure that matches **neither** id is **never dropped silently**: it
    is logged at **ERROR** ("matches no refund of ours") with the refund id,
    its charge and payment intent, the amount and the event id. That is how
    the failed refund of a withdrawal whose account was then deleted (its
    `done` row went with the account) surfaces: refund it by hand in Stripe.
    A failure recorded before `26b1b2cd05bf` has lost its id, so a later
    event for it logs this ERROR too: check the owed list before acting on
    it.
  - Rows from before `ca17b22c22d5` have no refund id; a late failure of one
    is only seen in the log and the Stripe dashboard.

**Owed is final for the app.** Neither a withdrawal nor a deletion sends it to
Stripe again. The owner may already have paid it by hand, and a retry could
pay twice. Only the owner resolves it.

The row survives account deletion: it has no foreign key to `userinfo`, and
deletion removes only the account's `done` and `settled` rows. It holds:

- the Stripe customer, subscription, invoice, credit-note and refund ids;
- the amounts;
- the reason;
- timestamps.

**Stuck pending refunds.** A pending refund created longer ago than a lease
lasts, and not held by a request, is listed too. Before it is listed or
settled, **Stripe is asked** whether a credit note was made under its refund
key on its frozen invoice: an answer can be lost after Stripe made the note.

- If one was made, the row becomes `done`, or `owed` for any shortfall.
- If none was, it stays pending, and it is certain that nothing was refunded
  under it.
- If Stripe cannot be asked, the list says "not checked at Stripe", and
  settling it is refused.
- A pending row whose amount was never computed (its cancellation may never
  have landed) is listed with no owed figure and the reason "amount unknown
  — check Stripe".

The user's next withdrawal or deletion would also complete it.

To settle one:

1. `GET /api/admin/billing/owed-refunds` lists them (admin only), or:

   ```sql
   SELECT subscription_id, customer_id, state, owed, currency, reason,
          invoice_id, credit_note_id
     FROM subscription_refund WHERE state IN ('owed', 'pending');
   ```

2. **In the Stripe dashboard, open invoice `invoice_id` and look through its
   credit notes for one whose metadata has
   `refund_key = traxjourney-unused-period-refund-<subscription id>`.** If
   there is one, that refund was made: do not refund by hand. (The admin API
   does this lookup itself; do it when working from SQL.)
3. Otherwise refund what is owed in the dashboard (customer `customer_id`,
   invoice `invoice_id`).
4. Mark it settled with `POST /api/admin/billing/owed-refunds/<subscription
   id>/settle`. This is refused while a request holds the refund, when a
   pending one turns out to have been refunded after all, and when Stripe
   cannot be checked.
   - The write is fenced: it happens only if nothing touched the row since it
     was read (a conditional update on the state, the lease, the claim token
     and the row's `version`, which every ledger write bumps — the token alone
     is "" both before and after a claim — under the account's lock).
     Otherwise it answers 409; look again.
   - **While the account exists**, the row becomes a `settled` tombstone.
     Amounts, reason and `settled_at` stay, so neither a withdrawal nor a
     deletion ever refunds that subscription again. It goes when the account
     is deleted.
   - **Once the account is gone**, the record is deleted outright. No account
     is left for a tombstone to protect, and the privacy policy promises the
     record goes once settled.

   By hand, after step 2:

   ```sql
   -- account still there (a subscription row names the customer):
   UPDATE subscription_refund SET state = 'settled', settled_at = <unix now>,
          version = version + 1
    WHERE subscription_id = '<id>' AND state IN ('owed', 'pending')
      AND lease_until <= <unix now>;
   -- account gone:
   DELETE FROM subscription_refund
    WHERE subscription_id = '<id>' AND state IN ('owed', 'pending')
      AND lease_until <= <unix now>;
   ```

**Downgrading past `ed0f801e164c`** turns `owed` rows back into
`failed_permanent`, which the older code retries, and `settled` rows into
`done`, which it never sends to Stripe again. A settled refund can therefore
never be paid twice by rolling back.

In the app, the plan page shows **Withdraw and get a refund** while
`/api/billing/me` reports `withdrawal_open`. That is true while the contract's
window is open, or after it while the contract's ledger row is `pending` (a
withdrawal asked for in time, to complete). It is never true once the row is `done`, `owed` or
`settled`, whoever made it. So a deletion refused with `billing_changed` after
refunding leaves no stale action behind.

The confirmation dialog shows the estimate from `GET /api/billing/withdraw`,
computed the way the refund is: on the invoice total, split into what goes
back to the card (`amount_cents`) and what would be owed (`owed_cents`). The
dialog says both. For a withdrawal already asked for (a `pending` row), the
estimate uses the invoice frozen with the request; if the subscription
renewed since, it is quoted as owed, measured at the request, as it will be
recorded. That estimate is not part of `/me`, because `/me` runs on
every settings visit and must not wait on Stripe. The delete-account dialog
says the unused part will be refunded while the window is open.

A pending refund of an *earlier* contract has no button of its own: the
current contract decides what the plan page offers. It is completed by the
user's next withdrawal or deletion, and it appears in the admin list once its
lease has run out.

### VAT

`STRIPE_AUTOMATIC_TAX=1` turns on Stripe Tax at checkout. It is off by default
and is a runtime variable. When on, checkout:

- sets `automatic_tax.enabled`;
- requires the billing address (`billing_address_collection=required`), since
  the VAT rate depends on where the buyer lives;
- saves the address and name on a returning customer
  (`customer_update: {address, name: auto}`).

Prices are **tax-inclusive** (`tax_behavior=inclusive`, set by
`scripts/stripe_catalog.py`), because EU consumer prices must be shown with
VAT. €3.99 is what the customer pays, and the VAT is part of it.

### Owner steps

1. Register for VAT under the EU **OSS** scheme.
2. Enable Stripe Tax in the dashboard (origin address, registrations, default
   tax code for the products), in the sandbox and in live.
3. Set the **terms-of-service URL** (Stripe setup, step 5). Deploy PR #427
   (`/terms`) first, so the link resolves. Do this before deploying this
   change, or checkout fails.
   - Add `refund.failed`, `refund.updated` and `charge.refund.updated` to the
     webhook endpoint's events (Stripe setup, step 2), in the sandbox and in
     live. Without them, a refund that fails after Stripe accepted it stays
     recorded as done.
4. Make the prices tax-inclusive by running the provisioner. Run the dry run
   first and read it: an existing price is reported as `SET tax_behavior
   unspecified → inclusive on price_… (in place; subscribers keep it)`. Stripe allows that one change on an
   existing price, so current subscribers are covered too. A replacement would
   leave them on an untagged price that Stripe Tax taxes by the account
   default. An `exclusive` price, or an amount change, goes through the
   replace path instead:

   ```bash
   STRIPE_SECRET_KEY=sk_test_... python scripts/stripe_catalog.py          # sandbox, dry run
   STRIPE_SECRET_KEY=sk_test_... python scripts/stripe_catalog.py --apply
   STRIPE_SECRET_KEY=sk_live_... python scripts/stripe_catalog.py --live   # live, dry run
   STRIPE_SECRET_KEY=sk_live_... python scripts/stripe_catalog.py --apply --live
   ```

5. Only then set `STRIPE_AUTOMATIC_TAX=1` and recreate the container.

## Where the plan UI lives

`/settings` shows a summary card — plan, anything worth flagging, and how full
the account is — and opens **`/settings/plan`**, which is the whole picture:
usage against the limits, every tier, change or cancel, and a link into the
provider's portal for invoices and the card.

`/settings/plan` is a real route rather than a pushed page because the payment
provider redirects the *browser* back to it by URL, with
`?checkout=success|cancelled`. Two consequences that have already caused bugs:

- The plan is granted by a webhook that can land after the redirect, so a single
  read on arrival shows the old plan and reads as "the payment did nothing".
  Both the page and the Settings card re-read a few times before believing it
  (issue #192).
- That redirect is a *fresh* navigation with nothing on the router stack, so an
  unconditional `context.pop()` on the back arrow is a silent no-op. Both
  screens fall back to `context.go('/')`.

## In-app purchase

Issues #581 and #482. The mobile apps sell the same three plans through the
App Store and Google Play, with the server verifying every purchase itself (no
RevenueCat). Stripe stays the web's seller. The model is the same in all three
stores: **one row per subscription, and the plan in force comes from the rows.**

A store whose configuration is missing is not offered: its endpoints answer 404
and `/me` leaves it out of `purchase_channels`. With all three unset nothing
changes for a self-hoster.

### One row per subscription

`store_subscription` holds one row per (store, subscription), unique on
`(store, external_id)`:

| Column | Meaning |
|---|---|
| `store` | `stripe`, `app_store` or `play` |
| `external_id` | Stripe subscription id; Apple `originalTransactionId`; Play purchase token |
| `customer_id` | Stripe customer id; "" for the app stores |
| `product_id` | Stripe price lookup key, or the store product id |
| `plan`, `status`, `current_period_end`, `cancel_at_period_end` | what that store last reported, in Stripe's status vocabulary |
| `pending_plan`, `pending_plan_at` | a change agreed now and applied later |
| `last_event_id`, `last_event_at` | the ordering guard, **per row** |
| `environment` | `production` or `sandbox` for the app stores, "" for Stripe |

`subscription` keeps what belongs to the account: the Stripe customer
(`provider_customer_id`), `admin_override_plan`, the contract and consent
fields, and `store_account_token`. It no longer holds a plan or a status.

Ordering is per row, so an event is compared only with the row of its own
subscription; a live event never takes over another subscription's row and an
ending one never touches another row. This is what fixed #482, where a second
Stripe subscription took over the one tracked row and the first one's state was
lost. The ordering time is Stripe's event `created`; the App Store's
`signedDate`; and, for Play, the time taken just before the read of the purchase
whose answer is applied. An event is applied when its time is at least the row's.

### Which row governs

`entitlements.governing_row` picks one, purely:

1. among the rows whose plan is not Free, the highest tier, then the latest
   `current_period_end`, then the latest `updated_at`;
2. if none grants a plan, the most recently updated row, so `/me` can still say
   "canceled";
3. no rows: none.

The plan in force is `admin_override_plan` if set, else the governing row's plan,
else Free. Two rows granting at once is not an error: the user gets the better
plan, and the app says so ([Two subscriptions](#two-subscriptions)).

### Status mapping

Store states are mapped onto Stripe's statuses on the way in, so the grace,
cancellation and deletion rules above work on every row. A state not in the table
is logged at WARNING and not applied.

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

### Product ids

Ours, fixed, and the same in every environment, like the Stripe lookup keys, so
no id is copied into configuration (`store_product_id` and
`plan_for_store_product` in `src/billing/plans.py`):

| Plan | App Store | Google Play |
|---|---|---|
| Tier 1 | `traxjourney.tier_1.monthly` | subscription `traxjourney.tier_1`, base plan `monthly` |
| Tier 2 | `traxjourney.tier_2.monthly` | subscription `traxjourney.tier_2`, base plan `monthly` |
| Tier 3 | `traxjourney.tier_3.monthly` | subscription `traxjourney.tier_3`, base plan `monthly` |

All three App Store products sit in one subscription group, tier 3 ranked highest,
so Apple applies an upgrade at once and a downgrade at renewal itself. On Play, a
tier change uses `CHARGE_PRORATED_PRICE` up and `DEFERRED` down. An unknown
product grants Tier 1 and logs a WARNING, as an unknown Stripe price does.
`GET /api/billing/plans` reports them as `store_products`.

### The App Store

`POST /api/billing/app-store/transactions` takes the StoreKit 2 transaction as
the JWS the device received. Apple's `app-store-server-library` verifies its
certificate chain against Apple's root certificates (vendored in
`src/billing/certs/`) and the signature. The server then asks the App Store
Server API for the subscription's status and stores **that**, never the payload
as sent.

- Sandbox and production are both accepted (Apple's reviewers and TestFlight buy
  in the sandbox, against the production server); a payload is checked as
  production first, then as sandbox, and the row records which.
- `POST /api/billing/app-store/notifications` (Server Notifications v2) is a
  **signal**: the notification names a transaction, which can be an earlier
  period of a tier the user has since left, so the subscription's status is read
  again from the Server API and that is stored.
- A payload that fails verification (forged, another bundle, malformed) answers
  **400**. A check that cannot be completed, because Apple is unreachable or the
  certificate revocation (OCSP) check went unanswered, answers **502**, which the
  app and Apple retry; it never verifies, and is not logged as a refusal.
- A notification that matches no account (bought before the app sent it here, or
  of an account since deleted) is logged at INFO and answered 200.

### Google Play

`POST /api/billing/play/purchases` reads the purchase from Google
(`purchases.subscriptionsv2.get`), binds it to the caller, stores it, and
acknowledges it. The Android Publisher calls are plain HTTPS with the service
account (`google-auth` and `requests`).

- `POST /api/billing/play/notifications` is Pub/Sub's push. The OIDC token is
  checked first (signature, audience, the service-account email, verified); a
  failure is **401**. The body is read up to 64 KiB, **413** beyond it, before
  anything is authenticated. The purchase the notification names is **read again
  from Google**, and that is stored.
- **Acknowledgement is done on both routes.** A purchase not acknowledged within
  three days is refunded by Google, so the server acknowledges a bound pending
  purchase on the push as well, in case the app was killed after paying. When
  Google refuses an acknowledgement (the other route got there first), the
  purchase is read again: already acknowledged is success; still pending answers
  **502** and is retried.
- A purchase that no longer exists at Google is logged and answered 200. One that
  matches no account and is still renewing is logged at **WARNING** (it may bill
  a deleted account; see [Deleting an account](#deleting-an-account)); otherwise
  at INFO.
- Errors on the client route: 400 for a purchase Google does not know, 502 when
  Google cannot be reached (the app keeps the purchase unfinished and retries).

### Account binding

Each account has `store_account_token`, a random UUID (with hyphens, which
StoreKit requires) that is not derived from the account id. `/me` reports it,
creating the account's `subscription` row first if there is none, so every
account has one before its first purchase. The app passes it as
`applicationUserName`, which becomes `appAccountToken` on iOS and
`obfuscatedAccountId` on Play. When a purchase is verified:

- token owned by **another existing account** → **409** `owned_by_other_account`,
  nothing written;
- token of no account (deleted), the caller's, or absent (a restore of an older
  purchase) → bound to the caller, unless a row for that `(store, external_id)`
  already belongs to another account, which is also 409;
- a row already bound to the caller is updated.

Notifications find their row by `(store, external_id)`, then by token.

### What `/me` and `/plans` add

All additive. `GET /api/billing/me` adds:

- `store`: the governing row's store, or "";
- `subscriptions`: every row that is live or still grants a plan, each with
  `store`, `plan`, `plan_name`, `status`, `current_period_end`,
  `cancel_at_period_end`, `pending_plan`, `pending_plan_at` and `product_id`;
- `duplicate`: [Two subscriptions](#two-subscriptions);
- `purchase_channels`: the stores this server can verify right now, a subset of
  `["stripe", "app_store", "play"]`;
- `store_account_token`: above, "" when billing is off;
- `portal_available`: true when the account has a Stripe customer **and** at least
  one Stripe row, live or ended. A customer alone is not enough: checkout creates
  it before the first session, so an abandoned checkout leaves one with nothing
  behind it. The web's **Manage billing** is keyed on this; iOS and Android never
  show it.

A pending tier change is shown only while its date is in the future and its tier
differs from the plan now in force (`pending_to_show`).

### Two subscriptions

A purchase a store has already charged is never refused for being a duplicate:
the money is taken, so the server records it, logs a WARNING, and `/me` reports
`duplicate: true` with every subscription. The plan page and the Settings card
show a banner (you are paying twice, here is where each is managed). `duplicate`
counts live rows that will renew (live and not `cancel_at_period_end`), so one the
user has already cancelled stops showing.

Prevention:

- `/checkout` answers 409 `subscribed_elsewhere` (with `store`) while a row of
  another store is live; a live Stripe row keeps its own 409.
- Every checkout has its Stripe customer before the first session. `/checkout`
  creates it at Stripe outside the lock when there is none (idempotency key
  `traxjourney-customer-<user_info_id>`, so two tabs get the same one) and stores
  it under the lock; every session is created with `customer=`.
- `/checkout` then expires that customer's open checkout sessions before opening
  a new one, so a second tab's page dies instead of becoming a second
  subscription (#482).
- The mobile plan page offers no purchase while `/me` reports a live subscription
  in any store.

### Who manages what

A subscription is managed in the store that sold it. Nothing links to another
store.

- `/change-plan` answers 409 `managed_in_store` (with `store`) when the governing
  live row is not Stripe's. `/portal` still opens for an account with a Stripe
  customer, so the invoices of an earlier Stripe subscription stay reachable.
- A plan sold by the store of the device the app runs on gets **Manage
  subscription**, which opens that store's own page
  (`https://apps.apple.com/account/subscriptions`, or
  `https://play.google.com/store/account/subscriptions?sku=<product>&package=<package>`).
- A plan sold by another store is described in text only ("Your plan is managed on
  the web. Sign in at traxjourney.com to change it.", "…in the App Store on your
  iPhone or iPad.", "…in Google Play on your Android device."). The web does the
  same for a store plan, with no Stripe change or cancel button.
- Every surface that starts a store purchase shows the disclosure App Review
  (3.1.2) and Play ask for: plan name, monthly length, the store's own price per
  period, that it renews until cancelled and how to cancel, and links to `/terms`
  and `/privacy`. Prices shown are the store's localized price, never
  `price_label`.

### The client's purchase flow

The Flutter `in_app_purchase` plugin, with StoreKit 2 on iOS so the transaction is
a JWS. The purchase stream is listened to from app start, so an unfinished
purchase is delivered again and re-sent; on Android the client also queries past
purchases at start and re-sends any not yet acknowledged. A purchase is completed
only after the server answered 200, or 409 `owned_by_other_account` (it will never
succeed, and an unfinished one comes back on every launch). **Restore purchases**
is on the plan page (Apple requires it). iOS 15 is the minimum, see
[IOS.md](IOS.md).

### Refunds and withdrawal for store purchases

Apple and Google are the seller of record for in-app purchases, and their refund
and withdrawal processes apply. The withdrawal button and the refund ledger above
stay Stripe-only, and a contract is still a Stripe contract, judged among the
customer's Stripe subscriptions. A store refund arrives as a revocation (status
mapping above) and ends the plan at that moment. `legal/terms.html` states this in
the customer's words (a draft, awaiting the owner's approval).

### Downgrading the migration

Migration `9be3e89ea3b6` creates `store_subscription` and moves the plan columns
into it. Its downgrade copies the Stripe rows back into `subscription` (the
governing one per account) and **loses the App Store and Play rows**: the older
schema has nowhere to keep them, so an account that only held a store
subscription falls back to Free. Take a backup before downgrading past it, and do
not do it after the apps have sold anything.

### Owner steps

Do these before the first store release. Set the environment variables on both
validation and production unless stated otherwise (all are runtime variables, in
`.env.example`).

**App Store Connect**

1. Create a subscription group and three auto-renewable subscriptions with the
   product ids above, ranked tier 3 highest. Set **Family Sharing off** on each.
   Prices: the same nominal price as Stripe, per currency.
2. Users and Access, Integrations, In-App Purchase: create a key. Note its key id
   and the issuer id; download the `.p8` (once only). Set `APPLE_IAP_KEY_ID`,
   `APPLE_IAP_ISSUER_ID` and `APPLE_IAP_PRIVATE_KEY` (the file on one line, each
   newline written `\n`). Set `APPLE_APP_APPLE_ID` to the app's Apple ID (App
   Information); the bundle id is `APPLE_BUNDLE_ID`, as for Sign in with Apple.
3. App Information, App Store Server Notifications: set the **production** URL and
   the **sandbox** URL, both version 2, to
   `https://<host>/api/billing/app-store/notifications`, with `<host>` the
   **production** server for both. App Review and TestFlight buy in the sandbox
   against the production server, so its sandbox notifications must reach it.
   Validation receives no App Store notifications and relies on the app's own
   `/api/billing/app-store/transactions` call, as it does for Play.
4. Join the App Store Small Business Program (the owner's decision, no code).

**Google Play Console**

1. Create three subscriptions `traxjourney.tier_1` to `tier_3`, each with one base
   plan `monthly`, auto-renewing. Set the prices (and the 15% fee tier, the
   owner's decision).
2. Create a Google Cloud service account. In the Google Cloud project that owns
   it, enable the **Google Play Android Developer API**. Then, in Play Console
   (Users and permissions), invite the service account's email and grant it the
   financial permissions: view financial data, and manage orders and
   subscriptions. Put its JSON key in `GOOGLE_PLAY_SERVICE_ACCOUNT_JSON` and
   the app's id in `GOOGLE_PLAY_PACKAGE_NAME`.
3. Monetization setup: create a Pub/Sub topic and give it to Play as the
   real-time developer notifications topic (Google's publisher account
   `google-play-developer-notifications@system.gserviceaccount.com` needs the
   Pub/Sub Publisher role on it). Then create a **push subscription** on the topic:
   - endpoint `https://traxjourney.com/api/billing/play/notifications`;
   - authentication on, with a service account of your choice: its email is
     `GOOGLE_PUBSUB_SERVICE_ACCOUNT`, and the audience you set on the
     subscription is `GOOGLE_PUBSUB_AUDIENCE` (use the endpoint URL);
   - **acknowledgement deadline 60 s**. The default is 10 s, shorter than a slow
     Google read, and Pub/Sub would deliver again while the first handler runs.
4. **Only production subscribes to the notification topic.** A Play app has one
   topic; if validation subscribed as well, each deployment would log a WARNING
   for the other's renewing purchases and bury the real one. Validation verifies
   purchases through the app's own call (`/play/purchases`) only. Play counts as
   configured only with all four `GOOGLE_*` variables, so set them on validation
   too (with values of its own for the two `GOOGLE_PUBSUB_*` ones) and create no
   subscription for it.
5. Add license testers (Settings, License testing). Their purchases are free,
   renew on a fast clock and are recorded as `sandbox`.

**Sandbox test script**, per store, on a real device, with `BILLING_ENABLED=1` and
`/me` checked between steps. Only production receives store notifications (App
Store sandbox ones included, Play's topic has one subscriber), so each step names
the server it runs against. A step that changes the subscription in the store
and needs the server to hear of it runs against **production**.

- *iOS* (an App Store Connect sandbox tester, or a TestFlight build):
  - **Validation** (the app's own transaction call, no notification needed): buy
    Tier 1 and check `/me` right after; upgrade to Tier 2 (immediate, the app
    calls the server); restore purchases on a fresh install. Buy the same
    subscription from a second TraxJourney account: 409 `owned_by_other_account`.
  - **Production** (these depend on App Store Server Notifications v2, which
    the sandbox sends to production): downgrade to Tier 1 (`pending_plan` set,
    applies at renewal), cancel in the App Store (the plan stays to the period
    end, `cancel_at_period_end`), let the sandbox renewal or expiry run (the
    plan follows), and refund through Apple (the plan ends).
- *Android* (a license tester):
  - **Validation** (the app's own call, `/play/purchases`): buy Tier 1, check
    `/me`, restore on a fresh install, and the second-account 409. Kill the app
    after paying and before the server call, and check the purchase is
    acknowledged on the next launch.
  - **Production** (Real-time Developer Notifications): check the purchase is
    also acknowledged on the push, then cancel and resubscribe in Play, let the
    fast-clock renewal or expiry run, and check `/me` follows each.
- Both: with a Stripe subscription live the plan page offers no store purchase;
  with two subscriptions the duplicate banner shows; deleting the account cancels
  the Play subscription, and the App Store one keeps renewing, as the dialog says.

## Not in scope yet

- Feature gates beyond trip count, storage, trip length and videos.
- Store-native trials and offer codes (Stripe `trial_period_days`, App Store
  introductory offers, Play free-trial phases): the trial is one server-side
  grant instead (see [Trial](#trial)).
- Trials for accounts that existed before the trial shipped, and an admin
  control to grant or end a trial.
- Tying a trial to a person: a second account gets a second trial.
- Dunning and receipt emails (Stripe sends its own for now).

### Owner steps for the trial

1. Decide the trial's plan and length. The defaults are `tier_2` for 14 days;
   set `TRIAL_PLAN` and `TRIAL_DAYS` in the server's environment to change
   them, and `TRIAL_DAYS=0` to switch trials off.
2. Decide whether production enforces quotas (`BILLING_ENFORCE_QUOTAS`). The
   over-plan pause takes effect only with it on; with it off, accounts whose
   trial ended lose nothing. Read [Over the plan](#over-the-plan) first: with
   enforcement on, an existing account that is already over its plan can no
   longer add data either.
3. Confirm that existing accounts get no trial (the default) and that a second
   account gets a second trial (accepted).
4. Read and approve the trial wording in `legal/terms.html` (section 7, "Trial"
   and "Going over a limit"; the page is still marked DRAFT), and confirm that
   `legal/privacy.html` covers service e-mails about the account's plan.
5. Raise the trial with App Review (App Store and Google Play): neither
   store's published rules were confirmed to accept a trial that is not a
   store offer. `TRIAL_DAYS=0` switches it off if a store objects.
6. Run the trial checks in [LAUNCH_QA.md](LAUNCH_QA.md) (B9 to B12) before the
   release that ships it.
