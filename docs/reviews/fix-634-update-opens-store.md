# Review ledger — "Update required" opens the store (#634)

Subject: branch fix/634-update-opens-store
Envelope: REVIEW.md defaults

## Round 1 — 2026-12-06, reviewed at b99789e4

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.

Envelope question raised: are sideloaded Android installs on devices without
Google Play, and self-hosters' users, inside the envelope? Orchestrator
default, owner to confirm: yes. docs/ANDROID.md keeps the release APK as a
supported channel for sideloading and self-hosters.

Orchestrator default, owner to confirm: until `kAppStoreId` is filled in, iOS
opens an App Store search for the app's name (see R1-3).

### R1-1 — The iOS widget test fails as soon as the owner fills in kAppStoreId
- Trigger: the owner pastes the Apple ID into kAppStoreId as docs/IOS.md says → the first iOS URL becomes itms-apps://, the test's https prefix assertion fails, and the suite goes red on a one-line constant change.
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (the test asserts the host is apps.apple.com)

### R1-2 — Android users who cannot install from Play lose the only working update route (the GitHub release APK)
- Trigger: a sideloaded install on a device without Play, or any install while Play only has the internal track, is put below MIN_CLIENT_VERSION and taps "Get the update" → the Play listing opens, they cannot install, and the screen blocks the app with no pointer to the APK.
- Scores: trigger=concrete (corrected from plausible), impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified (corrected from inferred)
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (an "Or download the APK" link under the button on Android, opening the latest GitHub release)

### R1-3 — The iOS placeholder (an App Store search) is unverified, and builds shipped with it keep it
- Trigger: a TestFlight tester on a build cut before kAppStoreId is set is put below the minimum and taps the button → the search may not resolve, or cannot find an unpublished app.
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: an App Store submission is prepared while kAppStoreId is still empty, or a tester or user reports that "Get the update" on iOS lands on an empty or broken page.
- Guard: —
- Override: —
- Outcome: open

## Round 2 — 2026-12-06, reviewed at 86ab7ad4 (fixes since b99789e4)

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.
No floor applies, so the decision follows the table. No envelope questions.

### R2-1 — The APK link targets /releases/latest, which nothing guarantees is a vX.Y.Z release with an APK attached
- Trigger: an Android user without Play, below MIN_CLIENT_VERSION, taps "Or download the APK" while GitHub's Latest release has no APK yet (the android-release job is still building or failed), or while the hand-made `validation` release, which is not flagged prerelease, resolves as Latest → a release page with nothing to install, or the validation APK.
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: `/releases/latest` resolves to `validation` (checked 2026-12-06: it resolves to v0.55.2), or a user reports an APK-less release page. Before this change every Android build already opened the same URL, so this is not a regression. Owner action: mark the `validation` release as a prerelease (`gh release edit validation --prerelease`), which takes it out of `/releases/latest`.
- Guard: —
- Override: —
- Outcome: open
