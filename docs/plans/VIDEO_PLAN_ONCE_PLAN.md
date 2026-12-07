# Create video dialog: plan once, consent at Preview and Create

## Problem

In the "Create video" dialog, three controls empty the dialog and show a spinner each time
they are used: **Selection only**, the Overview **Frame** choice, and **Show the rest of the
trip, faded**. The dialog collapses, re-expands and loses its scroll position. The owner
reported it on 2026-12-07 and asked why options that only prepare a request need the server
at all.

They don't. Each of the three calls `POST /video/plan` again and the dialog draws only a
spinner while it waits. Two of those calls return nothing new, and the third returns figures
that could have come with the first call.

## Current state

- **Plan endpoint** (`api/video.py:625`, `plan_video`): answers for one scope, the request's
  `days` or the full trip. Its docstring states that only `days` changes the answer and that
  the overview options "ask for the consent they need… and change nothing else here".
- **What the answer holds:**
  - account and server facts, the same for every option: `available`, `quota`,
    `resolutions`, `formats`, `overview_options`;
  - scope figures, which depend only on `days` and the consent geometry: `legs`,
    `clip_counts`, `days`, `real_time_lengths`, `skipped`.
- **Consent at plan time:** on an encrypted trip the plan answers 409 `consent_required`
  while a video can be made (`_consent(..., require=makeable)`). So opening the dialog asks
  consent for the whole trip before any choice is made, and each scope or overview change
  asks again for what it adds.
- **Consent at Create and Preview:** `POST /video` and `POST /video/preview` run the same
  `_consent` and answer the same 409. The client already handles both
  (`_ConsentFor.submit`, `_ConsentFor.preview` in
  `flutter_client/lib/src/projects/video_job_notifier.dart`).
- **A plan without geometry already exists:** while no video can be made, an encrypted trip
  gets a 200 with `legs: 0`, zero clip counts and `days: 0`. The dialog hides the clip
  counts and turns Real-time off with "make a preview first"
  (`video_config_dialog.dart:300`, `:629`).
- **Client:** `setSelectionOnly`, `setOverviewFramingTrip` and `setOverviewFaded` call
  `_loadPlan(scopeSwitch: true)` (`video_job_notifier.dart:587-617`), which sets
  `VideoRequestPhase.loading`. The dialog's `_body` draws a lone spinner for `loading`
  (`video_config_dialog.dart:189`). Declining a switch's consent restores a snapshot
  (`_beforeScopeSwitch`); declining the open-time consent while a selection exists leads to
  `VideoRequestPhase.fullTripDeclined`.
- **Selection day count:** `day_axis(legs, days)` returns the selected days themselves
  (`src/video/timeline.py:342`), so a selection's day count never depends on geometry.
- **Dates are plaintext** on encrypted trips (`item_days`, `src/video/legs.py:271`).

## Decisions

