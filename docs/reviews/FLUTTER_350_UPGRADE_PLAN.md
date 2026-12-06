# Review ledger — Flutter 3.50.1 upgrade plan (#665)

Subject: docs/plans/FLUTTER_350_UPGRADE_PLAN.md
Envelope: the plan's `## Review envelope` section, plus REVIEW.md defaults

## Round 1 — 2026-12-04, reviewed at 00647c77

### R1-1 — The validation release never builds the AAB the Definition of done claims
- Trigger: owner pushes the `validation` tag → `play_release` is set only for vX.Y.Z tags, so the App Bundle step is skipped → the DoD is ticked with no AAB built on AGP 9; the first `bundleRelease` runs on the real tag, and if it fails the release gets neither APK nor Play upload while the web image publishes as :latest.
- Scores: trigger=concrete, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R1-2 — U3/U4 acceptance relies on an undefined 3.50.1 container that mounts the main checkout
- Trigger: U3's implementer runs `pub upgrade` / `dart fix` in "the 3.50.1 test container" from its own worktree → the documented container mounts E:/Dev/TraxJourney (main) read-only and works on a copy in /work → the rewrites run on main's files and never reach the unit's worktree; or Docker crashes twice and U3 escalates, blocking U4.
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R1-3 — U4's test checks only Theme.of colour and font, not the third-party widgets the bridge exists for
- Trigger: a user opens the colour picker, a chart or a map dialog → a third-party widget built on the SDK's material.dart needs more than Theme.of (localizations, a Material ancestor) → it renders with defaults or throws, while the suite stays green.
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: the val run or a user report shows fl_chart, flutter_colorpicker, flutter_map or the file_picker web UI off-theme, missing localizations, or throwing for lack of a Material ancestor; then extend U4's probe test to that lookup.
- Guard: —
- Override: —
- Outcome: open

### R1-4 — U1's acceptance grep contradicts its own instruction to keep the README history sentence
- Trigger: U1's implementer keeps "3.44.0 while this machine ran 3.47.1" as told → `git grep "3\.47\.1" -- .github tools` matches README.md:60 → acceptance fails, or the history is rewritten to be false.
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R1-5 — The wrapper bump leaves "Gradle 9.3.1" stale in run-android.ps1 and docs/ANDROID.md
- Trigger: U2 moves the wrapper to 9.5.0 → run-android.ps1:88-89 and docs/ANDROID.md:32 still say 9.3.1, including the note "Revisit $JDK_MAX when the wrapper moves" → that revisit never happens.
- Scores: trigger=concrete, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D8: §5 sends maintainability findings about code the change does not touch to D8)
- Revisit when: someone next edits run-android.ps1's JDK detection or docs/ANDROID.md, or a local build picks a JDK that Gradle 9.5.0 rejects.
- Guard: —
- Override: user: Fix now — U2 makes those two lines false, against the plan's own convention that why-comments stay true; two-line fix inside U2
- Outcome: fixed

### R1-6 — Built-in Kotlin has no decided fallback, and most Android plugins were not checked
- Trigger: U2's `android` CI job runs with `builtInKotlin=true` → a plugin nobody checked (sign_in_with_apple, google_sign_in_android, url_launcher_android, shared_preferences_android, path_provider_android, sqflite_android) still applies kotlin-android with no fixed release within constraints → U2 escalates, and D3 has already ruled out the fallback.
- Scores: trigger=plausible, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: U2's android CI job fails because a plugin applies kotlin-android/KGP under `builtInKotlin=true`; then the owner chooses between a constrained plugin upgrade and a recorded `builtInKotlin=false` fallback.
- Guard: —
- Override: —
- Outcome: open

### Envelope questions (owner)
- EQ1: do `material_ui: ^1.12.0` (exact only through pubspec.lock; CI runs `pub get` without `--enforce-lockfile`), a Gradle wrapper with no `distributionSha256Sum`, and Flutter in CI coming from `subosito/flutter-action@v2` rather than its git tag count as "floating" under the plan's supply-chain rule?
  - Decision (owner, 2026-12-04, after elaboration): (a) not floating: pubspec.lock pins exact versions and hashes, and --enforce-lockfile is repo-wide and out of scope; (b) U2 adds distributionSha256Sum to the wrapper, and Maven dependency verification is out of scope; (c) the Flutter version is exact (container tag; CI flutter-version held equal by a test), so the envelope wording is corrected and the action major-tag convention is out of scope.
- EQ2: the in-place upgrade rule is F2-level, but only the owner's manual install checks `applicationId`/`versionCode` on the AGP 9 APK. Is that the intended gate, or should the envelope require an automated check on the built APK?
  - Decision (owner, 2026-12-04): add the automated check — U1 adds an `aapt2 dump badging` step that fails unless the package is com.traxjourney.app and versionCode equals the build number; the envelope now says so.

## Round 2 — 2026-12-04, reviewed at 8caa5b8e (fixes since 00647c77)

### R2-1 — U1 says the AAB attach is "still" gated on play_release, but the workflow gates it on the file existing
- Trigger: U1's implementer removes only the App Bundle step's `if:`, as written → the owner pushes `validation` → `traxjourney-validation.aab` exists, so the attach step's `[ -f … .aab ]` branch uploads it to the validation GitHub release, which STORE_DISTRIBUTION_PLAN D8 and the DoD forbid.
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### R2-2 — The R1-2 copy-in/copy-out commands do not run as written on the Windows dev machine
- Trigger: U3's or U4's implementer runs the literal commands → `/work350/<unit>` is never created, so `tar -x -C` fails; Git Bash rewrites the bare `/work350` path passed to docker.exe; `PATH`/`PUB_CACHE` given on the host line expand the host's PATH; Windows bsdtar `-c` without `-f -` targets the tape device → the copy fails, and the implementer improvises a transfer the plan does not define.
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed

