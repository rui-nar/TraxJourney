# Flutter 3.50.1 upgrade — Plan for #665

## Problem

On 2026-12-01 Flutter 3.50.1 reached the stable channel. CI installed whatever
stable was newest, so every PR and release build broke overnight. Run
46746002454 (dependabot PR, Flutter 3.50.1) shows the two failures:

- **android:** `Failed to apply plugin 'dev.flutter.flutter-gradle-plugin'`.
  Our Android Gradle Plugin (AGP) is 8.13.2; Flutter 3.50 needs 9.1.1 or
  later.
- **flutter:** `flutter analyze` reports 229 issues. Every one is the same
  info: `'package:flutter/material.dart' is deprecated … Use
  package:material_ui/material_ui.dart instead`. No other issue appears. The
  test step did not run, because analyze fails first.

CI is now pinned to 3.47.1 (`tests/test_ci_workflows.py` keeps every workflow
on the test container's `FLUTTER_TAG`). That keeps builds green, but the
client stays on an SDK that gets no more fixes, and every package that moves
on to 3.50 will drift out of reach. The owner chose to go to 3.50.1 directly,
not through 3.47.9 first (2026-12-03).

## Current state

| Component | Today | Where |
|---|---|---|
| Flutter SDK | 3.47.1 | `tools/flutter-test/Dockerfile` `ARG FLUTTER_TAG`; `flutter-version:` in `test.yml` (×3), `android-release.yml`, `ios-release.yml`, `docker-build.yml` |
| AGP | 8.13.2 | `flutter_client/android/settings.gradle.kts` |
| Kotlin Gradle plugin (KGP) | 2.3.20, applied as `kotlin-android` | `settings.gradle.kts`, `app/build.gradle.kts` |
| AGP 9 opt-outs | `android.builtInKotlin=false`, `android.newDsl=false` | `android/gradle.properties`, with a comment explaining why AGP 9 was out of reach |
| Gradle wrapper | 9.3.1 | `android/gradle/wrapper/gradle-wrapper.properties` (no `gradlew` script is committed; Flutter generates it) |
| JDK | 25 (CI and local); bytecode target 21 | `android/.java-version`, `app/build.gradle.kts` |
| Dart/Flutter constraints | `sdk: '>=3.0.0 <4.0.0'`, `flutter: '>=3.0.0 <4.0.0'` | `flutter_client/pubspec.yaml` |
| `material.dart` imports | 93 files in `lib/`, 141 in `test/`, 2 in `third_party/google_sign_in_web` | — |
| `cupertino.dart` imports | none | — |
| Localizations | none (`flutter_localizations` and gen-l10n are not used) | — |
| `MaterialApp.builder` | already used, for `SplashGate` | `lib/main.dart:144` |
| iOS | deployment target 13.0; no `Podfile` (Swift Package Manager) | `ios/Runner.xcodeproj` |
| Web release | `--no-web-resources-cdn`, then `tool/mirror_fallback_fonts.dart` and `tool/version_canvaskit.dart` (#601, #605); both throw when the engine's layout is not what they expect | `.github/workflows/docker-build.yml` |
| Vendored `google_sign_in_web` 1.1.3 | patch loads Google's script in `init()` (#611); its own browser test runs in the `flutter` CI job | `flutter_client/third_party/google_sign_in_web` |
| Android config tests | `tests/test_android_release_config.py` (signing, namespace, `MainActivity.kt`), `test/brand/platform_identity_test.dart` | — |

What 3.50.1 requires or changes, from Flutter's own pages (researched
2026-12-03):

- **Android minimums:** AGP 9.1.1 (Flutter warns below 9.3.1), Gradle 9.3.1
  (warns below 9.5.0), KGP 2.4.10 if a project still applies it, JDK 17. AGP 10
  is refused. Default compile, target and min SDK and NDK are unchanged from
  3.47.
  ([android-build-tool-minimum-versions](https://docs.flutter.dev/release/breaking-changes/android-build-tool-minimum-versions))
- **Built-in Kotlin:** Flutter's guide for app developers removes the
  `kotlin-android` plugin, keeps a top-level `kotlin { compilerOptions }`
  block, and sets `android.builtInKotlin=true`. Applying KGP the old way still
  works with a warning, and Flutter says that support "will be removed in a
  future version".
  ([migrate-to-built-in-kotlin](https://docs.flutter.dev/release/breaking-changes/migrate-to-built-in-kotlin/for-app-developers))
- **Plugins that blocked AGP 9 in the `gradle.properties` comment now support
  it:** `file_picker` from 12.0.0-beta.4 (we resolve 12.x), `package_info_plus`
  10.2.2 and `share_plus` 13.3.1 apply KGP only when built-in Kotlin is off.
  The resolvable versions under our current constraints include both fixes.
  Not verified from changelogs: `flutter_secure_storage` 10.3.x and
  `geolocator_android` 5.2.1.
- **material_ui:** a pub.dev package published by flutter.dev (latest
  1.12.0, already in our lock file transitively at 1.1.0). `dart fix --apply
  --code=migrate_design_widgets` rewrites the imports. A third-party package
  that still imports `material.dart` gets only a deprecation warning, but its
  `Theme.of` and localization lookups do not see a `material_ui` theme unless
  the app wraps its tree in `MaterialUiCompatibilityBridge`, from
  `MaterialApp.builder`.
  ([material-ui-and-cupertino-ui](https://docs.flutter.dev/release/breaking-changes/material-ui-and-cupertino-ui))
- **Other 3.50 breaking changes** that could touch us: soft hyphens render at
  line breaks, `SafeArea` honours `viewport-fit=cover` on web, Android release
  builds refuse engine flags, stricter checks on the launching Android
  `Intent`. None is known to affect a screen; the test suite and the val run
  are the check.
- **iOS:** Xcode 15 minimum (macos-latest has 16+). Swift Package Manager is
  the default, which we already use. Not verified: whether the app-wide iOS
  minimum moved above 13.0.
- **Web:** no renderer flag, `flutter_bootstrap.js` or CanvasKit URL change was
  found. Not read exhaustively; the val run is the check.
- **#611 upstream:** flutter/flutter#194640 was closed as a duplicate of
  #191115, which is still open (fix PR flutter/packages#13773 unmerged).
  google_sign_in_web is still 1.1.3. The vendored patch stays.

## Decisions

**D1 — Go straight to 3.50.1.** Owner decision, 2026-12-03. A stop at 3.47.9
would pick up eight patch releases with no AGP 9 or material_ui work, but every
change in this plan would still be owed afterwards.

**D2 — AGP 9.3.1 and Gradle 9.5.0, not the 9.1.1 / 9.3.1 minimums.** These
are the versions Flutter's template ships and the lowest it does not warn
about. Starting at the minimum would mean bumping again at the next stable.
Ruled out: the minimums. AGP 10 is ruled out because Flutter refuses it.

**D3 — Built-in Kotlin, with KGP removed.** Flutter's migration guide puts the
app on AGP's built-in Kotlin and drops `org.jetbrains.kotlin.android` from
`settings.gradle.kts` and `kotlin-android` from `app/build.gradle.kts`.
`android.builtInKotlin=true`. The `kotlin { compilerOptions { jvmTarget =
JVM_21 } }` block stays: the guide keeps that block, and the bytecode target is
not part of this change. Ruled out: keeping `builtInKotlin=false` and raising
KGP to 2.4.x. That builds today, but it rests on support Flutter has said it
will remove, so we would be back here at a later stable. The comment in
`gradle.properties` that explains the opt-outs is rewritten to say what is
true now.

**D4 — `android.newDsl` is tried, and kept `false` only with a recorded reason.**
The research did not settle whether Flutter 3.50's Gradle plugin works with
`android.newDsl=true`. The Android unit tries `true` first. If the Flutter
Gradle plugin or a plugin refuses it in CI, the unit sets `false`, writes the
exact error into the `gradle.properties` comment, and the delivery opens a
follow-up issue. `newDsl=false` is a supported AGP 9 setting, so this does not
block the upgrade.

**D5 — `material_ui` as a direct dependency, imports rewritten by `dart fix`.**
`material_ui: ^1.12.0` goes into `dependencies`. The imports in `lib/` and
`test/` are rewritten with `dart fix --apply --code=migrate_design_widgets`,
then any it misses by hand. Ruled out: silencing `deprecated_member_use` in
`analysis_options.yaml`. That would hide every other deprecation as well, and
the migration is mechanical. The 2 imports in
`third_party/google_sign_in_web` stay as they are: the vendored copy is kept as
close to upstream 1.1.3 as possible (#611), the analyzer already excludes
`third_party/**`, and a deprecation there is an info, not an error.

**D6 — `MaterialUiCompatibilityBridge` in `MaterialApp.builder`, around
`SplashGate`.** We use packages that still import `material.dart`: fl_chart,
flutter_colorpicker, flutter_map and file_picker's web UI. Without the bridge,
their `Theme.of` lookups find no theme and fall back to Material defaults, so
they would lose the app's colours and typography without any error. Ruled out:
waiting until each package migrates, because a regression we cannot see is the
worst kind. The bridge goes outermost in `builder`, so `SplashGate` and every
route sit inside it.

**D7 — Tighten the constraints to `sdk: ^3.14.0` and `flutter: '>=3.50.1'`.**
The code will no longer build on an older SDK (material_ui imports), so the
constraint should say so. That turns a confusing compile error on an old local
SDK into pub's clear "requires SDK version". It also clears the "no
lower-bound SDK constraint" warning pub 3.14 prints. Ruled out: leaving `>=3.0.0`.

**D8 — Upgrade packages within their current constraints, not across majors.**
`flutter pub upgrade` (no `--major-versions`) brings in package_info_plus
10.2.2, share_plus 13.3.1, geolocator 14.1.2, sqflite 2.4.6 and others. These
include the built-in-Kotlin fixes D3 needs. Major bumps (file_picker 13,
flutter_secure_storage 11, latlong2 0.10, flutter_map_animations 0.11,
cupertino_icons 2, cross_file 0.4, vector_map_tiles 10 beta) are out. Each
changes an API we call, and mixing them into a toolchain upgrade would make any
regression impossible to attribute. The delivery opens one follow-up issue
listing them. `vector_map_tiles` stays pinned at `9.0.0-beta.9` (exact pin,
deliberate).

**D9 — The vendored `google_sign_in_web` patch stays.** Upstream is unfixed
(#191115, flutter/packages#13773). The only change allowed in
`third_party/google_sign_in_web` is whatever its own `pubspec.yaml` needs to
resolve on Dart 3.14. Its browser test in the `flutter` job is the check.

**D10 — CI is the platform check; local runs cover analyze and the VM tests
only.** Release web builds, headless Chrome and, as of 2026-12-03, building
the 3.50.1 image or running `flutter analyze` on 3.50.1 have crashed Docker
Desktop's WSL engine on the dev machine (four times in one session; each crash
also corrupted the container's copied sources and pub cache). Gradle downloads
on the dev machine are broken by Avast's TLS scanning. So the Android, iOS,
web and browser checks are the CI jobs on the integrated branch, followed by a
validation release, not local builds. Units whose acceptance needs CI say so.

## Review envelope

REVIEW.md defaults apply, with these additions:

- **Build toolchain supply chain.** New trusted inputs: Flutter 3.50.1, AGP
  9.3.1 from Google's Maven repository, Gradle 9.5.0 from services.gradle.org,
  material_ui from pub.dev. Every one is pinned to an exact version. A
  floating version anywhere is a finding. A compromised upstream release is
  out of envelope. What counts as pinned (owner decision, review round 1,
  EQ1):
  - **Flutter.** The test container uses the git tag; CI uses an exact
    `flutter-version`, which `tests/test_ci_workflows.py` holds equal to the
    tag. `subosito/flutter-action@v2` floats on its major tag, like every
    action in this repo, and that convention is out of scope.
  - **Pub packages.** Pinned by `pubspec.lock`, which carries exact versions
    and hashes. A caret range in `pubspec.yaml` is not floating.
    `--enforce-lockfile` in CI is a repo-wide change, out of scope.
  - **Gradle distribution.** Pinned by version, and also by
    `distributionSha256Sum` in the wrapper properties (U2).
  - **AGP and other Maven artifacts.** Pinned by version only. Gradle
    dependency verification is out of scope.
- **Visual regressions are in scope.** The material_ui switch can change how
  a widget looks with no compile error (D6). A plausible path to a screen
  losing its theme, colours or fonts is a finding, even without a test that
  fails.
- **Installed Android builds must upgrade in place.** The APK built after this
  change must install over the current Play/sideloaded release: same
  `applicationId`, same signing key, higher `versionCode`. Anything in the AGP
  9 migration that could change one of these is a finding at F2 level. The
  release workflow checks the built APK automatically, not only through a
  person installing it (owner decision, review round 1, EQ2):
  - **`applicationId` and `versionCode`:** U1 adds this check.
  - **Signing:** the existing step rejects an unsigned or debug-signed APK,
    which are the ways the AGP 9 migration could break signing. It does not
    compare the certificate with the release key. Key identity stays with the
    owner's install-over test (owner decision, round 2, EQ3). A finding that
    needs a fingerprint check is out of envelope.

## Boundaries crossed

- **API, schema, stored data, export formats: none.** No server code changes;
  the client's requests and stored preferences are unchanged.
- **Minimum SDK to build the client** goes from any Dart 3 to Dart 3.14 /
  Flutter 3.50.1 (D7). Every place that builds the client (CI, the test
  container, the owner's machine) moves together; the owner's local Flutter
  is an owner action.
- **Android binary:** built with AGP 9 and built-in Kotlin. `applicationId`,
  signing and the `versionCode` scheme (`scripts/android_version_code.py`) do
  not change. The envelope's in-place upgrade rule covers this.
- **Web bundle:** produced by a new engine revision. `version_canvaskit.dart`
  already puts CanvasKit under the engine revision, so browsers holding the
  old engine get the new one on reload.

## Conventions

- The single version source is `ARG FLUTTER_TAG` in
  `tools/flutter-test/Dockerfile`; every `flutter-version:` matches it
  (`tests/test_ci_workflows.py`). No unit writes `3.50.1` anywhere else except
  docs and the pubspec constraint.
- No `// ignore: deprecated_member_use` and no analyzer severity changes to get
  analyze clean. If an import cannot move to material_ui, escalate.
- Comments that explain *why* a setting exists are rewritten to stay true,
  never deleted (`gradle.properties`, `Dockerfile`, workflows).
- **Local Flutter 3.50.1 runs (R1-2).** The documented test container mounts
  the *main* checkout, so a unit never runs Flutter through `/src`. Until the
  owner rebuilds the container after merge, the 3.50.1 SDK is a scratch copy
  inside the running `traxjourney-flutter-3.47.1-tests` container:
  - **SDK:** `/opt/flutter350`. If it is missing, create it with
    `git clone --depth 1 --branch 3.50.1 https://github.com/flutter/flutter.git /opt/flutter350`.
  - **Environment for every command:** `PATH=/opt/flutter350/bin:$PATH` and
    `PUB_CACHE=/root/.pub-cache-350`. The second cache keeps 3.47.1's cache
    out of it.
  - **Working directory:** each unit uses its own, `/work350/<unit>` (e.g.
    `/work350/U3`).
  - **Exact commands (R2-2).** They run in **Git Bash**. Every container path
    stays inside one quoted `bash -c` string, so MSYS never rewrites it. The
    worktree is a POSIX path (`/e/Dev/...`, not `E:/...`, which GNU tar reads
    as a remote host). These were run on the dev machine on 2026-12-04.

    ```bash
    W=/e/Dev/TraxJourney-<x>; U=U3; C=traxjourney-flutter-3.47.1-tests
    # Sources in: a fresh copy of the worktree's client
    docker exec $C bash -c "rm -rf /work350/$U && mkdir -p /work350/$U"
    tar -C "$W/flutter_client" -cf - --exclude=.dart_tool --exclude=build . \
      | docker exec -i $C bash -c "tar -xf - -C /work350/$U"
    # Run: the environment is set inside the container
    docker exec $C bash -c "export PATH=/opt/flutter350/bin:\$PATH PUB_CACHE=/root/.pub-cache-350 && cd /work350/$U && flutter pub get"
    # Changes out: after a command that changes files (pub upgrade, dart fix)
    docker exec $C bash -c "tar -cf - -C /work350/$U pubspec.yaml pubspec.lock lib test" \
      | tar -xf - -C "$W/flutter_client"
    ```

    After a copy out, `git -C $W status` must show only the expected files.
  - **One heavy command at a time** (D10).
  - **After a Docker engine crash:** delete `/work350/<unit>`, copy the
    sources in again, and run `pub get` again. A crash can corrupt both the
    copy and the pub cache. If it crashes twice on the same command, the unit
    stops and reports. Its local acceptance then moves to the `flutter` CI
    job on the integrated branch, which the orchestrator runs.

## Owner actions

- Upgrade the local Flutter SDK to 3.50.1 before working on the client after
  merge (`flutter upgrade` or the 3.50.1 tag). Older SDKs fail pub's
  constraint check (D7).
- After merge, rebuild the test container per `tools/flutter-test/README.md`
  and remove the `traxjourney-flutter-3.47.1-tests` container and the
  `flutter-3471` image. The delivering session may do this if Docker holds up.
- Cut a validation release. Check that the APK installs over the current
  release on a device, TestFlight accepts the build, and the web app on the
  val host boots and renders maps, charts and the colour picker in the app's
  theme (D6).

## Open decisions

- **`android.newDsl`** (D4): settled by CI during U2. The outcome is recorded
  in `gradle.properties` and, if `false`, a follow-up issue.

None needs the owner before delivery.

## Execution units

### Wave 1 — parallel, disjoint files

**U1 — Pin 3.50.1 everywhere, check the release artifacts, update the toolchain docs**
- Goal: every Flutter setup in CI and the test container names 3.50.1; the
  validation release builds the App Bundle too; the release APK's identity is
  checked automatically.
- Scope: `tools/flutter-test/Dockerfile`, `tools/flutter-test/README.md`,
  `.github/workflows/test.yml`, `.github/workflows/android-release.yml`,
  `.github/workflows/ios-release.yml`, `.github/workflows/docker-build.yml`,
  `tests/test_ci_workflows.py`.
- Context: `tests/test_ci_workflows.py::test_every_flutter_setup_pins_the_test_containers_flutter`
  and the comment block above it. Example to follow: the commit that pinned
  3.47.1 (`git log -S"flutter-version: 3.47.1" -- .github/workflows`). For
  the workflow steps: `android-release.yml`'s "Check the target SDK against
  Play's requirement" step (an `aapt2 dump badging` check with a `::error::`
  message), and its "Resolve build version" step for `play_release` and
  `build_number`.
- Do:
  1. `ARG FLUTTER_TAG=3.50.1`. Update the Dockerfile comment's "a container on
     3.47.1" example to 3.50.1.
  2. Every `flutter-version: 3.47.1` → `3.50.1` (6 places).
  3. README: image `flutter-3501`, container `traxjourney-flutter-3.50.1-tests`,
     every `3.47.1` and `3471` updated. Leave the "lagged real stable" history
     sentence as history. Add a short note under "Run the tests" that this
     machine's Docker engine has crashed on heavy Flutter commands, so run one
     at a time and re-sync `/work` after a crash (its files and pub cache can
     be left corrupted).
  4. `android-release.yml`, App Bundle on validation (R1-1). The "Build signed
     App Bundle" step runs on every tag, not only when `play_release` is true,
     so the validation release proves `bundleRelease` on AGP 9 before a real
     tag depends on it. A validation AAB must never be attached or uploaded
     (STORE_DISTRIBUTION_PLAN D8). The Play steps already have
     `if: steps.version.outputs.play_release == 'true'`. The attach step does
     not (R2-1): today it attaches the AAB whenever the file exists,
     which held only while the bundle was never built on validation. Change
     its AAB branch to require `play_release` too, by passing
     `PLAY_RELEASE: ${{ steps.version.outputs.play_release }}` in the step's
     `env` and testing `[ "$PLAY_RELEASE" = "true" ] && [ -f … .aab ]`. The
     APK upload stays unconditional. Update the comment in "Resolve build
     version" that says validation builds stay APK-only.
  5. `android-release.yml`, APK identity check (EQ2). Add a step after "Verify
     the APK is release-signed". It reads the built APK with `aapt2 dump
     badging` and fails with `::error::` unless the package is
     `com.traxjourney.app` and `versionCode` equals
     `steps.version.outputs.build_number`. Shape it like the target-SDK step.
  6. `tests/test_ci_workflows.py`. Add tests that:
     - the App Bundle step has no `play_release` condition;
     - the attach step's `env` maps `PLAY_RELEASE` to
       `steps.version.outputs.play_release`, and the line in its script that
       uploads the `.aab` sits inside a condition that tests `$PLAY_RELEASE`.
       A test that only checks for the `-f` file guard does not pass this
       (R2-1);
     - both Play steps keep their `play_release` `if:`;
     - the identity step exists, comes before the attach step and every Play
       step, and names `com.traxjourney.app` and
       `steps.version.outputs.build_number`.
- Acceptance: `uv run pytest tests/test_ci_workflows.py` passes. `git grep -n
  "3\.47\.1" -- .github tools` returns exactly one line: the "lagged real
  stable" history sentence in `tools/flutter-test/README.md` (R1-4).
- Out of scope: changing `channel: stable` or action versions; any other
  change to a job's steps; plan files that mention 3.47.1 (they are history).
- Latitude: none.
- Escalate if: a workflow sets Flutter up in a way the test does not see; a
  file outside Scope needs the version (X3).
- Depends on: —

**U2 — Android on AGP 9.3.1, Gradle 9.5.0 and built-in Kotlin**
- Goal: the Android project builds on Flutter 3.50.1 with AGP 9.3.1, Gradle
  9.5.0, built-in Kotlin and no KGP, with signing and identity unchanged.
- Scope: `flutter_client/android/settings.gradle.kts`,
  `flutter_client/android/app/build.gradle.kts`,
  `flutter_client/android/gradle.properties`,
  `flutter_client/android/gradle/wrapper/gradle-wrapper.properties`,
  `tests/test_android_release_config.py`, `run-android.ps1`,
  `docs/ANDROID.md`.
- Context: D2-D4, the envelope's in-place upgrade rule, Flutter's
  [built-in Kotlin guide](https://docs.flutter.dev/release/breaking-changes/migrate-to-built-in-kotlin/for-app-developers)
  and [minimum versions page](https://docs.flutter.dev/release/breaking-changes/android-build-tool-minimum-versions).
  Example: the existing `kotlin { compilerOptions }` block in
  `app/build.gradle.kts` and its comment, which already did half of this
  migration.
- Do:
  1. `settings.gradle.kts`: `com.android.application` 9.3.1; remove the
     `org.jetbrains.kotlin.android` line.
  2. `app/build.gradle.kts`: remove `id("kotlin-android")`; keep the plugin
     order comment true (Flutter's plugin still applies last); keep
     `kotlin { compilerOptions { jvmTarget = JvmTarget.JVM_21 } }` and update
     its comment. If built-in Kotlin needs a different import for
     `JvmTarget`, use the one the guide shows.
  3. `gradle.properties`: `android.builtInKotlin=true`;
     `android.newDsl=true` (D4); rewrite the comment block above them to
     describe the current state and cite #665.
  4. Wrapper: `gradle-9.5.0-all.zip`, with `distributionSha256Sum=` set to
     the SHA-256 Gradle publishes for that exact zip (from
     `https://services.gradle.org/distributions/gradle-9.5.0-all.zip.sha256`,
     the `-all` file, not `-bin`) (EQ1). Then update the two places that name
     the wrapper's Gradle version (R1-5, owner override): the JDK comment in
     `run-android.ps1` (lines 88-89) and `docs/ANDROID.md` (line 32). Check
     `$JDK_MIN`/`$JDK_MAX` against the JDK range Gradle 9.5.0 runs on, from
     Gradle's compatibility matrix, and change the values only if that range
     moved. Say what the matrix says in the report.
  5. `tests/test_android_release_config.py`: add tests that AGP in
     `settings.gradle.kts` is `9.x` and ≥ 9.3.1, no KGP plugin is declared in
     either file, `android.builtInKotlin=true` is set, the wrapper sets a 64-hex
     `distributionSha256Sum`, and the wrapper is
     9.5.0 or later. Keep every existing test unchanged.
  6. Integration check (with U1 and U3 in, see Definition of done): the
     `android` CI job builds the debug APK. If it fails on `newDsl=true` in a
     way only Flutter or a plugin can fix, set `android.newDsl=false`, quote the
     error in the comment, and report it.
- Acceptance: `uv run pytest tests/test_android_release_config.py` passes
  locally. On the integrated branch: the `android` CI job is green, and its
  log shows no "Kotlin Gradle Plugin" deprecation warning from Flutter for the
  app module.
- Out of scope: raising the bytecode target, minSdk, targetSdk or NDK;
  migrating `MainActivity.kt`; the release workflow's signing steps.
- Latitude: local design.
- Escalate if: a plugin in the resolved set still requires KGP (name it and its
  fixed version, if any); `signingConfigs` or `buildTypes` need a DSL change
  under `newDsl=true` that would touch the release signing path; any change
  to `applicationId`, `namespace` or `versionCode`; a file outside Scope is
  needed (X3).
- Depends on: — (its CI check needs U1 and U3 integrated).

**U3 — material_ui migration, constraints and package upgrades**
- Goal: the client and its tests import `material_ui` instead of
  `material.dart`, the constraints say Dart 3.14 / Flutter 3.50.1, packages
  are at their newest versions within current constraints, and analyze and the
  test suite are clean on 3.50.1.
- Scope: `flutter_client/pubspec.yaml`, `flutter_client/pubspec.lock`,
  `flutter_client/lib/**`, `flutter_client/test/**`,
  `flutter_client/third_party/google_sign_in_web/pubspec.yaml` (only if it
  will not resolve on Dart 3.14, D9).
- Context: D5, D7, D8, D9; the
  [material_ui guide](https://docs.flutter.dev/release/breaking-changes/material-ui-and-cupertino-ui).
  Run everything in the 3.50.1 test container with the Conventions' separate
  pub cache. Example for a dependency entry with a reason comment: the
  `dev_dependencies` block in `pubspec.yaml`.
- Do:
  1. `pubspec.yaml`: `environment: sdk: ^3.14.0`, `flutter: '>=3.50.1'`; add
     `material_ui: ^1.12.0` under a `# Material widgets (#665)` comment saying
     why (the SDK's `material.dart` is deprecated since 3.47).
  2. `flutter pub upgrade` (no `--major-versions`). `vector_map_tiles` stays at
     `9.0.0-beta.9`. Record in the report every direct and transitive version
     that moved.
  3. `dart fix --apply --code=migrate_design_widgets` in `flutter_client/`.
     Then hand-fix any `package:flutter/material.dart` import left in `lib/`
     or `test/`, including ones with `show`/`hide`/`as`.
  4. Fix any compile error or test failure that 3.50 or the upgraded packages
     cause, within Scope, without changing what a test asserts
     (`feedback_dont_bend_tests`). Report each one with its cause.
- Acceptance, in the 3.50.1 container: `flutter analyze` prints "No issues
  found"; `flutter test` passes; `git grep -n "package:flutter/material.dart"
  -- flutter_client/lib flutter_client/test` returns nothing. On the
  integrated branch: the `flutter` CI job, including the vendored
  `google_sign_in_web` browser test, is green.
- Out of scope: the compatibility bridge (U4); any major-version bump;
  `third_party/google_sign_in_web/lib/**`; restyling anything.
- Latitude: none.
- Escalate if: `dart fix` produces anything other than import rewrites (name
  the files); a test fails for a reason that is not an import or an upgraded
  package; a package needs a major bump to resolve or to build on 3.50.1; the
  container's Docker engine crashes twice on the same command (report how far
  you got — do not keep retrying); a file outside Scope is needed (X3).
- Depends on: —

### Wave 2

**U4 — Keep third-party widgets on the app's theme**
- Goal: widgets from packages that still import `material.dart` see the app's
  theme, light and dark.
- Scope: `flutter_client/lib/main.dart`,
  `flutter_client/test/app/material_ui_bridge_test.dart` (new).
- Context: D6; the
  [material_ui guide's compatibility bridge section](https://docs.flutter.dev/release/breaking-changes/material-ui-and-cupertino-ui);
  `lib/main.dart:129-150` (`MaterialApp.router`, its `builder` and
  `SplashGate`); `lib/src/core/splash_screen.dart:147-150` on why the splash
  hangs off `builder`. Example widget test that pumps the real app shell:
  find one under `test/` that pumps `MaterialApp.router` from `main.dart`, or
  follow `test/brand/` for the app-level test layout.
- Do:
  1. In `builder`, wrap `SplashGate(...)` in `MaterialUiCompatibilityBridge`
     (outermost), keeping every existing argument and comment.
  2. Test: pump the app's `MaterialApp.router` configuration with a probe route
     whose widget reads the theme through **the SDK's**
     `package:flutter/material.dart` `Theme.of(context)` (the import a
     third-party package uses; this one test file may import it, with a
     comment saying why) and asserts it sees the app's `colorScheme.primary`
     and font family, in light and dark mode. Prove the test fails with the
     bridge removed, and say so in the report.
- Acceptance: the new test passes in the 3.50.1 container and fails with the
  bridge line removed; `flutter analyze` is clean apart from the test's
  documented SDK import, which must not produce an analyzer issue (use the
  guide's recommended form if it does); the full `flutter test` passes.
- Out of scope: theming any package directly; replacing any package.
- Latitude: local design.
- Escalate if: the bridge changes how `SplashGate` or routing behave; the SDK
  `Theme.of` cannot be reached from a test without an analyzer issue; a file
  outside Scope is needed (X3).
- Depends on: U3.

## Definition of done

- Every Flutter setup in CI and the test container is 3.50.1, and
  `tests/test_ci_workflows.py` passes.
- On the integrated branch every CI job is green: `test`, `image`, `flutter`
  (analyze, tests, vendored `google_sign_in_web` browser test), `android`,
  `ios`.
- `flutter analyze` reports no issues, and no file in `lib/` or `test/` imports
  `package:flutter/material.dart` except the one documented in U4's test.
- AGP 9.3.1, Gradle 9.5.0, built-in Kotlin, no KGP;
  `tests/test_android_release_config.py` covers it. `android.newDsl` is `true`,
  or `false` with the CI error quoted and a follow-up issue open.
- Third-party widgets follow the app's theme (U4's test).
- The release workflow builds the App Bundle on the validation tag too, without
  attaching or uploading it, and fails a release whose APK has the wrong package
  or `versionCode` (U1).
- `pubspec.yaml` requires Dart ^3.14.0 and Flutter ≥ 3.50.1; no major-version
  bump is in the diff; a follow-up issue lists the majors D8 left out.
- A validation release builds the APK and AAB, uploads to TestFlight, and
  publishes the web image. On val, the web app boots and maps, charts and the
  colour picker render in the app's theme. The APK installs over the current
  release (owner actions).
- `tools/flutter-test/README.md` describes the 3.50.1 container, and the
  `dev_machine_flutter_test_container` memory note is updated.
