# Self-service password reset — Plan for #693

## Problem

Someone with an e-mail account who forgets their password has no way back in
on their own. `api/auth.py` has no forgot-password or reset route, and the
login screen has no "Forgot password?" link. Today the only path is an admin
reset (`api/admin.py` `reset_password`): the admin sets a temporary password,
and the user is then forced to change it
(`flutter_client/lib/src/auth/forced_change_password_screen.dart`). So the user
has to contact support. The v1.0 launch QA has a "Password reset" check on
every platform (`docs/LAUNCH_QA.md` row A5), and store reviewers expect a
self-service path. Found while checking #583.

A second gap shows up once a reset exists: a reset doesn't sign anyone out.
Sessions are stateless JWTs that last 7 days (`api/deps.py`,
`_JWT_EXPIRY_HOURS`), and `get_current_user` never checks the database. A
password change, an admin reset and a self-service reset all leave every
existing session working. People often reset because they suspect someone
else has their password, and in that case a reset that leaves the other
person signed in does nothing.

## Current state

- **E-mail verification** (`src/auth/email_verification.py`, issue #110) is the
  flow to copy. It keeps one token row per user (`EmailVerification`,
  `models/user.py`) and replaces any older token on resend. The row records the
  address the token was issued for, and consuming the token deletes it. The
  e-mail goes out from a background task through
  `src/email/service.get_email_service()` (Brevo), using templates in
  `src/email/templates/` and rendered by `src/email/templates.py`. The link is
  `{FRONTEND_ORIGIN}/verify-email/<token>`. The token is stored **in plain
  text**.
- **Rate limits.** `src/utils/rate_limit.py` has `KeyedRateLimiter` and
  `consume_rate_limit(key)`: per key, in process memory. There is one API
  worker (`entrypoint.sh`). `/resend-verification` uses it, keyed by user.
  The API sees the real client IP because uvicorn runs with `--proxy-headers`
  (`entrypoint.sh`).
- **Login lookup.** `POST /auth/token` finds `LocalUser.username ==
  body.username`, where the username is the e-mail address. Google and Apple
  accounts get a "shadow" `LocalUser` named `google_<sub>` or `apple_…`, with
  an empty `password_hash` (`api/auth.py` `google_login`). So an e-mail lookup
  on `LocalUser` never finds one. Their address lives on
  `UserInfo.email`, with `auth_provider` "google" or "apple".
- **Sessions.** `create_access_token` (`api/deps.py`) signs the profile claims
  and an `exp` 7 days out. `get_current_user` and `get_optional_current_user`
  decode the token, reusing the access-log middleware's decode
  (`request.state.jwt_payload`), and never touch the database. `require_admin`
  is the only dependency that re-reads the database (`is_admin`).
- **Password change.** `change_password` returns a fresh `TokenResponse`, and
  the client persists it. The admin reset sets a random temporary password and
  `password_change_required`, and refuses passwordless accounts with 409.
- **The client on 401.** Only the profile check (`getMe`) signs the device out
  on a 401, when the app starts and in the background restore
  (`auth_notifier.dart`). Other calls just fail. Not every 401 is about our
  session: a Polarsteps import returns 401 for a Polarsteps login failure
  (`polarsteps_import_notifier.dart`). Signing out clears the token and the
  on-device caches **but not the device's encryption keys**, so a device
  signed out by the server is still a trusted E2EE device when its owner signs
  back in.
- **End-to-end encryption.** The password is not part of the key chain (#630,
  PR #640). A reset never touches encrypted data, which is why the admin reset
  is allowed at every tier.
- **App links.** Android's `AndroidManifest.xml` opens `/share`, `/join` and
  `/verify-email` in the app (`autoVerify`). iOS uses the
  `apple-app-site-association` file served by `api/router.py`, with
  components `/share/*`, `/join/*` and `/verify-email/*`.
  `Runner.entitlements` names only the domain.
- **Privacy policy.** `legal/privacy.html` lists the e-mails we send:
  "address confirmation, invitations, poster or video ready or failed".

## Decisions

1. **A reset is an e-mailed link: single use, short-lived, stored hashed.**
   `POST /auth/forgot-password {email}` e-mails
   `{FRONTEND_ORIGIN}/reset-password/<token>`. `POST /auth/reset-password
   {token, new_password}` sets the password.
   - The token is 32 random bytes, URL-safe. Only its SHA-256 is stored, so
     anyone who can read the database (a backup, say) cannot use a pending
     reset. It is a live credential, unlike a verification token.
   - It is valid for **1 hour**, not verification's 24 hours, because it
     grants the account rather than confirming an address.
   - There is at most one per account, and asking again replaces the old one,
     as `issue_token` does.
   - *Rules out* reusing `EmailVerification`: its token is plain text, its TTL
     is wrong, and consuming a verification token must not be able to set a
     password.
2. **The answer never reveals whether an address is registered.**
   `forgot-password` always returns `200 {"ok": true}`, with the same body,
   whatever was entered. Every e-mail is sent from a background task after the
   response, so its timing doesn't leak either. Three cases, each sending
   only to the address that was entered:
   - **A local account with that username** gets the reset link.
   - **Otherwise, a Google or Apple account with that `UserInfo.email`** gets
     an e-mail saying the account signs in with Google or Apple and has no
     password (owner decision, 2026-12-06).
   - **Otherwise**, nothing is sent.

   A disabled local account (`enabled=False`) counts as no account.
3. **Rate limits are per address and per IP**, in two `KeyedRateLimiter`
   instances of reset's own, in `src/auth/password_reset.py` (the shared
   `consume_rate_limit` is fixed at 10 per hour):
   - per address, keyed on the normalized address: 3 per hour;
   - per IP, keyed on the client address: 10 per hour.

   The request model caps the address at 320 characters, the longest valid
   e-mail address. The IP limit is counted first, and the address limit only
   when the IP limit allowed the request, so a refused flood adds no address
   keys. The limiter never forgets a key until the API restarts. That is
   accepted at the E1 scale, but watched: each time either limiter passes
   another 10,000 keys, a warning is logged with the key count and the longest
   key length, never a key (review R1-7, Guard).

   Both are counted before anything else. Going over either still returns
   the same 200 and sends nothing: a 429 for one address only would reveal
   that someone recently asked for it. Each refusal is logged with the key
   type, never the address. *Rules out* a 429, which is what
   `/resend-verification` returns, because that endpoint is authenticated and
   has nothing to hide.
4. **Session epochs: what ends other sessions** (owner decision, 2026-12-06).
   - `UserInfo` gains `session_epoch: int = 0`, and every token carries it as
     the claim `sep`.
   - A token is accepted only if its `sep` equals the account's current epoch.
     A token with no `sep` (every token issued before this ships) counts as 0,
     so nobody is signed out by the deploy.
   - Ending sessions means incrementing the epoch, in the same transaction as
     the password write. That happens in three places:
     - completing a self-service reset;
     - `change-password`, which already returns a fresh token. The forced
       change screen stores it, but the Settings screen throws it away
       (`settings_screen.dart`), so it must store it too, or the device that
       changed the password signs itself out (review R1-4). Installed builds
       can't get that fix: changing the password from Settings on one signs
       that device out at its next start, and its owner signs back in with
       the new password. The owner accepts that (2026-12-06);
     - the admin reset.
   - *Rules out* a "valid after" timestamp. JWT `iat` has one-second
     resolution, so a token issued in the same second as the cut is ambiguous.
     A counter has no edge.
   - *Rules out* a token denylist, which needs every issued token recorded.
5. **The epoch check is cached in process memory.**
   - `src/auth/session_epoch.py` keeps a dict from user id to epoch. A miss
     reads `UserInfo.session_epoch`.
   - A bump writes the database, then updates the dict after the commit.
   - **A cached epoch never goes down.** Every write to the dict, from a miss
     or from a bump, stores the larger of the cached value and the new one,
     under the lock. Without this, a miss that read epoch N before a bump
     committed could store N after the bump stored N+1, and every pre-reset
     token would work again until a restart (review R1-1).
   - This is correct because there is one API process (E1). The RQ workers
     never authenticate a request.
   - **Deleting an account marks it deleted in the cache**, after the deletion
     commits, in both deletion paths: `DELETE /auth/me` and the admin's
     `DELETE /admin/users/{id}`. The mark is a tombstone that no later write
     can replace: a miss that read the row before the deletion committed, or
     a `remember` that lands just after, stores nothing over it (review
     R2-1). Account ids are never reused (`sqlite_autoincrement`), so a
     tombstone is never wrong, and there is at most one per deletion. A
     deleted account is rejected whether the cache holds its tombstone or,
     after a restart, misses and finds no row. Without the mark, the cache
     filled by the deleting request itself would keep the account's other
     devices signed in (review R1-2). That is a behaviour change: today a
     deleted account's token works until it expires.
   - The check goes into `get_current_user` and `get_optional_current_user`,
     after the token is decoded or reused from the middleware. The access-log
     middleware keeps its quiet decode and doesn't check the epoch, because
     logging an old token's user id is harmless.
   - A stale token gets a 401 from `get_current_user`, and is treated as
     anonymous (`None`) by `get_optional_current_user`.
6. **Session 401s say so, and the client signs out on them alone.**
   - Every 401 that `get_current_user` raises carries
     `WWW-Authenticate: Bearer error="invalid_token"`: missing, expired,
     malformed or stale-epoch.
   - The Flutter API client turns that header into a session-ended signal,
     which ends the session the same way the 401 from `getMe` does
     (`logout()` plus `_endSession()`).
   - Any other 401, such as Polarsteps saying its own login failed, stays an
     ordinary error.
   - *Rules out* "sign out on every 401", which would sign people out for a
     wrong Polarsteps password.
7. **Completing a reset signs that device in.**
   - `reset-password` writes the new password, clears
     `password_change_required`, and bumps the epoch. It marks the address
     verified when the token's address still matches the account's, because
     opening the link proves the inbox. Then it deletes the token and returns
     a `TokenResponse` minted with the new epoch.
   - An unknown, expired or used token, or one whose address no longer
     matches, gets a 404 with one message: "This reset link is invalid or has
     expired. Ask for a new one."
   - *Rules out* sending the user back to the login screen: the token already
     proves control of the account.
8. **The new password follows today's rules**, which on the server are "not
   empty". A minimum length would be a policy change for registration and
   change-password too, so it is left out of this plan (see Open decisions).
9. **The reset link opens in the app**, like `/verify-email`:
   - `/reset-password` goes in the Android intent filter and in the iOS
     association file;
   - the route is public in `app_router.dart`, like `/verify-email/`.

   An installed build without the new intent filter opens the link in the
   browser, where the web app handles it (E5).

## Review envelope

REVIEW.md defaults apply, plus:

- **A new unauthenticated endpoint that sends e-mail**
  (`/auth/forgot-password`). Its caller is fully untrusted (E2). The answer
  must not reveal which addresses are registered through its body or status
  code. Response timing is out of scope: `POST /auth/register` already
  answers 409 for any registered password account, and the owner accepts
  that (2026-12-06), so the guarantee is this endpoint's answer, not the
  whole auth surface.
- **A per-request database read on a cache miss**, at the scale in E1: a few
  hundred accounts, so the cache never needs evicting.
- **The in-process cache and rate limiter assume one API process (E1).** A
  finding that needs several API processes is D1.

## Boundaries crossed

- **Schema (F4).** Two Alembic migrations, chained:
  - `UserInfo.session_epoch`: INTEGER NOT NULL, server default 0;
  - a new table `passwordreset`: `id`, `user_info_id` (unique, FK `userinfo.id`,
    ON DELETE CASCADE), `token_hash` (unique, indexed), `email`, `expires_at`.

  Existing rows get epoch 0. Nothing is backfilled.
- **The session token (API contract).**
  - New tokens carry `sep`.
  - Old tokens without it count as epoch 0 and stay valid until their own
    `exp` or the account's first epoch bump. No forced sign-out at deploy.
  - Old clients ignore the new claim, since they only read `exp` and the
    profile.
- **Behaviour old clients will see (E5).**
  - After a reset or password change elsewhere, an old build gets 401s. It
    signs out at the next app start or background profile check, as it does
    today for an expired token. Only new builds sign out mid-session.
  - After an admin reset, the admin's own session is unaffected, since only
    the target account's epoch moves.
- **API.**
  - Two new endpoints: `POST /auth/forgot-password` and
    `POST /auth/reset-password`.
  - `change-password` and the admin reset keep their request and response
    shapes.
  - Every session 401 gains a `WWW-Authenticate` header.
- **Account deletion.** `passwordreset` rows go with the account (FK cascade).
  The deletion code is checked to see whether it deletes child tables by
  hand; if it does, the new table goes on its list.
- **Exports.** None: neither the reset row nor the epoch is user data.
- **Privacy policy.** The list of e-mails we send gains "password reset", and
  the "Last updated" date changes. That is wording on the owner's legal page,
  so the owner should check it before release.

## Conventions

- Never log a reset token, its hash, or the e-mail address that was entered.
  Log the user id only when an account was found, and the case otherwise
  ("no account", "rate limited", "passwordless notice").
- Every comparison with a stored token hash uses `hmac.compare_digest`, or a
  database lookup on the hash. Never compare the plain token.
- Every new string a user sees is in English, matching the existing auth
  screens.

## Open decisions

- **A minimum password length** across register, change and reset. Not
  needed for this plan, but worth deciding before v1.0, as a separate issue.
  Recommendation: 8 characters, enforced by the server for new passwords
  only.
- **The privacy-policy wording** (Boundaries crossed). The owner checks it
  before release, not before delivery.

## Execution units

### Wave 1

#### U1 — Session epochs

- **Goal:** Tokens carry the account's session epoch, and the API rejects any
  token whose epoch is not current. `change-password` and the admin reset end
  every other session.
- **Scope:**
  - `models/user.py` (the `UserInfo.session_epoch` field only);
  - one new migration in `alembic/versions/`;
  - `src/auth/session_epoch.py` (new);
  - `api/deps.py`;
  - `api/auth.py` (`change_password` and `delete_account` only);
  - `api/admin.py` (`reset_password` and `delete_user` only);
  - `tests/test_session_epoch.py` (new);
  - existing tests that build tokens by hand, only if they break.
- **Context:**
  - Read Decisions 4–6 and `docs/REVIEW.md` §2 (E1).
  - Follow an existing migration that adds a column with a server default,
    for example `alembic/versions/f6a7b8c9d0e1_add_lock_version_to_project.py`.
  - The cache is shaped like `src/utils/rate_limit.py`: a module-level object
    behind a `threading.Lock`, with a `reset()` for tests.
  - `require_admin` in `api/deps.py` is the existing example of a dependency
    that re-reads the database.
  - Memory note: check `alembic heads` after rebasing. There must be exactly
    one head.
- **Do:**
  1. Add `session_epoch: int = 0` to `UserInfo`, and a migration that adds the
     column with `server_default="0"`, NOT NULL.
  2. In `src/auth/session_epoch.py`, add:
     - `current_epoch(user_id) -> int | None`: from the cache, else the
       database; `None` when the account doesn't exist;
     - `bump(sess, user_info) -> int`: increments the field and adds it to
       the session; the caller commits;
     - `remember(user_id, epoch)`: updates the cache, called after the commit;
     - `forget(user_id)`: replaces the account's entry with a tombstone,
       called after a deletion commits. A tombstoned id is never overwritten,
       by a miss or by `remember`, and `current_epoch` returns `None` for it
       (Decision 5, review R2-1);
     - every write to the cache, from a miss or from `remember`, stores the
       larger of the cached value and the new one, under the lock (Decision 5,
       review R1-1);
     - `reset()` for tests.
  3. `create_access_token` adds `"sep": user_info.session_epoch`.
  4. `get_current_user`, for both the cached and the decoded payload:
     - reads `sep`, defaulting to 0;
     - raises 401 if `current_epoch(sub)` is `None` or differs.

     `get_optional_current_user` returns `None` in that case.
  5. Every 401 that `decode_token` and `get_current_user` raise carries
     `headers={"WWW-Authenticate": 'Bearer error="invalid_token"'}`. Leave the
     `HTTPBearer` "not authenticated" path as FastAPI produces it, and say in
     the report what status and header it gives.
  6. `change_password`:
     - bump the epoch in the same transaction as the hash write;
     - commit, then `remember`;
     - return the token minted from the refreshed `user_info`.
  7. The admin `reset_password` does the same: bump, commit, `remember`.
  8. `delete_account` and the admin `delete_user` call `forget(user_info_id)`
     after the deletion commits (Decision 5, review R1-2).
- **Acceptance:**
  - `tests/test_session_epoch.py` covers:
    - a token without `sep` is accepted while the epoch is 0;
    - a token with an old `sep` gets 401, and the response has the
      `WWW-Authenticate` header;
    - after `change-password`, the old token gets 401 and the returned token
      works;
    - after an admin reset, the target's old token gets 401 and the admin's
      own token still works;
    - a deleted account's token gets 401 on another device, after the
      deleting request itself went through `get_current_user`: delete through
      `DELETE /auth/me` and through the admin endpoint, with the cache
      already holding the account;
    - a miss that read the old epoch and stores it after a bump does not
      lower the cached value (call the store with the old value after
      `remember` with the new one);
    - after `forget`, neither a miss's store with the epoch it read earlier
      nor a late `remember` brings the account back: its token still gets
      401 (review R2-1);
    - `get_optional_current_user` treats a stale token as anonymous, on a
      share endpoint;
    - the cache reads the database once per user, then serves from memory,
      counted with a spy;
    - each guard checked by removing it and watching a test fail.
  - `pytest --collect-only -q` over the whole suite (with the CI ignores)
    collects with no errors.
  - The full suite passes.
  - `alembic heads` shows one head, and `alembic upgrade head` on a copy of a
    seeded SQLite database succeeds.
- **Out of scope:**
  - the reset endpoints;
  - any client change;
  - signing out on logout (there is no server logout);
  - expiring tokens sooner.
- **Latitude:** local design (helper names and the cache's internals).
- **Escalate if:**
  - the middleware's cached payload can't be checked without changing
    `api/middleware.py`;
  - some other route decodes session tokens outside these two dependencies;
  - an existing test asserts that a token stays valid after a password change;
  - a file outside Scope needs changing (X3).
- **Depends on:** —

### Wave 2

#### U2 — Reset endpoints, tokens and e-mails

- **Goal:** `POST /auth/forgot-password` and `POST /auth/reset-password` work
  as Decisions 1, 2, 3 and 7 describe.
- **Scope:**
  - `models/user.py` (the new `PasswordReset` model only);
  - one new migration in `alembic/versions/`, whose `down_revision` is U1's;
  - `src/auth/password_reset.py` (new);
  - `src/utils/rate_limit.py` (one read-only `key_count()` method on
    `KeyedRateLimiter`, for the R1-7 guard);
  - `src/email/templates.py`;
  - `src/email/templates/password_reset.{txt,html}.jinja2` and
    `password_reset_no_password.{txt,html}.jinja2` (new);
  - `api/auth.py` (the two new endpoints and their request models);
  - `api/router.py` (the association file's `components` only);
  - `src/auth/account_deletion.py`, only if it deletes child tables by hand;
  - `legal/privacy.html` (the e-mail list and the "Last updated" line);
  - `tests/test_password_reset.py` (new).
- **Context:**
  - Read Decisions 1, 2, 3 and 7, and the Conventions.
  - Follow `src/auth/email_verification.py` (`issue_token`, `consume_token`,
    `send_verification_email`), `verify.*.jinja2`, and
    `render_verification_email`.
  - The endpoints are shaped like `verify_email` and `resend_verification`.
  - `tests/test_email_verification.py` is the test example. Copy how it fakes
    the e-mail service and resets the rate limiter.
  - Use U1's `session_epoch.bump` and `remember`.
- **Do:**
  1. Add a `PasswordReset` table and its migration:
     - `user_info_id` unique, FK with ON DELETE CASCADE;
     - `token_hash` unique and indexed;
     - `email`, `expires_at`.
  2. In `password_reset.py`:
     - `issue(sess, user_info) -> str`: deletes the old row, stores the
       SHA-256 of `secrets.token_urlsafe(32)`, and returns the plain token;
     - `consume(sess, token) -> UserInfo | None`: looks up the hash; expired,
       missing or address-mismatch → delete the row if there is one, return
       `None`; the caller deletes the row on success;
     - `TOKEN_TTL_MINUTES = 60`;
     - the two background send functions.
  3. `forgot-password`:
     - normalize the address with `src.email.address`;
     - count the IP limit first, using `request.client.host`, and the
       address limit only if the IP limit allowed it (Decision 3);
     - after counting, log the warning from Decision 3 when either limiter has
       passed another 10,000 keys (review R1-7, Guard);
     - then pick one of the three cases from Decision 2, queue the e-mail if
       there is one, and return `{"ok": true}`;
     - the address field has `max_length=320`;
     - malformed input still gets 422 from Pydantic. The body model takes the
       address as a plain string, so a non-address gets the same 200 as an
       unknown one.
  4. `reset-password`:
     - consume the token, otherwise 404 with the Decision 7 message;
     - find the `LocalUser`, and refuse with that same 404 if it's missing or
       has an empty hash;
     - set the hash, clear `password_change_required`, mark the address
       verified when it matches, bump the epoch, delete the row, commit, then
       `remember`;
     - return `_token_response`.
  5. Add `{"/": "/reset-password/*"}` to the association components.
  6. Check `account_deletion.py`. If it deletes child tables by hand, add
     `PasswordReset` to its list.
  7. In `privacy.html`:
     - add "password reset" to the list of e-mails in the table row and in
       the sign-up bullet ("We send you an email to confirm the address…");
     - set "Last updated" to the delivery date.
- **Acceptance:**
  - `tests/test_password_reset.py` covers:
    - the same status and body for an existing local account, a Google
      account, an Apple account, an unknown address, a disabled account and a
      rate-limited request;
    - which e-mail is queued in each case, and that none is queued when rate
      limited;
    - the stored value is a hash, never the token;
    - a token works once and expires after 60 minutes (with an injected
      clock);
    - asking again kills the previous link;
    - the address-mismatch case;
    - reset sets the password and verifies the address;
    - reset ends other sessions, and the old token gets 401;
    - the returned token works;
    - the association file lists `/reset-password/*`;
    - requests refused by the IP limit add no address keys;
    - the key-count warning fires when a limiter passes the threshold
      (patch the threshold down in the test), and its message holds no key;
    - an address over 320 characters gets 422;
    - nothing in the captured logs contains the token or the entered address;
    - each guard checked by removing it and watching a test fail.
  - The suite collects with no errors and the full suite passes.
  - `alembic heads` shows one head.
- **Out of scope:**
  - password strength rules;
  - a CAPTCHA;
  - telling the user by e-mail that their password changed;
  - any client change.
- **Latitude:** local design (template wording, helper names).
- **Escalate if:**
  - `request.client` is `None` in the test client in a way that weakens the IP
    limit;
  - an account can carry two local users with the same username;
  - the deletion code needs more than adding one table to its list;
  - a file outside Scope needs changing (X3).
- **Depends on:** U1.

#### U3 — Client: sign out on a session 401

- **Goal:** Any authenticated request that comes back 401 with
  `WWW-Authenticate: Bearer error="invalid_token"` ends the session, exactly
  as the 401 from `getMe` does. Any other 401 stays an ordinary error.
- **Scope:**
  - `flutter_client/lib/src/api/client.dart`;
  - `flutter_client/lib/src/auth/auth_notifier.dart`;
  - `flutter_client/lib/src/settings/settings_screen.dart` (the password-change
    handler only, review R1-4);
  - new tests under `flutter_client/test/`.
- **Context:**
  - Read Decision 6.
  - `auth_notifier.dart` `_refreshMeInBackground` is the behaviour to
    reproduce: `_service.logout()`, then `_endSession()`, then
    `notifyListeners()`.
  - `ApiException` lives in `client.dart`.
  - Memory note: run Flutter tests in the `traxjourney-flutter-3.50.1-tests`
    container, with `MSYS_NO_PATHCONV=1`.
- **Do:**
  1. In `client.dart`, add a settable `onSessionEnded` callback. Call it once
     per failing request when the response is a 401 with that header **and**
     the request carried a token. Still throw the `ApiException` as today.
  2. `AuthNotifier` sets the callback when it is created and clears it when
     disposed. The callback ends the session and notifies listeners. Make it
     idempotent: several requests failing together sign out once.
  3. In `settings_screen.dart`, store the token and user that
     `changePassword` returns, exactly as
     `forced_change_password_screen.dart` does (`AuthService().persistToken`,
     then `AuthNotifier.updateUser`). Otherwise the epoch bump signs out the
     device that changed the password (Decision 4, review R1-4).
- **Acceptance:**
  - Widget or unit tests:
    - a 401 with the header signs out;
    - a 401 without it, as from the Polarsteps import, doesn't;
    - several failing together sign out once;
    - a request sent without a token doesn't trigger it.
    - changing the password in Settings stores the returned token, so the
      next request carries it.
  - `flutter analyze` is clean.
  - `flutter test` passes.
- **Out of scope:**
  - wiping the on-device caches. That stays `logout()`'s job, as the comment
    on `_endSession` explains;
  - any change to encryption keys;
  - showing a "signed out" message (a separate decision).
- **Latitude:** local design.
- **Escalate if:**
  - the client sends some requests outside `client.dart`, such as uploads or
    image fetches, that would need the same handling;
  - a file outside Scope needs changing (X3).
- **Depends on:** U1 (the header contract).

### Wave 3

#### U4 — Client: forgot-password and reset screens

- **Goal:** A "Forgot password?" link on the login screen leads to a screen
  where the user asks for a link. The emailed link opens a screen that sets
  the new password and signs the device in.
- **Scope:**
  - `flutter_client/lib/src/auth/login_screen.dart`;
  - `forgot_password_screen.dart` (new);
  - `reset_password_screen.dart` (new);
  - `auth_service.dart`;
  - `auth_notifier.dart` (one new method that completes a reset and stores
    the token);
  - `flutter_client/lib/src/core/app_router.dart`;
  - `flutter_client/android/app/src/main/AndroidManifest.xml`;
  - new tests under `flutter_client/test/`.
- **Context:**
  - Read Decisions 2, 7 and 9.
  - The reset screen is shaped like `verify_email_screen.dart`: a token from
    the route, a public route.
  - The forgot screen is shaped like `forced_change_password_screen.dart`.
  - The new notifier method stores the token the way the login methods do.
  - Use `design_tokens.dart` for every new widget (memory: design system).
  - `flutter_client/test/verify_email_test.dart` is the test example.
- **Do:**
  1. Add a "Forgot password?" `TextButton` under the password field on the
     login screen. It goes to `/forgot-password` and pre-fills whatever
     address is already in the field.
  2. The forgot screen has an address field and a submit button. Whatever the
     answer, it then shows: "If an account uses this address, we've sent it
     an e-mail. The link works for one hour." It offers a way back to the
     login screen. A network error shows the usual error, not the
     confirmation.
  3. The reset screen at `/reset-password/:token` has a new-password field and
     a confirm field, validated with `password_rules.dart`'s match check. On
     submit:
     - success → store the token and go to `/projects`;
     - 404 → show the server's message and a button to `/forgot-password`.
  4. In the router, make `/forgot-password` and `/reset-password/` public, and
     let a signed-in user reach `/reset-password/` without being bounced, as
     `/verify-email/` does.
  5. In the Android manifest, add
     `<data … android:pathPrefix="/reset-password"/>` to the App Links filter,
     and mention it in its comment.
- **Acceptance:**
  - Widget tests:
    - the login screen shows the link, and it carries the address across;
    - the forgot screen shows the same confirmation for any 200;
    - the reset screen rejects a mismatched confirmation, stores the token
      and navigates on success, and shows the message and the re-ask button
      on 404;
    - the router lets `/reset-password/x` through with and without a session.
  - `flutter analyze` is clean.
  - `flutter test` passes.
- **Out of scope:**
  - password strength rules;
  - iOS project files (the association is server-side, handled in U2);
  - any change to the web host config.
- **Latitude:** local design (layout and wording within these messages).
- **Escalate if:**
  - the router's redirect logic needs restructuring rather than one more
    public prefix;
  - a file outside Scope needs changing (X3).
- **Depends on:** U2 (the endpoints) and U3 (both touch `auth_notifier.dart`).

## Definition of done

- On web, Android and iOS, someone who forgot their password can:
  - tap "Forgot password?";
  - enter their address;
  - receive a link that works once, for one hour;
  - set a new password and land signed in.
- `forgot-password` gives the same status and body for every address,
  registered or not, password or Google/Apple, and when rate limited. A
  Google or Apple account gets the explanatory e-mail instead of a link.
- The database never holds a usable reset token.
- After a reset, a password change or an admin reset:
  - every other session gets 401 on its next request;
  - a new client signs out on it straight away;
  - the device that made the change stays signed in.
- Deploying this signs nobody out.
- The privacy policy lists password-reset e-mails.
- The server suite and the Flutter tests pass, with one Alembic head.
- `docs/LAUNCH_QA.md` A5 has code behind it on every platform. The manual
  pass is still the owner's.