| # | Decision | Reason | Rules out |
|---|---|---|---|
| D1 | **One plan request when the dialog opens, answering both scopes.** The request gains `selection_days` (the days the trip view had selected, when there are any). The response keeps its top-level figures for the full trip and gains `selection`, the same figures for those days. Switching Full trip / Selection only reads the other set locally. | The selection is fixed when the dialog opens, so both answers are known then. | Re-planning per switch; porting the leg builder and clip grouping to Dart, which would be a second copy of what the renderer uses. |
| D2 | **Frame and "faded" are local toggles.** They send nothing until Preview or Create. **The client never sends `overview_framing`, `overview_context` or `trip_bounds` to the plan**, on any server (review R1-3). The server's rule that they need `days` is unchanged, so they are refused beside `selection_days` as they are without `days` today. | The plan's answer does not depend on them. | Keeping the re-plan as a consent probe; a second rule for overview options beside `selection_days`. |
| D3 | **The plan never asks for consent** (owner, 2026-12-07: "defer fully"). `POST /video/plan` no longer answers 409. Consent is asked at Preview and at Create, by their existing 409, for exactly the scope and options chosen. This replaces VIDEO_OVERVIEW_FRAMING_PLAN D9's "a change that widens consent re-plans" and the open-time consent of TRIP_VIDEO_PLAN. | Consent is asked once, for what will be sent, not for a scope the user may not want. Nothing is sent earlier than before. | Asking at open; asking when an option is flipped. |
| D4 | **A scope whose encrypted activities are not all covered by the request's geometry is "pending":** `legs: 0`, zero `clip_counts`, empty `skipped`, as the unmakeable plan answers today. Its **day count is still given**, from dates alone: the selected days for a selection; for the full trip, every calendar day from the first to the last date among the legs that can be built and the `item_days` of the encrypted activities still without geometry. | Real-time stays usable before any consent. The estimate is exact whenever a video can be made: it differs only if an encrypted activity has no geometry at all, and then the consent step fails anyway. | Real-time disabled until the first Preview; a client-side day count. |
| D5 | **A selection that cannot be made is reported in the answer, not as a 422:** `selection.error` holds `{code, message}` with `days_outside_trip` (plus `days`) or `nothing_to_animate`. The dialog shows the message under the scope when Selection only is chosen, and Create and Preview are off. A full trip that cannot be animated stays a 422, as today. | The full trip's answer must not be lost because the selection is empty. | Failing the whole plan; disabling the Selection only button with no reason shown. |
| D6 | **Once a plan is loaded, the dialog never replaces its options with a lone spinner** (review R1-4). While consent is asked, tracks are decrypted, the plan is fetched again or the video is being created, the options stay where they are, disabled, with one inline progress line above the buttons ("Decrypting tracks on this device: 3 of 12", or a small spinner). The scroll position is kept. The lone spinner remains only while no plan has been loaded. Today `acceptConsent` sets `loading` and the dialog blanks; that changes. **After a preview's consent the plan is fetched again with the geometry** (as `acceptConsent` does today), so clip counts and skipped items become real; nothing is fetched after Create's, since the dialog closes. | With D3 every encrypted trip meets consent at Preview or Create, after scrolling: blanking there would move the reported problem, not remove it. | A spinner replacing the dialog at any step after the first load. |
| D7 | **Declining consent at Create returns to the options**, nothing sent, like declining at Preview. Geometry already consented to is kept for the session. | With D3, Create is where consent is first asked; closing the dialog there would throw the settings away. | Closing the dialog on decline. |
| D8 | **Capability signal, no fallback** (owner, 2026-12-07: older servers need not be addressed). The plan response gains `both_scopes: true`. Against a server without it, the client disables Selection only with "Selection only needs a newer server.", as it does without `lengthOptions`, and does nothing else: no re-plan path, and a 409 from that server's plan is shown as a plan error. | One condition in `canSelectOnly` stops the dialog showing full-trip figures for a selection. | A fallback re-plan flow for older servers; version negotiation. |
| D9 | **Removed from the client:** `_beforeScopeSwitch` and `_snapshot`, `_ConsentFor.scope` and `_ConsentFor.plan`, `VideoRequestPhase.fullTripDeclined` and its notice. | D3 makes them unreachable on a current server, and older servers are not addressed (D8). | Carrying dead paths. |

## Review envelope

REVIEW.md defaults and the trip-video envelopes (TRIP_VIDEO_PLAN, VIDEO_PREVIEW_PLAN,
VIDEO_LENGTH_OPTIONS_PLAN, VIDEO_OVERVIEW_FRAMING_PLAN, including E6's consented-geometry
exception) apply. New points:

- **`selection_days` is untrusted input** (E2), bounded like `days` (`MAX_DAYS`).
- **Plan cost:** one plan request now builds up to two timelines. Bounded by what two plan
  calls cost today; no new limit.
- **E6:** the plan sends and stores nothing new. The day count of D4 reads only plaintext
  dates. No geometry, box or coordinate reaches the server earlier than today.
- **The pending day count is an estimate** (D4). A real-time length shown before consent
  that differs from the rendered one, on a trip with an encrypted activity that has no
  geometry, is not a defect: `POST /video` computes the real length.
- **A selection of more than `MAX_DAYS` (1000) days is outside the envelope** (owner,
  2026-12-07): the opening plan is then a 422 and no video can be made until the map
  selection is cleared.
- **A new client against a server without `both_scopes` is outside the envelope** (owner,
  2026-12-07, after round 2): the server is deployed before a store build that needs it.
  The only handling is D8's disabled Selection only.