### Envelope questions (owner)
- EQ3: the envelope says the workflow checks "same signing key" on the built APK, but the existing step only rejects a debug-signed APK; it does not compare the certificate with the release key. Is "not debug-signed" the intended automated gate, with key identity left to the owner's install test, or should the step compare against the release certificate's SHA-256 fingerprint?
  - Decision (owner, 2026-12-04): no fingerprint check. The automated gate is "not unsigned, not debug-signed"; key identity stays with the owner's install-over test. The envelope wording is corrected to say so.

## Round 3 — 2026-12-04, reviewed at a465ca89 (fixes since 8caa5b8e)

No findings, no envelope questions. The review stops here (§6: a round with no Fix now decision).

## Integrated review, round 1 — 2026-12-04, reviewed at 26187358 (3a9024d7..26187358, DELIVERY.md §5 point 2)

Reviewer (Fable) read the infra diff (workflows, Dockerfile/README, Android Gradle files, pubspec.yaml, run-android.ps1, docs/ANDROID.md, Python tests) and the substantive client commits (c25d3a2c, efe063ac, c4643168) in full, and checked the mechanical commits (18547629 import rewrite, 9d17942c Dart 3.14 lint fixes) and pubspec.lock for behaviour changes. Owner decisions taken during delivery were given as settled context.

No findings, no envelope questions. The review stops here (§6: a round with no Fix now decision).

## Delivery

Feature branch `feat/665-flutter-3.50`, cut from the plan head 87720fd0; draft PR #673. Unit worktrees were created by hand from the feature head (not `isolation: worktree`).

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Pin 3.50.1 in CI and the test container; AAB on validation; APK identity check | Opus | S3 | 1 | — | yes | R1-1, R1-4, R2-1 |
| U2 | Android on AGP 9.3.1, Gradle 9.5.0, built-in Kotlin | Opus | S3 | 1 | — | yes | R1-5, R1-6 |
| U3 | material_ui imports, Dart ^3.14 / Flutter >=3.50.1, packages within majors | Opus | S5 | 2 | attempt 1: environment (Docker crashed twice); attempt 2: 2 owner decisions | yes | R1-2, R2-2 |
| U4 | MaterialUiCompatibilityBridge keeps third-party widgets on the app theme | Opus | S2 | 1 | owner decision (ignores) | yes | R1-3 |
| U5 | D4 fallback: `android.newDsl=false` after the CI failure | Sonnet | — | 1 | — | yes | — |
| U6 | List the plan in `docs/plans/README.md` (CI `test_every_plan_is_in_the_index`) | Sonnet | — | 1 | — | yes | — |

Notes:
- **U3 attempt 1** escalated after two Docker engine crashes during `pub get`/`pub upgrade` on 3.50.1. Cause found by the orchestrator: Windows commit exhaustion (Resource-Exhaustion-Detector 2004; a 5.4 GB desktop app plus the 10 GB WSL VM), not Flutter. Owner fix: app closed, `.wslconfig` memory 10GB → 6GB, reboot. Attempt 2 ran with no crash.
- **U3 owner decisions:** the `^3.14.0` constraint raised the language version and enabled 238 lint infos; owner approved `dart fix` for exactly unnecessary_underscores, use_null_aware_elements and prefer_initializing_formals, as its own commit (9d17942c). `project_facet_test.dart:141` matcher `throwsFlutterError` → `throwsStateError` (Flutter 3.50 ChangeNotifier from package:listen; with no binding, use after dispose throws StateError), owner-approved (efe063ac).
- **U4 owner decision:** the bridge is deprecated by design in material_ui 1.12.0, so the plan's no-`ignore` convention could not hold; owner allowed exactly two `// ignore: deprecated_member_use` (bridge line, the test's SDK import). Removal tracked in #674.
- **U5** was added during delivery: the `android` CI job failed with `newDsl=true` in android_file_picker 1.1.1 (`Extension of type 'LibraryExtension' does not exist`), so D4's fallback applied. Follow-up #675. Sonnet route: every S rule held.
- **Verification:** the U1 and U2 verifications ran on general-purpose Sonnet agents given `verifier.md` verbatim, because the `.claude/` folder in the main checkout had been deleted mid-session (restored with `git restore`) and the harness lost the agent types until restart.
- **Checks:** Flutter 3.50.1 in the test container: `flutter analyze` clean, 2,899 tests pass (verifier run). `tests/test_ci_workflows.py` + `tests/test_android_release_config.py` pass. The full server pytest could not run locally (Smart App Control blocks `_pillow_heif` in the new worktree's venv); it runs in CI. CI on wave 1: `flutter` (incl. the vendored google_sign_in_web browser test), `ios`, `image` green; `android` red on `newDsl=true` → U5. CI at 26187358 (U4 + U5 in): `android` green with `newDsl=false` (debug APK built, no Kotlin Gradle Plugin deprecation warning in the log), `flutter`, `ios`, `image` green; `test` 8,212 passed, 1 failed (`test_every_plan_is_in_the_index`, the plan was never indexed) → U6.
- **U6** was added after the integrated review, as a docs-only fix of the CI failure; not re-reviewed (no code).
