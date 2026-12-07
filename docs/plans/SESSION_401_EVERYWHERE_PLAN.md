# Session-ended 401 on every authenticated request — Plan for #703

## Problem

Since #693 (PR #702), the app signs out mid-session when a request gets a
session-ended 401. That is a 401 carrying `WWW-Authenticate: Bearer
error="invalid_token"`, sent on the token the client still holds. The check
is `ApiClient._checkSessionEnded` in `flutter_client/lib/src/api/client.dart`,
and it only sees requests made through `ApiClient`'s own methods.

There are 26 places that send our token some other way:

- 8 uploads;
- 4 direct GETs or POSTs;
- 14 image widgets.

When another device resets or changes the password, these requests fail with
401 and the app does not sign out. Photo screens show broken images, uploads
fail with a generic error, and the user is not told that the session ended.
The next ordinary request or app start still signs out, so the effect is
confusion, not a security gap: the server refuses every one of these requests.

The token also leaves `ApiClient` through three getters:

- `ApiClient.tokenForUpload`;
- `ProjectNotifier.photoAuthHeaders` and `ProjectNotifier.apiToken`;
- `AlbumUpgradeService.authHeaders`.

So every new photo or upload feature has to remember the check itself.

## Current state

Inventory taken 2026-12-07 at main `89e695fa`. Paths are under
`flutter_client/lib/src/`.

**Uploads and direct requests.** All of these hit our API and can see the
full response.

| Site | Kind |
|---|---|
| `projects/projects_notifier.dart` `_uploadFile` | platform streaming uploader (`TripFileUploader`) |
| `projects/projects_service.dart` `importFile` | multipart, global `request.send()`. It has no caller in `lib/` |
| `projects/project_journal_crud_mixin.dart` `uploadJournalPhoto` | multipart, `request.send()` |
| `projects/project_memory_crud_mixin.dart` `uploadMemoryPhoto`, `replaceMemoryPhoto` | multipart POST and PUT, `request.send()` |
| `projects/project_people_crud_mixin.dart` `uploadPersonAvatar` | multipart, `request.send()` |
| `projects/sync_import_notifier.dart` `_uploadPhotoFromUrl` | multipart, `request.send()`. The response is discarded |
| `projects/gpx_import_dialog.dart` `_send` | multipart through an injectable `http.Client` |
| `photos/immich_source.dart` `fetchImmichCandidatesForDay`, `downloadImmichCandidate` | direct POST and GET, injectable client |
| `photos/photo_upgrade_screen.dart` `_fetchImmichThumbnailHash`, `_fetchThumbnailHash` | global `http.get` |
| `projects/map_panel.dart` `_MarkerThumbImageState._load` | global `http.get` |

**Platform uploader.** `projects/upload/trip_file.dart` declares the
`TripFileUploader` interface and `TripFileUploadResponse = ({int statusCode,
String body})`. It has two implementations:

- `trip_file_io.dart`: a streamed `MultipartRequest`;
- `trip_file_web.dart`: `window.fetch` with `FormData`.

Neither returns response headers. `ProjectsNotifier` takes an injectable
`uploader:` (test: `test/projects/project_import_streaming_test.dart`).

**Image widgets.** `Image.network(url, headers: …)` or `NetworkImage`. These
only ever see a `NetworkImageLoadException`, never the response headers.

- `photos/photo_upgrade_screen.dart`: 2 sites;
- `photos/album_upgrade_widgets.dart`: `UpgradeImage` and `showCompareDialog`;
- `projects/journal_detail_modal.dart`: 2;
- `projects/memory_detail_modal.dart`: 5;
- `projects/journal_dialog.dart` and `projects/memory_dialog.dart`: one each,
  with the Bearer header built inline from `apiToken`;
- `projects/social_share_dialog.dart` `_PhotoChip`;
- `projects/people_screen.dart`: a `CircleAvatar` using `NetworkImage`.

