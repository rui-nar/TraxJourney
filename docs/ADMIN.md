# Admin dashboard (issue #25)

An admin-only page giving operators a high-level view of a deployment: user
count + recent sign-ups, per-user storage, project/activity/memory counts,
aggregate totals, each user's billing plan and chosen encryption tier — plus a
user search, a password reset, user deletion, a live log-level switch and a
broadcast email.

Reach it at the admin-panel icon in the projects-screen app bar (shown only to
admins), **Settings → Admin → "Open admin dashboard"**, or the `/admin` route
directly.

## Who is an admin
- **Seeded account:** on startup, if no `admin` user exists, one is created with
  username `admin` / password `admin`. It is flagged `is_admin` and
  **must change its password on first login** (the app blocks everything else
  until it does). ⚠️ **Change this password before exposing the instance.**
- **`ADMIN_EMAILS`** (optional): a comma-separated, case-insensitive list of
  emails; matching accounts are promoted to admin on login. Use this to make
  your own real account an admin.
- **Granted from the dashboard:** an admin can promote/demote any user found
  via the search box ("Make admin" / "Remove admin"). An admin cannot revoke
  their own access — this guarantees there's always at least one admin left
  to undo a mistake. Note that `is_admin` is baked into the JWT at login time,
  so a promoted/demoted user must log out and back in for the change to take
  effect client-side (the server-side `/api/admin/*` gate always re-checks the
  DB, so revocation is enforced immediately regardless).

Access is enforced server-side: every `/api/admin/*` route requires an admin
(`require_admin`, re-checked against the DB) and returns **403** otherwise.

## What it shows — and what it deliberately does NOT
Only **metadata**: counts, on-disk sizes, emails/display names, signup dates,
billing plan, and encryption tier. It **never** shows memory or journal content. This keeps it
compatible with the (separate) end-to-end-encryption work: E2EE hides *content*,
and the dashboard only ever surfaces *metadata*.

Storage per user is the sum of file sizes under `data/users/{id}/`. The walk is
**cached** and computed off the request's DB path, with an explicit
**"Recalculate storage"** action — so a dashboard load never holds a database
connection during a slow filesystem scan.

### Funnel
The **Funnel** card answers one question: of the people who signed up in a
given week, how many created a trip, made a poster or a video, and started
paying? It reads weekly totals. It never shows who did what.

**Cohort.** A cohort is the accounts that signed up in one calendar week,
Monday 00:00 UTC to the next Monday. Admin accounts are left out, and so are
accounts with no recorded sign-up time (older than that column).

**Window.** Each account is watched for **21 days from its own sign-up**. A
step counts only if it happened inside that account's 21 days. The 14-day trial
fits inside, with a week left to decide. A step that comes later is not counted.

**The steps.** Each is counted on its own, not as a share of the step before,
so a week can show more exports than first trips.

- **Sign-ups**: accounts in the cohort.
- **First trip**: accounts that own at least one trip created inside their
  window. A trip created in the app and a trip imported are not told apart,
  because nothing stored tells them apart.
- **Exported**: accounts that requested at least one poster that finished, or
  one video that was made (finished, or finished and since expired), inside
  their window. A video preview does not count.
- **Paid**: accounts with at least one store subscription first seen inside
  their window, not from a sandbox, and past the trial: a store's own trial, a
  payment still awaiting confirmation and a plan granted by an operator are not
  payments. A subscription that was later canceled still counts: nothing stored
  tells a cancellation after a payment from a trial that ended unpaid.

Percentages are the share of the week's sign-ups. A week with no sign-ups shows
no percentage.

**Pending weeks.** A week is *in progress* until its last account's window has
ended, plus one day. The day lets a poster or video requested at the very end
of a window finish, and a payment settle, before the numbers are fixed. A
pending week shows its counts so far and no percentage: they will still grow.

**Frozen totals.** Once a week is closed, its four totals are stored once and
read from the store from then on. An hourly job does this. This is what keeps a
closed week from changing when poster records are deleted after 30 days, when a
subscription's status changes, or when an account is deleted. The stored row
holds totals per week and nothing about an account, and it is kept without a
time limit.

**Late weeks.** A week is marked *late* when it was frozen, or has stayed
unfrozen, more than one day after it closed, for example after an outage or on
the first run after this feature shipped. Its numbers may undercount:

- **Posters**: the poster records of its earliest accounts expire 30 days after
  they finish, so exports may be low.
- **Deleted accounts and trips**: accounts and trips deleted in the meantime
  are missing.
- **Paid starts**: see the next point.

A week with no sign-ups is never late.

**Paid starts may be low for older weeks, late or not.** Subscriptions that
existed before the store-subscription migration were copied with the time of
their last event, not their first. For any week whose sign-ups predate that
migration, the paid count can be low even if the week was frozen on time.

**What it cannot know.**

- **Deleted accounts and deleted trips are not counted.** Deleting an account
  removes it from its week, at every step. A trip deleted before the week was
  frozen leaves no trace, so someone who tried a trip and deleted it reads as
  "no first trip", and the count of a pending week can go down.
- **Where a sign-up came from is not recorded.** There is no source, no page
  view and no visitor count, and share-link visits are not part of this funnel.
- A week with only one or two sign-ups keeps its counts after those accounts
  are deleted. The row names no account, but it is a total small enough to
  deserve care.

## User search + password reset
Search users by email / username / display name, then optionally reset a user's
password (issues a random temporary password with forced-change-on-login).

**Reset works at every encryption tier.** The login password is not part of the
E2EE key chain: the content key is wrapped only to the user's device keys and to
their recovery method, so a reset never touches, unlocks or destroys encrypted
data. After a reset, the user's trusted devices still unlock as before; a new
device still needs approval from a trusted device or the user's recovery
secret. The temporary password gives whoever holds it the account, not the
encrypted content. Google-login accounts have no server password and cannot be
reset (409). Resets are logged with the user's tier.

## Encryption tier (None / Low / Medium / High)
Read by `user_encryption_tier` (`src/admin/tiers.py`) from
`UserInfo.encryption_enabled` and the user's `DBRecoveryWrap.method`:

| Encryption | Recovery method | Tier |
| --- | --- | --- |
| off | — | none |
| on | `escrow` | low |
| on | `qna` | medium |
| on | `recovery_key` / `passphrase` | high |

A user with several recovery methods shows the strongest. An unrecognised
method shows `none`. The tier is informational only: nothing on the dashboard is
gated on it.

## Other admin tools
- **Plan column** (Users table and search results): the user's billing plan,
  marked "Granted" when an admin override set it, with a link to the Stripe
  customer when there is one. Granting or clearing an override
  (`PUT /api/admin/users/{id}/plan`) and the owed-refunds list are API-only — see
  [BILLING.md](BILLING.md).
- **Delete user** (search results): permanently deletes the account and all its
  data. An admin cannot delete their own account here (409).
- **Logging** card: apply DEBUG / INFO / WARNING / ERROR for 15 min, 1 hour,
  4 hours or indefinitely, without a restart, or revert to the `LOG_LEVEL`
  baseline (`/api/admin/log-level`). A restart also drops the override.
- **Send email** card: a plain-text email to the selected users, or to all.
- **Backups** card — in **Settings**, not on the dashboard, shown to admins only:
  pick one of the daily database backups (taken at 02:00 UTC, last 30 kept) from
  the drop-down and **Restore** it, which replaces the entire database
  (`/api/backup/`, admin-only). Restart the API after a restore: sessions are
  checked against an in-memory cache of each account's session epoch, which
  the restore does not clear, so until the restart some people are signed out
  as soon as they sign in.
