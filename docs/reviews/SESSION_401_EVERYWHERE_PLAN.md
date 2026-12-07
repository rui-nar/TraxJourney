# Review ledger — SESSION_401_EVERYWHERE_PLAN (#703)

Subject: docs/plans/SESSION_401_EVERYWHERE_PLAN.md, then the feature branch feat/703-session-401-everywhere.

## Round 1 — 2026-12-07, reviewed at 8d9a5955 (plan)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.

Envelope question: should no share-view request carry a token, or only share photos? Orchestrator default, owner to confirm: only share photos, as today. The share view's JSON calls already carry a signed-in viewer's token, which is pre-existing and outside this plan (D1).

Floor flag (D4): R1-3's empty-`baseUrl` part is an F1 sub-case with a theoretical trigger. Production web uses baseUrl '' and every caller builds `${baseUrl}/api/...`, so `send()` to an external host would carry the token. It is guarded, not fixed.

### R1-1 — ApiClient.send gives every upload a new 60 s timeout, against Decision 7
- Trigger: a user on a slow uplink adds a multi-MB photo → the upload takes over 60 s → send() throws TimeoutException and the upload is reported failed while the server may still store it, so a retry duplicates it
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6). `send` takes `Duration? timeout`, where null means none, as today; api_client_send_test covers it
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in the plan)

### R1-2 — U4 offers two ways to load the map marker thumbnail and neither meets the plan
- Trigger: the implementer swaps to `photoImage` → per-marker requests lose ConcurrencyGate(8), BoundedByteCache, the disk cache and cacheWidth (the cause of past production API crashes); or uses `api.getRaw` → a signed-in viewer's token goes out on share thumbnail requests
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: U4 acceptance gains two tests. The shared-view test also renders map marker thumbnails and asserts no Authorization header on their requests. A marker test with more than 8 markers and a gated MockClient asserts at most 8 fetches in flight, and a rebuild makes no new fetches
- Override: —
- Outcome: guard added (in the plan, U4)

### R1-3 — The guard test misses the token exits the plan adds and cannot tell "our API" by text
- Trigger: a developer writes `Image.network(url, headers: api.authorization().headers)` → the guard test passes and the request skips the session check
- Scores: trigger=plausible, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9; the empty-baseUrl part is D4)
- Revisit when: —
- Guard:
  - the guard test checks the renamed `token` and `.authorization(` against an explicit allow-list;
  - `http.get` and `http.post` are allow-listed per file with a reason;
  - U5 plants `api.authorization().headers` to prove the test fails;
  - `send()` asserts that the URL has `baseUrl`'s scheme and host, also when baseUrl is '', and a test covers it
- Override: —
- Outcome: guard added (in the plan, U1 and U5; the renamed getter is `rawSessionToken`, per R2-1)

### R1-4 — U2 and U4 run in the same wave and both own the dialog save-result tests
- Trigger: parallel implementers both edit journal_dialog_save_result_test.dart and memory_dialog_save_result_test.dart → integration conflict
- Scores: trigger=plausible, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a wave-2 unit reports it must edit those tests (X3), or integration conflicts there. Then they move to U4 and U2 is serialised after it for them
- Guard: —
- Override: —
- Outcome: open

### R1-5 — No acceptance check runs the web uploader's header copy
- Trigger: a web user imports a trip after a reset elsewhere, and the header copy is wrong → a generic 401 and the app stays signed in, with every check green
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: a web user reports staying signed in after a failed import following a reset elsewhere, or a browser test harness (`flutter test --platform chrome`) is added to CI. Then add a FetchTripFileUploader header-copy test
- Guard: —
- Override: —
- Outcome: open

## Round 2 — 2026-12-07, reviewed at b6b9e98e (round-1 fixes only)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.

### R2-1 — Renaming the getter to `token` leaves the guard unable to find token reads by text
- Trigger: a developer builds a header from `widget.apiClient.token` → the guard passes (42 unrelated `.token` reads make a `.token` rule unusable)
- Scores: trigger=plausible, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: the getter is renamed `rawSessionToken`, a name used nowhere else in lib/; the guard matches it, and U5 plants `widget.apiClient.rawSessionToken`
- Override: —
- Outcome: guard added (in the plan, Decision 6 and U5)

