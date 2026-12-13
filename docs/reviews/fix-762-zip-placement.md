# Review ledger — ZIP import places photos only into rows that still list them (#762)

## Round 1 — 2026-12-14, reviewed at f7bb951f (fix/762-zip-placement against origin/main; Fable reviewer, Opus triager)

### R1-1 — Placement checks the row before the renames only, so an account deletion in between leaves photos under the deleted user's folder

- Location: src/project/photo_placement.py (place_photos); api/auth.py delete_account; src/auth/account_deletion.py purge_user_files
- Trigger: The user's account is deleted (by them from another device, or by an admin) while their ZIP import is placing a row's photos, after the row was read and before the renames -> the deletion commits and purge_user_files removes users/<id>/ without a photo lock, then the renames recreate the folder -> files stay on disk for an account that no longer exists.
- Scores: plausible · silent-wrong · silent · cheap · M (triager corrected from S) · shared (triager corrected from local) · verified (triager corrected from inferred)
- Decision: Fix now — D3 (F3 floor, plausible trigger)
- Reason: Real, and pre-existing in a wider form (before this change the window was the whole placement). The triager noted that the general fix belongs in the account purge. The upload writers already re-check their row after writing and remove their own files, so placement now does the same, which closes it for this writer.
- Approved by: orchestrator under the owner's silent delegation (2026-12-14), strictly by REVIEW.md.
- Outcome: fixed (placement re-reads the row after its renames and takes back, uncounted, the files of any photo the row no longer lists, with the empty folders its placement created)

### R1-2 — No test fails if the photo lock, or the count inside it, is removed from place_photos

- Location: tests/test_import_zip.py, tests/test_import_photo_names.py
- Trigger: theoretical: a later edit drops the lock or moves the count outside it, and every test still passes.
- Scores: theoretical · maintainability · silent · cheap · S · local · verified
- Decision: Reject — D11
- Reason: Not a floor finding; the trigger is a future edit no current path produces.
- Approved by: orchestrator under the owner's silent delegation.
