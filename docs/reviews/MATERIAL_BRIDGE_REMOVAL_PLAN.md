# Review ledger — Drop the Material compatibility bridge (#674)

Subject: docs/plans/MATERIAL_BRIDGE_REMOVAL_PLAN.md
Envelope: plan section `## Review envelope` (REVIEW.md defaults)

## Round 1 — 2026-12-06, reviewed at 52eb45d8

No envelope questions. No floor findings.

### R1-1 — D2's picker config leaves flex's default copy format, so the hex field shows a Dart "0xFF" prefix and copies "0xFFRRGGBB"
- Trigger: a user opens any of the four colour dialogs in trip settings → the hex field reads "0xFF" + six digits and the copy icon puts "0xFFRRGGBB" on the clipboard, in an app that stores and shows "#RRGGBB".
- Scores: trigger=concrete, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended)

### R1-2 — The new dialog has no swatch of the colour being picked, which HueRingPicker had
- Trigger: a user drags the wheel or types a hex code → nothing in the dialog shows the resulting colour as a solid swatch; they see it only on the settings row after Select.
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended)

### R1-3 — U1's acceptance grep cannot pass inside U1's scope, because main.dart still names flutter_colorpicker in the bridge comment
- Trigger: the U1 implementer runs the acceptance grep → it prints main.dart:154 (outside U1's scope), so U1 escalates under X3 or edits U2's file.
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended)

### R1-4 — The D4 import scan ignores package:flutter/cupertino.dart, and the diagnosis files sign_in_with_apple as import-only although it renders an SDK CupertinoButton
- Trigger: a dependency upgrade or new dependency renders SDK Cupertino widgets that read the SDK CupertinoTheme or CupertinoLocalizations → without the bridge they fall back to platform brightness and default colours, and the scan stays green because it matches material.dart only.
- Scores: trigger=plausible, impact=cosmetic, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Guard (D9)
- Revisit when: —
- Guard: the import scan also covers package:flutter/cupertino.dart against its own allowlist with reasons; Diagnosis 1 corrected for sign_in_with_apple.
- Override: —
- Outcome: guard added (plan amended)

### R1-5 — The suggested Release-Note says hex entry "works again", but the plan states the breakage was never in a release
- Trigger: the owner cuts the next release → the release page tells users hex entry "works again", a regression no released version had.
- Scores: trigger=concrete, impact=cosmetic, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended)

### R1-6 — buildAppShell's doc comment keeps pointing at the test file U2 deletes
- Trigger: a maintainer reads why buildAppShell is split out → the comment sends them to test/app/material_ui_bridge_test.dart, which no longer exists.
- Scores: trigger=concrete, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended)

## Round 2 — 2026-12-06, reviewed at 322e0252 (fixes since d1a3b661)

No findings and no envelope questions. No Fix now, so the review stops here
(§6). Plan approved for delivery.

## Integrated review — round 1 — 2026-12-06, reviewed at 31164a70 (2623786e..31164a70)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
No envelope questions.

### I1-1 — The colour dialog uses flex's ColorPicker uncontrolled, so a keyboard paste moves the wheel and the applied value but leaves the hex field on the old colour
- Trigger: a user copies "#FF0000", opens a trip-settings colour dialog and presses Ctrl/Cmd+V → the wheel jumps to red and Select applies red, but the code field still shows, and is filled with, the previous colour.
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified (triager read the flex 4.0.0 path)
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (e294339d, unit F1)

## Integrated review — round 2 — 2026-12-06, reviewed at e294339d (fixes since 31164a70)

No findings and no envelope questions. The review stops here (§6).

## Delivery

Delivered 2026-12-06 on fix/674-drop-material-bridge, with the owner's approval
of the split (no stop after it), then under the owner's delegation of
2026-12-06.

| Unit | Route | Rule | Attempts | Verdict | Commit |
|---|---|---|---|---|---|
| U1 — swap the picker for flex_color_picker | Sonnet | S1–S5 pass | 1 | pass | 9b2119b6 |
| U2 — drop the bridge, guard legacy imports | Sonnet | S1–S5 pass | 1 | pass | 31164a70 |
| F1 — controlled ColorPicker (fixes I1-1) | Sonnet | S1–S5 pass | 1 | pass | e294339d |

- Escalations: none. Overrides: none.
- Checks: `flutter analyze` clean; full `flutter test` passed (2963) on the
  integrated branch; F1's paste test fails on the pre-fix code.
- The U1 commit missed its `Release-Note:` trailer; it is carried by the
  commit that records this delivery.
- Open for the owner: validation visual checks of the colour dialog, charts,
  map, and the disabled Apple button in dark mode.