The headers come from `ProjectNotifier.photoAuthHeaders`. The public share
view's `SharedProjectNotifier`, in `shared/shared_project_screen.dart`,
overrides it to `{}`, because its photo URLs are `/api/share/<token>/…` links
that need no session.

**Already covered.** Video, poster and export downloads all go through
`getRaw`/`postRaw`. External hosts (Polarsteps, Google avatars, Mapbox)
receive no token.

## Decisions

1. **The token never leaves `ApiClient` for a request.** Every authenticated
   request goes through one `ApiClient` method, which attaches the token and
   runs the session check. *Rules out* exporting the check and calling it at
   each of the 26 sites: the next feature would forget it, as these did.
2. **`ApiClient.send(http.BaseRequest)`** covers multipart and other
   hand-built requests. It sets `Authorization` from the current token,
   replacing any the caller set. It sends through the client's own injectable
   `http.Client`, reads the body with `http.Response.fromStream`, runs the
   session check, and returns the response whatever its status. Callers keep
   their own status handling (quota refusals, 403 bodies, and so on).
   *Rules out* a typed upload helper per endpoint: the call sites already
   differ in how they handle errors, and that difference should stay.
3. **The platform uploader returns headers.** `TripFileUploadResponse` gains
   `Map<String, String> headers`, with lower-cased keys as `package:http`
   gives them; the web version reads `Response.headers`.
   - `ApiClient` gains a pair for requests it cannot send itself:
     - `authorization()` returns the headers to send and the token they
       carry;
     - `checkResponse(statusCode, headers, sentToken)` runs the same check
       as `_checkSessionEnded`.
   - `ProjectsNotifier._uploadFile` is their only user.
   - *Rules out* routing the streaming upload through `send()`. On web the
     uploader must use `fetch` with a browser `File`, so the file is streamed
     without loading it into memory (the #622 work), and `http.Client` cannot
     carry that.
4. **Authenticated images load through `ApiClient`.** A new `ApiImage`
   `ImageProvider` fetches its bytes with `ApiClient.getRaw`, so the session
   check, the timeout and the error path are the same as every other request.
   - Its cache key is the URL. `NetworkImage` uses the same key, so caching
     behaves as before.
   - A failed load reports an error, so each widget's `errorBuilder` still
     runs as today.
   - *Rules out* probing `/api/auth/me` from `errorBuilder`. Many sites have
     no `errorBuilder`, `NetworkImageLoadException` does not carry the
     `WWW-Authenticate` header, and a probe could not tell a session 401 from
     a missing photo.
   - Web loses nothing. `Image.network` with headers already fetches bytes
     there rather than using an `<img>`.
5. **The notifier hands out image providers, not headers.**
   `ProjectNotifier.photoImage(String url) → ImageProvider` returns
   `ApiImage`. `SharedProjectNotifier` overrides it to return a plain
   `NetworkImage(url)`, so the public share view still sends no token.
   `photoAuthHeaders`, `apiToken` and `AlbumUpgradeService.authHeaders` are
   removed once nothing uses them. *Rules out* passing `ApiClient` into every
   widget: the shared view would then send a signed-in viewer's token to share
   links.
6. **A guard test keeps it that way.** `tokenForUpload` is renamed `rawSessionToken`,
   since uploads no longer read it. A test reads every file under
   `flutter_client/lib/` and fails, naming the file and line, when a file
   outside `lib/src/api/` does any of these:
   - contains `Bearer `;
   - reads `rawSessionToken` or calls `.authorization(` (a name used nowhere else in `lib/`, so the scan is exact whatever the receiver; ledger R2-1). The
     allow-list is `auth/auth_notifier.dart` (the JWT-expiry read) and
     `projects/projects_notifier.dart` (the streaming upload, Decision 3);
   - calls `http.get(`, `http.post(`, `http.Client(` or `.send()` on a
     `MultipartRequest`, except at allow-listed file and line pairs, each
     with a reason. For example, `sync_import_notifier.dart`'s fetch of an
     external photo URL is allowed, and so is `SharedProjectNotifier`'s
     token-free `photoBytes`.

   A source scan cannot tell "our API" from an external host, so it uses
   an explicit allow-list (ledger R1-3). *Rules out* relying on review to
   catch the next bypass.
7. **Behaviour on a non-session 401 is unchanged.** An image or upload that
   gets any other error behaves as today.

## Review envelope

REVIEW.md defaults apply. The change is client-only. It adds no new trust
boundary, endpoint or external service, and its concurrency is the existing
one: several requests can fail together, and `AuthNotifier._onSessionEnded`
is already idempotent (#693 U3).

The deferred #693 items R1-5 and I1-1 (a late 401, or another web tab,
clearing the stored token) are out of scope. They have their own revisit
triggers in `docs/reviews/PASSWORD_RESET_PLAN.md`.

## Boundaries crossed

None.

- The API contract, schema, stored data and export formats are unchanged.
- The server already sends the header on every session 401.
- Old clients are unaffected.

## Conventions

- Lower-cased header keys everywhere (`www-authenticate`), as `package:http`
  gives them.
- Tests inject a `MockClient` through `ApiClient(httpClient: …)`. Where a
  site reads the global `api`, the test swaps the global and restores it in
  `tearDown`, as `test/settings/` already does.
- Every migrated site gets a test that a session-ended 401 on its request
  fires `onSessionEnded`, and that a plain 401 or a 404 does not.

## Open decisions

None. The owner delegated delivery on 2026-12-07 ("work silently on #703
until PR is merged"). Decisions 4 and 5, which move images to `ApiImage` and
hand out providers from the notifier, are orchestrator defaults for the owner
to confirm.

## Execution units

### Wave 1

#### U1 — ApiClient: send, authorization/checkResponse, ApiImage; uploader headers; notifier image hook

- **Goal:** provide every channel later units migrate to, without migrating
  any call site yet.
- **Scope:**
  - `flutter_client/lib/src/api/client.dart`;
  - new `flutter_client/lib/src/api/api_image.dart`;
  - `flutter_client/lib/src/projects/upload/trip_file.dart`,
    `trip_file_io.dart` and `trip_file_web.dart`;
  - `flutter_client/lib/src/projects/project_notifier.dart` (add
    `photoImage` and `photoBytes` only);
  - `flutter_client/lib/src/shared/shared_project_screen.dart` (override
    `photoImage` and `photoBytes` only);
  - new tests `flutter_client/test/api/api_client_send_test.dart`,
    `flutter_client/test/api/api_image_test.dart` and
    `flutter_client/test/projects/project_notifier_photo_test.dart`
    (ledger R2-3);
  - the test fakes of `TripFileUploader` that must return the new field
    (`test/projects/project_import_streaming_test.dart`).
- **Context:**
  - Read `client.dart` whole, especially `_checkSessionEnded` and its doc
    comment.
  - Read `test/auth/session_ended_test.dart`, which is the example to follow
    for the session tests.
  - For `ApiImage`, follow Flutter's `MemoryImage` and `NetworkImage`
    providers: an `obtainKey` keyed by the URL, and `loadImage` returning a
    `MultiFrameImageStreamCompleter` whose codec comes from
    `ui.ImmutableBuffer.fromUint8List` and `decode`.
- **Do:**
  1. `ApiClient.send(http.BaseRequest request, {Duration? timeout}) →
     Future<http.Response>`, per Decision 2.
     - **No default timeout:** null means none, as the migrated sites have
       today (Decision 7; ledger R1-1).
     - The token is the one current when the request is sent. That same
       token is the `sentToken` passed to the check.
     - A request whose URL has a scheme or host other than `baseUrl`'s gets
       no token, and an `assert` fails in debug builds. When `baseUrl` is ''
       (production web), only a URL with no scheme and no host gets the token
       (ledger R1-3).
     - One pure predicate, `ApiClient.isOwnApiUrl(Uri)`, decides both the
       assert and the token removal, so a test can check the release-mode
       behaviour directly (ledger R2-5).
  2. `authorization() → ({Map<String, String> headers, String? token})` and
     `checkResponse(int statusCode, Map<String, String> headers, String?
     sentToken)`, per Decision 3. `_checkSessionEnded` becomes a call to
     `checkResponse`.
  3. `TripFileUploadResponse` gains `headers`. The io version takes them from
     the `http.Response`; the web version copies `Response.headers` into a
     lower-cased map.
  4. `ApiImage(ApiClient api, String url)` per Decision 4.
     - The URL is the absolute URL the widgets build today, `baseUrl` plus
       the path; `getRaw` is called with the path.
     - Equality and `hashCode` use the URL.
     - A non-2xx response throws, so the completer reports an error.
  5. `ProjectNotifier.photoImage(String url) → ImageProvider` returns
     `ApiImage(api, url)`. `SharedProjectNotifier` overrides it to return
     `NetworkImage(url)`.
  6. `ProjectNotifier.photoBytes(String url) → Future<Uint8List>`, for the
     map marker's own gated, cached loader (U4).
     - `ProjectNotifier` fetches through `api.getRaw` and throws on a
       non-2xx.
     - `SharedProjectNotifier` overrides it with a plain `http.get` that
       sends no `Authorization` header, as the marker does today.
- **Acceptance:**
  - `api_client_send_test.dart` covers each of these:
    - `send` attaches the current token and replaces a caller's
      `Authorization` header;
    - `send` returns non-2xx responses without throwing;
    - a session-ended 401 fires `onSessionEnded` once;
    - a plain 401, a 404, and a 401 on an older token do not fire it;
    - `isOwnApiUrl` is false for a URL outside `baseUrl`, including an
      absolute `https://other.host/…` URL and a `//other.host/…` URL when
      `baseUrl` is ''. It is true for `$baseUrl/api/…`. `send` to a foreign
      URL throws `AssertionError` under test (ledger R2-5);
    - without a `timeout`, a slow response still completes (no default
      timeout);
    - `checkResponse` behaves the same as the built-in check.
  - `api_image_test.dart` covers each of these:
    - the provider loads bytes through a `MockClient`, with the
      `Authorization` header sent;
    - a session-ended 401 fires `onSessionEnded`;
    - a 404 reaches an `Image`'s `errorBuilder`;
    - two providers with the same URL are equal.
  - A notifier test shows that `ProjectNotifier.photoBytes` sends the token
    and that a session-ended 401 on it fires `onSessionEnded`. It also shows
    that `SharedProjectNotifier.photoBytes` and `photoImage` send no
    `Authorization` header while `api` holds a token.
  - The existing uploader tests pass.
  - `flutter analyze` is clean, and `flutter test` passes in the container.
- **Out of scope:** migrating any call site; removing the getters; renaming
  `tokenForUpload`.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed (X3); `ApiImage` cannot
  report errors to `errorBuilder` the way `NetworkImage` does; or the web
  uploader cannot read the response headers.
- **Depends on:** —

### Wave 2

U2, U3 and U4 share no file.

#### U2 — Uploads and direct requests in projects/

- **Goal:** route every upload and hand-built request under `projects/`
  through `ApiClient`.
- **Scope:**
  - in `flutter_client/lib/src/projects/`: `projects_notifier.dart`,
    `projects_service.dart`, `project_journal_crud_mixin.dart`,
    `project_memory_crud_mixin.dart`, `project_people_crud_mixin.dart`,
    `sync_import_notifier.dart` and `gpx_import_dialog.dart`;
  - their tests under `flutter_client/test/projects/`, plus new ones there.
- **Context:**
  - Plan Decisions 2 and 3, and U1's `send`, `authorization` and
    `checkResponse`.
  - Follow `gpx_import_dialog.dart` with its test
    `test/projects/gpx_import_dialog_test.dart`, which is the existing
    injectable multipart example.
- **Do:**
  1. In `_uploadFile`, use `api.authorization()` for the headers, then
     `api.checkResponse(...)` on the uploader's response. Status handling is
     otherwise unchanged.
  2. The multipart sites build their `MultipartRequest` without an
     `Authorization` header and call `api.send(request)`. Each keeps its own
     handling of the status and body.
     - `projects_service.importFile` is migrated, not removed.
  3. `sync_import_notifier._uploadPhotoFromUrl` goes through `api.send`. It
     keeps discarding the result, except that a session end now fires.
  4. `gpx_import_dialog` drops its own `http.Client` and sends through
     `api.send`. Its tests inject an `ApiClient(httpClient: MockClient)`.
- **Acceptance:**
  - For each migrated site, a test shows that a session-ended 401 fires
    `onSessionEnded` and that its existing non-2xx handling is unchanged:
    - the journal, memory and people uploads;
    - the memory photo replace;
    - the trip import (fake uploader returning the header);
    - the GPX import;
    - the sync photo upload.
  - The existing tests in `test/projects/` pass.
  - `grep -n "MultipartRequest\|tokenForUpload\|Bearer " ` over the files in
    Scope shows no token handling left.
- **Out of scope:** image widgets; anything under `photos/`; removing
  `ProjectNotifier.apiToken` or `photoAuthHeaders` (U5).
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed (X3), or a site's error
  handling depends on the request reaching the server without the token.
- **Depends on:** U1.

#### U3 — photos/: Immich requests, thumbnail hashes, album and upgrade images

- **Goal:** route every authenticated request and image under `photos/`
  through `ApiClient`.
- **Scope:**
  - in `flutter_client/lib/src/photos/`: `immich_source.dart`,
    `photo_upgrade_screen.dart`, `album_upgrade_service.dart`,
    `album_upgrade_widgets.dart` and `album_upgrade_screen.dart`;
  - their tests under `flutter_client/test/photos/`.
- **Context:**
  - Plan Decisions 2, 4 and 5.
  - U1's `send`, `ApiImage` and `ProjectNotifier.photoImage`.
  - Follow `immich_source.dart`'s test, `test/photos/immich_source_test.dart`.
- **Do:**
  1. `fetchImmichCandidatesForDay` and `downloadImmichCandidate` take an
     `ApiClient` instead of `authHeaders` and an `httpClient`, and send
     through `api.send`.
  2. The two thumbnail-hash GETs in `photo_upgrade_screen.dart` use
     `api.getRaw`. A non-2xx still returns null.
  3. The `Image.network(..., headers:)` sites use
     `Image(image: notifier.photoImage(url), …)` or `ApiImage`. Each keeps
     its `errorBuilder`, size and fit.
  4. Remove `AlbumUpgradeService.authHeaders`.
- **Acceptance:**
  - Immich search and download each have a session-ended-401 test.
  - A widget test shows an upgrade image fetched through a `MockClient`
    `ApiClient`.
  - The existing tests in `test/photos/` pass.
  - No `headers:` and no `http.get` remain in Scope.
- **Out of scope:** `projects/` files; the server's Immich proxy.
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed (X3).
- **Depends on:** U1.

#### U4 — projects/ image widgets and the map marker thumbnail

- **Goal:** load every authenticated image under `projects/` through
  `photoImage` or `ApiImage`.
- **Scope:**
  - in `flutter_client/lib/src/projects/`: `journal_detail_modal.dart`,
    `memory_detail_modal.dart`, `journal_dialog.dart`, `memory_dialog.dart`,
    `social_share_dialog.dart`, `people_screen.dart` and `map_panel.dart`;
  - their tests, plus `test/share/social_share_modal_test.dart`.
- **Context:**
  - Plan Decisions 4 and 5, and U1's `photoImage`.
  - Follow `projects/social_share_dialog.dart`'s `_PhotoChip`, which already
    takes its headers from the notifier and has a test.
- **Do:**
  1. Every `Image.network(..., headers:)` and the people `NetworkImage`
     become providers from `notifier.photoImage(url)`. Widgets that took an
     `authHeaders` map take an `ImageProvider Function(String url)` or the
     notifier instead.
     - Each widget keeps its `errorBuilder`, size and fit.
     - Sites without an `errorBuilder` keep none.
  2. `_MarkerThumbImage` keeps its `ConcurrencyGate`, `BoundedByteCache`,
     disk `photoThumbCache`, `cacheWidth` bound, camera-icon fallback and
     `ValueKey` (map_panel.dart's doc comment says why: plain per-marker
     images crashed the production API). Only its byte fetch changes: it
     calls U1's `notifier.photoBytes(url)` instead of `http.get` with
     headers. The shared view's override sends no token (ledger R1-2).
  3. `journal_dialog` and `memory_dialog` stop building the Bearer header
     from `apiToken`.
- **Acceptance:**
  - A widget test for the memory detail viewer and one for the map marker
    thumbnail show each image fetched with the token through a `MockClient`,
    and a session-ended 401 firing `onSessionEnded`.
  - A shared-view test shows `SharedProjectNotifier` images requested with no
    `Authorization` header, **map marker thumbnails included** (ledger R1-2).
  - A marker-thumbnail test with more than 8 markers and a gated `MockClient`
    shows at most 8 fetches in flight, and a rebuild makes no new fetches
    (ledger R1-2).
  - The existing tests in `test/projects/` and `test/share/` pass.
- **Out of scope:** `photos/`; the upload mixins (U2); removing the notifier
  getters (U5).
- **Latitude:** local design.
- **Escalate if:** a file outside Scope is needed (X3), or a widget's image
  cache behaviour changes visibly, for example a flicker on rebuild because a
  new provider instance is not equal to the previous one.
- **Depends on:** U1.

### Wave 3

#### U5 — Remove the token getters; guard test

- **Goal:** make a bypass impossible to add unnoticed.
- **Scope:**
  - `flutter_client/lib/src/api/client.dart` (rename `tokenForUpload` to
    `rawSessionToken`);
  - `flutter_client/lib/src/auth/auth_notifier.dart` (the rename);
  - `flutter_client/lib/src/projects/project_notifier.dart` (remove
    `apiToken` and `photoAuthHeaders`);
  - `flutter_client/lib/src/shared/shared_project_screen.dart` (remove the
    `photoAuthHeaders` override);
  - any test that references the removed names;
  - new `flutter_client/test/api/token_stays_in_api_client_test.dart`.
- **Context:** plan Decision 6. Follow an existing source-scanning test under
  `flutter_client/test/` (search for `Directory('lib')`).
- **Do:**
  1. Make the rename and the removals.
  2. Add the guard test per Decision 6. Its message names the file and line.
- **Acceptance:**
  - The guard test passes. It fails on each of these planted lines, one at a
    time, and each plant is reverted after the check (ledger R1-3):
    - `Image.network(url, headers: {'Authorization': 'Bearer x'})`;
    - `Image.network(url, headers: api.authorization().headers)`;
    - an `http.get(Uri.parse(url))` in a file that is not allow-listed;
    - `widget.apiClient.rawSessionToken` in a file that is not allow-listed
      (ledger R2-1).
  - `flutter analyze` is clean, and the full `flutter test` passes.
- **Out of scope:** any behaviour change.
- **Latitude:** none.
- **Escalate if:** something outside Scope still reads a removed name (X3).
- **Depends on:** U2, U3, U4.

## Definition of done

- After a password reset or change on another device, each of the following
  signs this device out the same way an ordinary API request does:
  - an upload (journal, memory, person, trip import, GPX import, sync);
  - an Immich search or download;
  - an authenticated image (memory, journal or people thumbnails and full
    views, upgrade screens, map markers).
- The public share view sends no `Authorization` header for its photos.
- No file under `flutter_client/lib/` outside `lib/src/api/` builds a Bearer
  header or reads the token for a request, and a test enforces it.
- `flutter analyze` is clean and `flutter test` passes; CI is green.
