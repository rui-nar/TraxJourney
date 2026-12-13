# Review ledger — photo uploads no longer touch the database on the event loop (#759)

## Round 1 — 2026-12-14, reviewed at 72246f99 (fix/759-upload-threadpool against origin/main; Fable reviewer, Opus triager)

### R1-1 — New cancellation point between the file save and the list/avatar write can strand saved files

- Location: api/memories.py, api/journal.py (upload_photo); api/people.py (upload_avatar)
- Trigger: theoretical: something cancels the request task while the save runs in its worker thread; the cancel arrives at the next run_in_threadpool, and the saved files stay counted but unlisted.
- Scores: theoretical · degraded-ux · silent · cheap · S · local · inferred
- Decision: Reject — D11
- Reason: Not a floor finding, and no canceller exists. The old code already stranded the same files when a cancel landed on the save's own await; the diff adds only the instant between the two awaits.
- Approved by: orchestrator under the owner's silent delegation (2026-12-14), strictly by REVIEW.md.

Round 1 produced no Fix now, so the review stops (§6).
