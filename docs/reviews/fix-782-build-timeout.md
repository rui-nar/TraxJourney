# Review ledger — Rail extract: a slow or broken download (#782)

## Round 1 — 2026-12-15, reviewed at 8c63f68e (Fable reviewer, Opus triager)

No envelope questions.

Evidence gathered by the orchestrator after the review, from the log of run 49347797219, attempt 1, `build (europe/france)`: the download started 17:47:06; attempt 1 failed at 19:45:43 with `IncompleteRead(1025818624 bytes read, 4108780768 more expected)`; attempt 2 fetched all 5,135 MB again by 23:25:44; prefilter took 2 min; the job succeeded at 23:28:38, 5 h 42 min in. France was a slow download plus one broken connection restarted from zero, not a stall. The reviewed diff's stall floor would not have fired, and its `timeout-minutes: 240` would have killed this successful build.

### R1-1 — Stall check only runs once per full 1 MiB chunk, so a real trickle is never seen by it
- Location: scripts/build_rail_extract.py:455-468; tests/test_rail_extract.py `_Trickle`
- Trigger: A mirror trickles well under ~1.7 KB/s -> iter_content(1 MiB) never yields -> the check never runs; the build sits until the job timeout.
- Scores: plausible · degraded-ux · logged · cheap · S · local · verified
- Decision: Defer — D10 (triager)
- Override: Fix now — the evidence above shows the stall premise was wrong and the job timeout harmful; the change is reworked: stall guard and timeout removed, broken downloads resume with an HTTP Range request (orchestrator, silent run; owner to confirm).
- Outcome: fixed (code removed)

### R1-2 — Nothing establishes that a job killed by timeout-minutes concludes as `failure`
- Location: .github/workflows/rail-extract.yml:109; consumers :225, :471; rail-extract-retry.yml:33, :57-58
- Trigger: A time limit cancels a build leg -> publish skipped, notify silent, retry not fired -> no release, no report.
- Scores: plausible · degraded-ux · silent · cheap · S · local · inferred
- Decision: Guard — D9
- Guard: notify step on `needs.build.result == 'cancelled' && github.event_name == 'schedule'` that reports on the rail-data issue; test asserts it. Still relevant without the new timeout: GitHub's own six-hour limit cancels the same way.
- Outcome: guard added

## Round 2 — 2026-12-15, reviewed at c9f3c81c (Fable reviewer, Opus triager)

No envelope questions. No Fix now: the review stops here (REVIEW.md §6). Approved by the orchestrator under the owner's silent-run delegation.

### R2-1 — A resume has no validator (If-Range), so a replaced -latest file is only detected after the whole tail
- Location: scripts/build_rail_extract.py:443-452, 517-519
- Trigger: The -latest file is replaced between attempts and the connection had broken -> 206 tail of the new file -> md5 fails -> full re-download.
- Scores: plausible · degraded-ux · logged · cheap · S · local · inferred
- Decision: Defer — D10
- Revisit when: A build log shows an md5 mismatch right after a "resuming from N MiB" attempt, or a leg hits the six-hour limit after one.

### R2-2 — A complete download whose .md5 fetch fails is resumed at full size, gets 416 and is deleted
- Location: scripts/build_rail_extract.py:512-516, 445-449
- Trigger: Whole body received, the .md5 GET fails -> next attempt asks Range from the full size -> 416 -> file deleted, one attempt spent.
- Scores: plausible · degraded-ux · logged · cheap · S · local · verified
- Decision: Defer — D10
- Revisit when: A build log shows a .md5 fetch failure followed by a 416 attempt, or a leg runs out of attempts in that sequence.

### R2-3 — After the first partial body every remaining attempt is pinned to the mirror URL
- Location: scripts/build_rail_extract.py:512-513
- Trigger: The serving mirror stays down past the backoff -> every resume attempt goes to it -> the leg fails; the retry workflow re-runs it from the origin.
- Scores: plausible · degraded-ux · logged · cheap · S · local · verified
- Decision: Defer — D10
- Revisit when: A leg fails with every resume attempt erroring against one mirror host while the origin was serving, or the retry workflow recovers a leg this way more than once.
