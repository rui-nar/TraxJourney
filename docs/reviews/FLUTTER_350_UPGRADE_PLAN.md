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
