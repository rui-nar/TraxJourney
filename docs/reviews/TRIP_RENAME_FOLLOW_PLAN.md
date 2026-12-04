# Review ledger — Trip screen follows a rename (#679)

Subject: docs/plans/TRIP_RENAME_FOLLOW_PLAN.md
Envelope: plan §Review envelope (REVIEW.md defaults)

## Round 1 — 2026-12-04, reviewed at c947c158 (plan uncommitted)

### R1-1 — Leaving settings while the rename request is in flight still strands the trip screen on the old name
- Trigger: owner on a slow connection taps Save, then Back before the PUT answers → settings pops with null, the rename lands, AppScreen never replaces its URL → #679's 404s
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: #679's 404 is reported again after this ships, or a test shows settings can close while a rename is in flight
- Guard: —
- Override: user: Fix now — reproduces #679 itself; small, local fix
- Outcome: fixed in plan (D2 reworked: notifier records the rename, AppScreen awaits renameInFlight after settings closes; U2, U3 test)

### R1-2 — didUpdateWidget treats every same-owner URL name change as a rename
- Trigger: (a) owner renames with a video rendering, presses browser Back → job retargeted to the dead name, card stuck "Rendering"; (b) companion reloads a stale shared URL → recovery go() → last-opened overwritten with the stale ref
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Guard (D9)
- Revisit when: —
- Guard: in AppScreen.didUpdateWidget, log old name, new name and notifier ref name when the name changes but notifier.ref?.name != widget.projectName
- Override: —
- Outcome: guard added (558ef01f)

### R1-3 — Notifier polls that captured the pre-rename ref stop silently
- Trigger: owner with degraded routes renames and keeps working → degraded-route check returns early every tick, banner never appears; an in-flight segment/activity poll stops the same way
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: log the early return in _checkDegradedRouteUpgrade and the poll loop (project_notifier.dart:2708, :3253) when the refs share an owner but differ by name
- Override: —
- Outcome: guard added (d53a68d7, 6a606f56)

### R1-4 — D5's renamed-with-nothing-under-it branch has no reachable path
- Trigger: theoretical — settings is only pushed from AppScreen; a cold start on its URL refuses the rename
- Scores: trigger=theoretical, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: user: drop D5 from the plan — build only what a user can reach
- Outcome: fixed in plan (D5 branch and its test removed)

## Round 2 — 2026-12-04, reviewed at c947c158 (plan uncommitted, after round-1 fixes)

Envelope question raised: D5's guards are client `debugPrint` lines with no path to the server — do they count as Guards? Answer: keep them; they are device-only and only help when reproducing on a device (owner approved with the round-2 overrides; option (a) assumed as proposed).

### R2-1 — A rename answering after the notifier moved to another trip overwrites its ref
- Trigger: owner taps Save on a rename, leaves settings, opens trip B before the PUT answers → `this.ref` becomes renamed trip A over B's data; later saveDayMeta/saveLanguages/saveSyncMeta write B's settings into trip A; the rename record is written after B's load() cleared it
- Scores: trigger=plausible, impact=data-loss, detect=silent, later=cheap, fix=S/shared, confidence=verified (triager)
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (D2b; U2 steps 1, 4)

### R2-2 — Browser Back never completes the push future, so the helper never takes the rename
- Trigger: owner on web taps Save on a rename, presses browser Back before the PUT answers → `await context.push` never returns, URL stays on the old name, #679's 404s
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=inferred (go_router 18.0.1 read; lock pins 18.1.5)
- Decision: Defer (D10)
- Revisit when: #679's 404 reported again on web after browser Back during a rename
- Guard: —
- Override: user: Fix now — the plan claims browser Back; one mechanism fixes R1-1, R2-2 and R2-3
- Outcome: fixed in plan (D2 reworked: AppScreen follows the recorded rename whenever its route is current; U3 R2-2 test)

### R2-3 — After awaiting renameInFlight AppScreen may not be on top; replace swaps the wrong page
- Trigger: owner leaves settings mid-rename, opens Stats/import/settings before the PUT answers → replace swaps that page for a second AppScreen; Back lands on the old-name screen, 404s
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: R2-2 is overridden and the helper reworked, or a report of a duplicate trip screen after a rename
- Guard: —
- Override: user: Fix now — same mechanism as R2-2
- Outcome: fixed in plan (D2: acts only while AppScreen's route is current; U3 R2-3 test)

## Round 3 — 2026-12-04, reviewed at c947c158 (plan uncommitted, after round-2 fixes)

### R3-1 — A load() of the old name while the rename record is pending clears it and points the notifier at the dead name
- Trigger: owner leaves settings mid-rename, opens the auto-sync dialog (or toggles to view mode and back); the PUT answers; closing the dialog (or the remount) runs load(old name) → record cleared, ref back to the old name → "Project not found" on an own trip, URL stays old
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/shared, confidence=verified
- Decision: Defer (D10)
- Revisit when: "Project not found" on an own trip reported after a rename made while the sync/GPX dialog was open or during a manage/view toggle
- Guard: —
- Override: —
- Outcome: deferred (owner approved)

## Unit review U2, round 1 — 2026-12-04, reviewed at d53a68d7 (DELIVERY.md §5 point 3)

### U2R1-1 — A second rename before the trip screen follows the first overwrites the record's `from`
- Trigger: owner saves rename Trip→Alps, leaves settings before the PUT answers, reopens settings, the first PUT answers while settings is on top, renames again to Beta → record becomes Alps→Beta; AppScreen (URL Trip) never takes it, every request 404s
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: #679's 404 reported again after two renames in a row, or U3's tests show the screen staying on the first name after a second rename
- Guard: —
- Override: user: Fix now — same family as R1-1/R2-2/R2-3; small fix in the same function
- Outcome: fixed (6a606f56)

### U2R1-2 — The R1-3 guard line reports "trip renamed" for an ordinary switch between two own trips
- Trigger: owner refreshes an activity in own trip A, opens own trip B before the poll resolves → log says "trip renamed from A to B" though nothing was renamed
- Scores: trigger=concrete, impact=maintainability, detect=logged, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (6a606f56)

## Integrated diff review, round 1 — 2026-12-04, reviewed at 558ef01f

### I1-1 — A dialog or page opened while the rename is in flight keeps the old name for its whole life
- Trigger: owner saves a rename, leaves settings before the PUT answers, opens Create video (or Stats), the PUT answers, taps Create (or changes a tag) → request to the old name 404s; closing the dialog/page lets the screen follow and a retry works
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: a 404 from the video dialog or Stats page after a rename on a slow connection is reported, or #679's 404 is reported again from any screen opened while the rename was in flight
- Guard: —
- Override: —
- Outcome: deferred (owner approved)

## Delivery

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Status cards can follow a trip to its new name (`retarget`) | Opus (user override; route was Sonnet) | — | 1 | — | yes | — |
| U2 | Notifier records the rename and refuses a stale one | Opus | S5 | 2 | — | no (second pass for U2R1-1, U2R1-2) | R1-3, R2-1, U2R1-1, U2R1-2 |
| U3 | Trip screen follows the recorded rename | Opus (user override) | — | 1 | — | yes | R1-1, R1-2, R2-2, R2-3, I1-1 |

Checks at 558ef01f: `flutter analyze` clean; `flutter test` 2922 passed.