- **Older clients (E5)** keep working but are asked consent at Create or Preview instead of
  at open; see Boundaries crossed. That change of moment is intended.

## Boundaries crossed

- **API request (additive):** `VideoPlanRequest` gains optional `selection_days`. Sent
  together with `days` it is a 422.
- **API response (additive):** `VideoPlanOut` gains `both_scopes: true` and `selection`
  (null without `selection_days`).
- **API behaviour (changed for every client):** `POST /video/plan` no longer answers 409
  `consent_required`. An encrypted trip without geometry gets a 200 with a pending scope
  (D4). `days` in a pending answer is now the D4 count instead of 0.
  - Installed older clients handle this already: it is the answer they get today when no
    video can be made, and their Create and Preview handle the 409 that follows. They show
    no clip counts until a preview's consent, and declining consent at Create closes their
    dialog.
  - Older clients that send `days` still get the top-level answer for those days.
- **`POST /video` and `POST /video/preview`:** unchanged.
- **Stored data, schema, job files, exports:** none.
- **No deployment change, no Upgrade-Note.**

## Conventions

1. **The wire contract** both units build against:
   - Request: `selection_days: ["YYYY-MM-DD", …]`, 1 to `MAX_DAYS` entries, duplicates
     collapse. Never sent with `days`, `overview_framing`, `overview_context` or
     `trip_bounds`: the server answers 422 to any of those combinations.
   - Response: `both_scopes: true`; `selection: null | {legs, clip_counts, days,
     real_time_lengths, skipped, error}` with the top-level fields' types; `error: null |
     {code, message, days?}`. With an `error`, the figures are those of a pending scope and
     `days` is 0.
   - A pending scope is recognised by `legs == 0` with no `error`, as today.
2. **Consent data rules (E6):** no geometry, box or coordinate derived from encrypted data is
   logged, stored in a row or echoed in an error detail.
3. **Nothing is sent without consent:** the client sends geometry or `trip_bounds` only after
   `acceptConsent`, to the plan as to Preview and Create.
4. **Release notes:** commits a user would notice carry a `Release-Note:` trailer in English
   (docs/RELEASING.md).

## Open decisions

None blocking. Checked by the owner on validation (gate G1, after wave 1): the dialog on an
encrypted trip, where consent now appears at Preview or Create.

## Execution units

### Wave 1 — server and client, in parallel

**U1 — Plan answers both scopes and never asks consent (D1, D3, D4, D5, D8)**
- **Goal:** `POST /video/plan` returns the full trip's and the selection's figures in one answer, never a 409, with a day count for a scope still waiting for consent.
- **Scope:** `api/video.py`; `src/video/options.py` or `src/video/timeline.py` (one helper for D4's day count); `tests/test_video_api.py`; `tests/test_video_overview_framing.py` and `tests/test_video_preview_api.py` only where an existing test asserts a 409 from the plan.
- **Context:** `plan_video`, `_consent` (its `require` flag and the in-scope rule), `_timeline`, `_day_count`, `VideoPlanOut`, `_OptionsBody`; `item_days` and `build_legs` in `src/video/legs.py`; `day_axis` in `src/video/timeline.py`. Follow how `days` was added to the plan (VIDEO_LENGTH_OPTIONS_PLAN U5) and the existing plan tests in `tests/test_video_api.py`.
- **Do:**
  1. `VideoPlanRequest.selection_days` (Convention 1); 422 when sent with `days`. Checked in the handler, not a model validator, as `_options` explains. Overview options beside `selection_days` (no `days`) stay the 422 `_options` gives today.
  2. A scope-figures model shared by the top level and `selection`; `VideoPlanOut` gains `both_scopes` and `selection`.
  3. `plan_video` calls `_consent` with `require=False` always, once per scope, so each scope uses only the geometry in its own scope. Geometry is still validated in full (size bounds, not-encrypted and invalid-line 422s).
  4. A scope with missing geometry is pending (D4): zero figures and the D4 day count. Add the helper for the full trip's count; a selection's is its number of days.
  5. The selection's `DaysOutsideTrip` and `NothingToAnimate` become `selection.error` (D5), with today's messages. `days_outside_trip` is reported for a pending selection too, since it needs only dates. The full trip's errors stay 422.
  6. Update the docstrings of `plan_video` and `_consent`, and `VideoPlanOut.consent_required`'s description.
- **Acceptance:** `uv run python -m pytest tests/test_video_api.py tests/test_video_preview_api.py tests/test_video_overview_framing.py tests/test_video_options.py tests/test_video_timeline.py` passes, with new tests in `tests/test_video_api.py` for:
  - a plaintext trip with `selection_days`: top level equals a plan without it, `selection` equals today's plan with `days`;
  - an encrypted trip, makeable, no geometry: 200, no 409, top level pending with `days > 0`;
  - the D4 count equals the count after all geometry is sent;
  - geometry for the selection only: `selection` has real figures, top level is pending;
  - `selection.error` for days outside the trip and for nothing to animate, with the full trip's figures intact;
  - `selection_days` with `days`: 422; an older client's `days` request: top level for those days;
  - an older client's plan with `days` and overview options, with missing bounds or tracks: 200, not 409;
  - overview options with `selection_days` and no `days`: 422;
  - `POST /video` and `POST /video/preview` still answer 409 in every case they did.
  `uv run python -m pytest --collect-only -q` collects the whole suite.
- **Out of scope:** `POST /video`, `POST /video/preview`, the renderer, any client file, docs.
- **Latitude:** local design.
- **Escalate if:** X3; the D4 count cannot be made equal to the post-consent count on a trip where every encrypted activity has geometry; a pending scope would need anything read from ciphertext.
- **Depends on:** none.

**U2 — Dialog options are local; consent at Preview and Create (D1–D3, D5–D9)**
- **Goal:** No option in the dialog reloads the plan against a current server, and consent is asked only by Preview and Create.
- **Scope:** `flutter_client/lib/src/api/video_api.dart`, `flutter_client/lib/src/projects/video_job_notifier.dart`, `flutter_client/lib/src/projects/video_config_dialog.dart`; `flutter_client/test/video_job_notifier_test.dart`, `flutter_client/test/video_config_dialog_test.dart`, `flutter_client/test/video_trip_bounds_test.dart`.
- **Context:** the whole notifier and dialog; `VideoPlan.fromJson` and its `lengthOptions` / `overviewOptions` flags as the example for D8; the preview's consent path (`_previewFailed`, `_phaseBeforeConsent`, `acceptConsent`'s `_ConsentFor.preview` branch) as the example for D6 and D7. Widget-test traps: pump fixed frames while a spinner shows, swap the global `api`, keep the 360 dp phone test.
- **Do:**
  1. `video_api.dart`: a scope-figures class; `VideoPlan` holds the full trip's and `selection` (nullable), `selectionError`, and `bothScopes` (true only when the key is present and true). `fetchVideoPlan` gains `selectionDays`.
  2. Notifier, current server: every plan load sends `selectionDays` when there is a selection, and never `days`. No plan load, on any server, sends overview options or `trip_bounds` (D2): drop those parameters from `fetchVideoPlan`. Getters used by the dialog (`legs`, clip counts, `days`, real-time lengths, skipped) read the chosen scope. `setSelectionOnly`, `setOverviewFramingTrip` and `setOverviewFaded` only change state and notify; a scope with no day turns Real-time off as `_fetchPlan` does today.
  3. `canSubmit` and `canPreview` are false while Selection only is chosen and the selection has an error (D5).
  4. Consent: remove `_ConsentFor.scope`, `_beforeScopeSwitch`, `_snapshot` and `fullTripDeclined` (D9). Declining at Create restores the phase before it, keeping `_geometry` and `_tripBounds` (D7). After a preview's consent the plan refetch stays, sending all consented geometry and `selectionDays` (D6).
  5. Older server (D8): `bothScopes` joins `_lengthOptions` in `canSelectOnly`, and a plan without it turns `selectionOnly` off, as `_fetchPlan` does today without `lengthOptions`. Remove `_ConsentFor.plan`: a 409 from a plan load takes the generic plan-error path. The dialog's "needs a newer server" note shows for either missing capability.
  6. Dialog: remove the `fullTripDeclined` case; show the selection's error notice under the scope. The three controls call the notifier directly instead of through `_run`.
  7. Dialog and notifier (D6): the lone spinner only while `plan` is null. With a plan, `loading`, `consentNeeded` and `submitting` draw the options disabled (no control, Preview or Create reacts) with the inline progress line; the decrypt count uses `consentProgress` as today. The scroll position survives each of these phases. `acceptConsent` may keep using `loading`; no new phase is needed for this.
  8. Update the library doc comments of the three files.
- **Acceptance:** in the Flutter test container, `flutter analyze` is clean and `flutter test test/video_job_notifier_test.dart test/video_config_dialog_test.dart test/video_trip_bounds_test.dart test/video_selection_test.dart` passes, with new or changed tests for:
  - a current server: toggling scope, frame and faded sends no request and the phase never becomes `loading` (count the fake client's calls);
  - the dialog keeps its options on screen through each of the three toggles (no lone spinner);
  - the scope's figures switch with the toggle (clip counts, real-time length, skipped line);
  - an encrypted trip: no consent at open; Create's 409 asks, accepting creates the job; declining returns to `ready` with the settings intact and nothing sent;
  - Preview's 409 asks, and the plan is refetched with geometry and `selection_days`;
  - faded turned on after a selection-only consent: Create asks only for the remaining tracks;
  - a selection with an error: notice shown, Create and Preview disabled, Full trip still usable;
  - an older server (no `both_scopes`): Selection only is disabled with the newer-server note, and no request carries `days`;
  - no plan request carries `overview_framing`, `overview_context` or `trip_bounds`, with Overview, Selection only and faded chosen, before and after a preview's consent;
  - an encrypted trip, dialog scrolled to Preview: through the consent dialog (accepted, and declined), the decryption and the plan refetch, the options stay in the tree, disabled, and the scroll offset is unchanged; the same through Create's consent when declined; the lone spinner is found only before the first plan.
- **Out of scope:** the consent dialog's wording, the preview flow, `video_selection.dart`, any server file, docs.
- **Latitude:** local design.
- **Escalate if:** X3; a new `VideoRequestPhase` seems needed; any path would send geometry or `trip_bounds` before `acceptConsent`.
- **Depends on:** none (builds against Convention 1).

**Gate G1 (owner, on validation):** open the dialog on a plaintext trip and on an encrypted
trip with a selection; toggle the three controls; make a preview and a video.

### Wave 2 — documents

**U3 — Describe the new consent moment**
- **Goal:** The documents say that the plan never asks consent and that Preview and Create do.
- **Scope:** `docs/VIDEO.md`, `docs/ENCRYPTION.md` ("Trip videos — plaintext by consent, for one render"); a one-line "superseded by VIDEO_PLAN_ONCE_PLAN D3" note at VIDEO_OVERVIEW_FRAMING_PLAN D9 and where TRIP_VIDEO_PLAN describes the plan's 409 (its U7, "On 409 show the consent dialog").
- **Context:** the two sections as they stand; this plan's Decisions and Boundaries crossed.
- **Do:** update the request flow (who answers 409, when), the plan's new fields and the pending scope; add the two notes.
- **Acceptance:** `grep -n "video/plan" docs/VIDEO.md docs/ENCRYPTION.md` shows no statement that the plan answers 409, and both documents name `selection_days`, `both_scopes` and the pending scope.
- **Out of scope:** code, other plans' decisions.
- **Latitude:** none.
- **Escalate if:** X3; a document describes behaviour this plan does not cover.
- **Depends on:** U1, U2.

## Definition of done

- Against a current server, no control in the Create video dialog triggers a request except
  Preview, Create and the opening plan (and the background refetch after a preview's
  consent).
- Once its first plan is loaded, the dialog never replaces its options with a spinner or
  loses its scroll position: not for the three controls, not for consent, decryption, the
  plan refetch or creating the video.
- On an encrypted trip, opening the dialog asks nothing; Preview and Create ask consent for
  exactly what the chosen settings send; declining either returns to the options.
- Real-time can be chosen on an encrypted trip before any consent.
- `POST /video/plan` never answers 409; `POST /video` and `POST /video/preview` answer it as
  before.
- A client built before this change still makes a video and a preview of a plaintext and of
  an encrypted trip.
- Against a server without `both_scopes`, the new client offers no Selection only.
- Server and Flutter test suites pass; docs/VIDEO.md and docs/ENCRYPTION.md match the
  behaviour.
