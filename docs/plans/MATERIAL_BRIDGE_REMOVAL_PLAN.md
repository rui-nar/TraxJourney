# Drop the Material compatibility bridge — Plan for #674

## Problem

#665 (Flutter 3.50.1, PR #673) moved the client to `package:material_ui` and
wrapped the app's `MaterialApp.router` builder in `MaterialUiCompatibilityBridge`
so that widgets from packages still importing the SDK's `material.dart` see the
app's theme and Material localizations. The bridge is deprecated by design, and
#665 carries two `// ignore: deprecated_member_use` lines for it. #674 asks to
remove both once the dependencies have migrated.

Diagnosis, 2026-12-05:

1. **No dependency has migrated, and the one that matters never will.** Of the
   15 resolved packages that import `material.dart`, only `flutter_colorpicker`
   renders SDK Material widgets in a way the app uses. Its `HueRingPicker` has
   a hex `TextField` that reads the SDK `Theme` and `MaterialLocalizations`.
   Its last release is 1.1.0, from 2024-05-19.
   The rest import `material.dart` without rendering anything theme-dependent
   in the app's usage:
   - fl_chart calls `Theme.of` only in `CandlestickChart`, and the app uses
     `LineChart` and `PieChart`.
   - flutter_map renders SDK Material widgets only in its attribution widgets,
     which the app does not use.
   - The rest import it only, or use it in comments: url_launcher_web,
     google_sign_in, geolocator_web, nested, vector_map_tiles,
     vector_tile_renderer, flutter_map_animations, and the vendored
     `third_party/google_sign_in_web`.
   - `sign_in_with_apple` also imports the SDK's `cupertino.dart` and draws
     its button as an SDK `CupertinoButton`. The button's colours and text
     style are explicit. Only its disabled fill (while Apple's script loads or
     sign-in is busy) resolves against the Cupertino theme's brightness,
     which the bridge currently derives from the app theme (review R1-4).
   - `file_picker` 13 (#683) no longer imports it.
   - The latest versions on pub.dev are unchanged.
2. **The colour picker is broken today, bridge or not.** A widget test of the
   app's colour dialog under `buildAppShell` (with the bridge) fails with
   `No Material widget found. TextField widgets require a Material widget
   ancestor`. The bridge provides a legacy `Theme` and localizations but no
   legacy `Material`, and the dialog's `material_ui` `Material` is a different
   class. In debug builds the hex field is replaced by an error box. Release
   builds strip the assertion, so they draw a TextField that was never checked.
   This is on `main` and `validation` since #665, not in a release. Wrapping
   the picker in a legacy `Material` fixes it (probed). Without the bridge it
   then fails on `No MaterialLocalizations found`.
3. **A migrated replacement exists.** `flex_color_picker` 4.0.0 (2026-08-30,
   BSD-3-Clause) imports only `material_ui`, as do its dependencies
   `flex_seed_scheme` 5.0.1 and `cupertino_ui` (already in the lock). In the
   current lock it resolves with two changes: it adds `flex_color_picker` and
   `flex_seed_scheme` and removes `flutter_colorpicker`. Probed with no bridge,
   in a dark `material_ui` `MaterialApp.router`:
   - the wheel picker with an editable colour code shows a `material_ui`
     `TextField`;
   - typing `FF0000` sets the colour;
   - nothing throws.
   `LineChart`, `PieChart`, `FlutterMap` and `SignInWithAppleButton` also
   render with no bridge and no exception.

## Current state

- `flutter_client/lib/main.dart` `buildAppShell`: the builder is
  `MaterialUiCompatibilityBridge(child: SplashGate(child: VersionGate(...)))`.
  It carries a comment block and one `// ignore: deprecated_member_use`.
- `flutter_client/test/app/material_ui_bridge_test.dart`: imports the SDK
  `material.dart` with an ignore. It asserts that a legacy `Theme.of` probe
  inside the app shell sees the app's light and dark themes and the Material
  localizations.
- `flutter_client/lib/src/projects/project_settings_screen.dart`
  `_pickColor` (l. 498) shows an `AlertDialog` with a `HueRingPicker`
  (`enableAlpha: false`) and Cancel / Select actions. Four callers use it: a
  per-activity-type override colour (l. 561), and the primary (l. 938),
  secondary (l. 1013) and chart (l. 1042) track colours.
- `flutter_client/pubspec.yaml` l. 50–51: `# Color picker` /
  `flutter_colorpicker: ^1.1.0`.
- No test opens the colour dialog.

## Decisions

- **D1: Replace `flutter_colorpicker` with `flex_color_picker` ^4.0.0.** This
  removes the only real blocker, and with it the hex-field bug.
  *Ruled out:*
  - Keeping the bridge and wrapping the picker in a legacy `Material`. That
    adds a third deprecated import to our code and waits on a package that
    has not shipped in 18 months.
  - Writing our own picker. It would be more code to own when a maintained,
    migrated package exists.
  - `flutter_hsvcolor_picker`, which still imports `material.dart` (13 files).
- **D2: Same dialog, same behaviour.** `_pickColor` keeps its signature, the
  `AlertDialog`, its title and the Cancel / Select actions. Only the content
  changes, to flex's `ColorPicker` configured as:
  - `pickersEnabled: {ColorPickerType.wheel: true, ColorPickerType.primary: false, ColorPickerType.accent: false}`;
  - `enableShadesSelection: false`, `enableOpacity: false`;
  - `showColorCode: true`, `colorCodeReadOnly: false`;
  - `colorCodeHasColor: true`, so the code field is filled with the colour
    being picked and works as the live swatch `HueRingPicker`'s
    `ColorIndicator` was (review R1-2);
  - `copyPasteBehavior: ColorPickerCopyPasteBehavior(copyFormat: ColorPickerCopyFormat.numHexRRGGBB)`,
    so the field shows and copies `#RRGGBB`, the form the app stores and
    shows, instead of flex's default Dart `0xFFRRGGBB` (review R1-1).
  The wheel is a hue ring around a saturation/value square, the same layout as
  `HueRingPicker`. The hex entry stays editable, as today. Cancel still
  discards the change, and only Select applies it.
  *Ruled out:* flex's `showColorPickerDialog`. It would change the dialog's
  actions and how it is dismissed, which nobody asked for.
- **D3: Remove the bridge app-wide in the same change.** Delete it from
  `buildAppShell` along with both ignore comments, and delete
  `material_ui_bridge_test.dart`, whose subject no longer exists. Once D1 is
  in, nothing the app renders needs it (diagnosis point 3).
  *Ruled out:* narrowing the bridge to a subtree. Nothing needs it.
- **D4: Guard against it coming back silently.** Without the bridge, a future
  dependency that renders SDK Material widgets either throws in debug
  (localizations, Material ancestor) or silently falls back to Material's
  default colours and fonts. Two tests cover this:
  - **Render test.** Each third-party widget the app renders (`LineChart`,
    `PieChart`, `FlutterMap`, `SignInWithAppleButton`, and the colour dialog)
    is mounted inside `buildAppShell` in light and dark mode, with no
    exception. This catches the throwing cases.
  - **Import scan.** A test reads `.dart_tool/package_config.json` and lists
    every resolved package whose `lib/` imports `package:flutter/material.dart`,
    and separately every one that imports `package:flutter/cupertino.dart`.
    The SDK's Cupertino widgets lose the app theme without the bridge in the
    same silent way (review R1-4).
    Each list must equal its own allowlist kept in the test, which records for
    each package why it is harmless (import only, or a widget the app does not
    use, or an accepted, named effect). A new package on either list, or a
    package that leaves it, fails the test with the reason to check. This is
    shaped like `test/brand/no_legacy_brand_test.dart`'s allowlist with
    reasons.
  *Ruled out:* pinning allowlist entries to package versions. Every routine
  upgrade (#676-style) would fail the test even when nothing changed. The
  render test covers what an upgrade can break loudly.
- **D5: Check the look on validation.** The owner checks the colour dialog,
  charts, map and Apple button in light and dark on validation (issue #674's
  "Then" list). For the Apple button, that includes its disabled state, seen
  while Apple's script loads, in dark mode on a device in light mode. No golden images: the repo has none, and they would pin
  rendering details across Flutter upgrades.

## Review envelope

REVIEW.md defaults apply. This is a client-only change: one dependency
replaced, and no new service, trust boundary or concurrency.

## Boundaries crossed

- **API contract:** none.
- **Schema / stored data:** none. Colours are still stored as the same hex
  strings, written by the unchanged `_colorToHex`.
- **Export format:** none.

## Conventions

- All new code imports `package:material_ui/material_ui.dart`. After this
  change no file in `flutter_client/lib` or `flutter_client/test` imports
  `package:flutter/material.dart`, and no new `deprecated_member_use` ignore
  is added. The two `ignore_for_file` lines in `app_screen.dart` and
  `memory_detail_modal.dart` predate #665, cover other APIs and stay.
- The commit that changes the picker carries a `Release-Note:` trailer
  (docs/RELEASING.md), e.g.
  `Release-Note: The colour picker in trip settings has a new look: a colour wheel with an editable #RRGGBB code that shows the colour being picked.`
  The hex-field failure was never in a release (Diagnosis 2), so the note
  does not mention it (review R1-5).
- Flutter tests run in the `traxjourney-flutter-3.50.1-tests` container, not
  on Windows (Smart App Control). Use a working folder of your own there
  (e.g. `/work-674-u1`), not the shared `/work`.

## Open decisions

None.

## Execution units

### Wave 1

#### U1: Replace the colour picker

- **Goal:** the trip-settings colour dialog uses `flex_color_picker`'s wheel
  with an editable hex code. It works with no SDK Material ancestor, and
  `flutter_colorpicker` is gone from the dependencies.
- **Scope:**
  - `flutter_client/pubspec.yaml`
  - `flutter_client/pubspec.lock`
  - `flutter_client/lib/src/projects/project_settings_screen.dart`
  - `flutter_client/test/settings/project_settings_color_picker_test.dart` (new)
- **Context:**
  - This plan's D1, D2 and Conventions.
  - `project_settings_screen.dart` `_pickColor` and its four callers.
  - flex_color_picker 4.0.0 `ColorPicker` (`color`, `onColorChanged`,
    `pickersEnabled`, `enableShadesSelection`, `enableOpacity`,
    `showColorCode`, `colorCodeReadOnly`, `colorCodeHasColor`,
    `copyPasteBehavior` / `ColorPickerCopyFormat.numHexRRGGBB`).
  - Example to follow for the test: `test/settings/project_settings_trip_end_test.dart`
    (drives the real `ProjectSettingsScreen` with a `MockClient` `ApiClient`
    and a `ProjectNotifier`).
- **Do:**
  1. In `pubspec.yaml`, replace `flutter_colorpicker: ^1.1.0` with
     `flex_color_picker: ^4.0.0`. Keep the `# Color picker` comment. Run
     `flutter pub get`. The lock must change only by adding
     `flex_color_picker` and `flex_seed_scheme` and removing
     `flutter_colorpicker`.
  2. In `_pickColor`, replace `HueRingPicker(...)` with flex's `ColorPicker`
     configured as D2 says. `onColorChanged` writes `temp` as today. Swap the
     import. Nothing else in the dialog changes.
  3. Add `project_settings_color_picker_test.dart`. Pump the real screen in
     dark mode inside a `material_ui` `MaterialApp`, **without**
     `MaterialUiCompatibilityBridge`, then cover:
     - tapping "Primary colour" opens the dialog with no exception, and its
       hex field is a `material_ui` `TextField` showing the `#` prefix, not
       `0x`;
     - entering `FF0000` in the hex field and tapping Select updates the
       primary-colour swatch, and so the value saved;
     - the same edit followed by Cancel leaves the colour unchanged.
- **Acceptance:**
  - `flutter test test/settings/project_settings_color_picker_test.dart`
    passes in the container.
  - `flutter analyze` is clean.
  - `flutter test` (full suite) passes in the container.
  - `grep -rn flutter_colorpicker flutter_client/lib/src flutter_client/pubspec.yaml flutter_client/pubspec.lock`
    finds nothing. `lib/main.dart` still names it in the bridge comment, and
    U2 removes that (review R1-3).
- **Out of scope:** removing the bridge (U2); restyling the dialog; adding
  opacity, shade or palette pickers; changing how colours are stored.
- **Latitude:** none.
- **Escalate if:**
  - `flutter pub get` changes any other package in the lock;
  - the flex picker throws or needs a legacy `Material` or the bridge to work;
  - the dialog needs changes beyond its content;
  - a file outside Scope must change (X3).
- **Depends on:** —

### Wave 2

#### U2: Remove the bridge and guard against legacy Material widgets

- **Goal:** the app shell has no `MaterialUiCompatibilityBridge` and no
  `deprecated_member_use` ignore for it, and tests fail if a dependency the
  app renders starts needing one.
- **Scope:**
  - `flutter_client/lib/main.dart`
  - `flutter_client/test/app/material_ui_bridge_test.dart` (delete)
  - `flutter_client/test/app/third_party_widgets_test.dart` (new)
  - `flutter_client/test/app/legacy_material_imports_test.dart` (new)
- **Context:**
  - This plan's D3, D4 and the diagnosis (which packages import
    `material.dart`, and why each is harmless).
  - `main.dart` `buildAppShell` and its comment block.
  - `test/app/material_ui_bridge_test.dart`. Its `_stubApi` and its pumping
    of `buildAppShell` under a `ChangeNotifierProvider<AuthNotifier>` are the
    shape to reuse in `third_party_widgets_test.dart`.
  - Example to follow for the allowlist: `test/brand/no_legacy_brand_test.dart`
    (an allowlist that records a reason for each entry; it reads files from
    the package root, which is the working directory under `flutter test`).
- **Do:**
  1. In `buildAppShell`, make the builder
     `SplashGate(child: VersionGate(child: child ?? const SizedBox.shrink()))`.
     Delete the bridge's comment lines and the ignore. Keep the
     SplashGate / VersionGate explanation. In `buildAppShell`'s doc comment,
     replace the reference to `test/app/material_ui_bridge_test.dart` with
     `test/app/third_party_widgets_test.dart` (review R1-6).
  2. Delete `test/app/material_ui_bridge_test.dart`.
  3. Add `third_party_widgets_test.dart`. For light and dark, pump inside
     `buildAppShell` (via a `GoRouter` route, as the deleted test did):
     a `LineChart`, a `PieChart`, a `FlutterMap` with no layers, a
     `SignInWithAppleButton` both enabled and disabled (`onPressed: null`),
     and the colour dialog's content (flex `ColorPicker` configured as in D2). Assert `tester.takeException()` is
     null after each.
  4. Add `legacy_material_imports_test.dart`. Read
     `.dart_tool/package_config.json`, resolve each package's `rootUri`
     (relative to the `.dart_tool` folder) and scan `lib/**.dart` for
     `package:flutter/material.dart`, and separately for
     `package:flutter/cupertino.dart` (R1-4). Skip the SDK's own packages:
     `flutter`, `flutter_test`, `flutter_localizations`, `flutter_web_plugins`,
     `sky_engine`, plus `material_ui` and `cupertino_ui`, the design
     libraries themselves (their migration utilities import the SDK
     libraries). Assert each set equals its own allowlist of
     `package -> reason`. The failure message names each unexpected or stale
     package, the library it imports, and what to check (does the app render
     a widget from it that reads the SDK `Theme` / `CupertinoTheme`,
     localizations or `Material`?). Seed the allowlists from the diagnosis:
     - `material.dart`: fl_chart, flutter_map, flutter_map_animations,
       geolocator_web, google_sign_in, google_sign_in_web (vendored),
       leak_tracker_flutter_testing, nested, sign_in_with_apple,
       sign_in_with_apple_platform_interface, url_launcher_web,
       vector_map_tiles, vector_tile_renderer;
     - `cupertino.dart`: leak_tracker_flutter_testing (test-only),
       sign_in_with_apple. Its reason names the accepted effect: the
       `CupertinoButton`'s disabled fill follows the platform brightness, and
       D5 checks it on validation;
     - plus whatever else the scan finds in the CI-resolved set, each with a
       checked reason.
  5. Add a test asserting that no file under `lib/` or `test/` imports
     `package:flutter/material.dart` (Conventions).
- **Acceptance:**
  - `flutter analyze` is clean, and `grep -rn "MaterialUiCompatibilityBridge\|deprecated_member_use\|flutter_colorpicker\|material_ui_bridge_test" flutter_client/lib/main.dart`
    finds nothing.
  - `flutter test test/app` passes in the container.
  - `flutter test` (full suite) passes in the container.
  - Mutation check, reported, not committed: re-adding
    `flutter_colorpicker` to `pubspec.yaml` and running
    `flutter pub get` makes `legacy_material_imports_test.dart` fail and
    name it. Revert by restoring the original file contents (a copy taken
    first), never with `git checkout --`.
- **Out of scope:**
  - patching the vendored `google_sign_in_web` imports;
  - golden images;
  - changing any other widget's theming;
  - the two pre-#665 `ignore_for_file` lines.
- **Latitude:** none.
- **Escalate if:**
  - any widget in step 3 throws without the bridge;
  - the scan finds a package not in the diagnosis that does render SDK
    Material widgets the app uses;
  - `package_config.json` is missing or laid out differently under CI;
  - a file outside Scope must change (X3).
- **Depends on:** U1.

## Definition of done

- `MaterialUiCompatibilityBridge` and its two `deprecated_member_use` ignores
  are gone, and no file in `flutter_client/lib` or `flutter_client/test`
  imports `package:flutter/material.dart`.
- `flutter_colorpicker` is not in `pubspec.yaml` or `pubspec.lock`.
- The trip-settings colour dialog works in debug with no exception: wheel
  picking, hex entry, Select applies and Cancel discards. It is covered by
  `project_settings_color_picker_test.dart`.
- `third_party_widgets_test.dart` and `legacy_material_imports_test.dart` pass,
  and a dependency that starts importing `material.dart` or `cupertino.dart`
  fails the scan with a message saying what to check.
- The colour dialog's code field shows `#RRGGBB` and is filled with the
  colour being picked.
- `flutter analyze` is clean, and the full `flutter test` and CI are green.
- The owner has checked on validation that the colour dialog, charts, map and
  Apple button follow the app theme in light and dark (D5). #674 is closed.