### R2-2 — photoBytes takes the absolute URL but getRaw takes a path
- Trigger: the implementer writes `api.getRaw(url)` → it passes with baseUrl '' but doubles the base on Android, iOS and self-hosted builds → every marker shows the fallback icon
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: the U1 or U4 diff review finds `photoBytes` passing the absolute URL to `getRaw`, or markers show the fallback with a non-empty baseUrl. Then Do 6 states the strip and the test uses a non-empty baseUrl
- Guard: —
- Override: —
- Outcome: open

### R2-3 — U1 Scope said "photoImage only" and named no notifier test file
- Trigger: the U1 implementer reaches Do 6 → X3 or drops photoBytes
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in the plan, U1 Scope)

### R2-4 — A "file and line" allow-list breaks on unrelated edits if a line means a line number
- Trigger: an import is added above an allow-listed call → the guard test fails on a change that adds no request
- Scores: trigger=plausible, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: the guard test fails after an edit that only moved an allow-listed call. Then key the allow-list on file plus call text or a marker comment
- Guard: —
- Override: —
- Outcome: open

### R2-5 — Under test the assert fires before the token strip can be observed
- Trigger: every U1 implementer writes the "foreign URL gets no token" test → the assert fires first, so the release-mode strip goes untested
- Scores: trigger=concrete, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (in the plan, U1: `isOwnApiUrl` predicate tested directly, plus an expected AssertionError)

## Round 3 — 2026-12-07, reviewed at 53ce646a (round-2 fixes only)

No findings.

## Integrated round 1 — 2026-12-07, reviewed at bda04371 (feature diff vs origin/main 89e695fa)

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.

Envelope question: Decision 4 gives images getRaw's 60 s timeout, while Decision 7 says non-session errors behave as today. Which governs for full-resolution photos? Orchestrator default, owner to confirm: Decision 7 (consistent with R1-1). The finding still falls to D10 on its scores; the owner may override it to Fix now.

### I1-1 — Full-resolution photos now fail after 60 s where Image.network had no timeout
- Trigger: a signed-in user on a slow link on Android or iOS opens a full-screen photo that takes more than 60 s to download → getRaw times out, the viewer stays blank, and a reopen restarts from zero
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a user reports a full-screen photo that never loads on a slow or roaming link, or a TimeoutException from fetchApiBytes/ApiImage shows in client logs, or the owner overrides under Decision 7. Then getRaw takes a nullable timeout (null = none, like send), fetchApiBytes passes null, and a test is added
- Guard: —
- Override: —
- Outcome: open

## Delivery

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | ApiClient send, isOwnApiUrl, authorization/checkResponse, ApiImage, uploader headers, notifier photoImage/photoBytes | Opus | S2 | 1 | — | yes | R1-1, R1-3, R1-5, R2-2, R2-3, R2-5, I1-1 |
| U2 | Uploads and direct requests in projects/ through ApiClient | Sonnet | — | 1 | — | yes | R1-4 |
| U3 | photos/: Immich requests, thumbnail hashes, album and upgrade images | Sonnet | — | 1 | — | yes | I1-1 |
| U4 | projects/ image widgets and the map marker thumbnail | Sonnet | — | 1 | — | yes | R1-2, R1-4, I1-1 |
| U5 | Token getters removed (`rawSessionToken`), guard test | Sonnet | — | 1 | — | yes | R1-3, R2-1, R2-4 |

Notes:
- No unit failed S4 or S5, so there was no per-unit review (DELIVERY.md §5 point 3).
- R2-2 was handled inside U1: `fetchApiBytes` strips `baseUrl` before `getRaw`, and its tests use a non-empty baseUrl.
- R2-4 was handled inside U5: the raw-http allow-list is keyed on file plus line text, not a line number.
- R1-4 did not occur: neither dialog save-result test needed a behavioural edit.
- Checks on the integrated branch: `flutter analyze` (clean) and the full `flutter test`; U5's guard test was proven against four planted bypasses.
