# Review ledger — Share map data follows the trip (#735)

Subject: docs/plans/SHARE_TILES_REFRESH_PLAN.md
Envelope: the plan's "Review envelope" section plus REVIEW.md defaults

## Round 1 — 2026-12-12, reviewed at 39736904

Triage approved by the orchestrator under the owner's delegation of
2026-12-12. Decided by the orchestrator straight from the REVIEW.md table.

Envelope questions, answered by the orchestrator (owner to confirm):

- *Are route changes that never call `bust_geo_cache` inside this plan?* Not
  in general. The one traced — account deletion taking the deleted user's
  rows out of other users' trips — is added to U2. No audit of every writer.
- *Is a false 304 covered by "a viewer keeps what their device already
  holds"?* No. The server confirming a changed tile as unchanged is inside
  the envelope; only a client that never asks is outside.
- *Is pre-rendering expected to work when the refresh runs in a worker?* No.
  A render started by a worker job may die with the job; drawing on demand is
  enough there.

### R1-1 — The link's features were to be built from a light trip load, which has no tracks
- Trigger: a visitor opens a share link's `/geo`, or an old build requests a tile, after U1 is built as written → every activity is a straight line from start to end, with a 200 and no error
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 2, U1 Do 4 and Acceptance — a fresh read with tracks; the test asserts coordinates)

### R1-2 — An ETag made of the generation alone answers 304 for a changed tile once the number comes round again
- Trigger: a cache holds a tile with ETag "0"; the owner edits the trip; the API restarts without Redis; the cache revalidates → 304, and the old routes stay on screen
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified (by the triager: api/geo.py:176-248)
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 8 — first with a value chosen at API start, replaced in round 2 by a digest of the tile's bytes; see R2-1)

### R1-3 — Deleting a trip or an account waits on the token's tile lock while a pre-render holds it
- Trigger: a visitor opens the link of a long trip, the owner then deletes the trip or the account → the DELETE answers only when the pre-render ends, and the client can report a failure although it committed
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a delete or a revoke is reported slow or failed-but-committed; or O2 keeps the zoom-14 pre-render
- Guard: —
- Override: —
- Outcome: deferred (revoke already waits the same way today)

### R1-4 — Tile requests for a new generation wait behind the previous generation's pre-render
- Trigger: a visitor on a build that still draws tiles pans while a pre-render runs and the owner edits → each tile request waits on the token lock, holding a pool thread
- Scores: trigger=plausible, impact=degraded-ux, detect=user-visible, later=cheap, fix=M/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: slow tile requests are seen during a pre-render; or O2 keeps the raster tiles and the pre-render
- Guard: —
- Override: —
- Outcome: deferred

### R1-5 — The tile route would resolve the token and read the generation on the event loop
- Trigger: an old build requests a tile when the 60 s lookup is cold → the handler loads the whole trip on the event loop and every other request stalls
- Scores: trigger=concrete (raised by the triager from plausible: any visit more than a minute after the last), impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 4, U1 Do 4 and Acceptance)

### R1-6 — Features are rebuilt after every bust, each request of a burst on its own
- Trigger: an owner edits a large shared trip and a visitor's client then fires its burst of requests → each loads the trip and decodes every track, concurrently, in the memory-capped API container
- Scores: trigger=concrete (raised by the triager from plausible), impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 2, U1 Do 1 and Acceptance — one build per token and generation)

## Round 2 — 2026-12-12, reviewed at 409f50eb (fixes only)

Triage approved by the orchestrator under the owner's delegation of
2026-12-12. Decided by the orchestrator straight from the REVIEW.md table.

Envelope question, answered by the orchestrator (owner to confirm): a false
304 is inside the envelope under every state of the counters; the "Redis
losing its counters" line is about tiles on the server's disk only.

### R2-1 — The start value does not stop a false 304 when the generation falls back to the API's own counter while the API keeps running
- Trigger: a viewer on a build that still draws tiles holds a tile; a worker job changes the trip (Redis counts it, the API's own counter does not); Redis then fails a read and the client revalidates → the API compares equal numbers and answers 304; the old route stays on screen
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 8 — the ETag is a digest of the tile's bytes; Decision 1 — the stamp says which counter it was read from, since the same mix-up applied to the features and the tile folders; U1 Do 4, Do 6 and Acceptance)

## Round 3 — 2026-12-12, reviewed at a0c0c1db (fixes only)

No findings. The round cap is reached and no round produced a Fix now after
this one.

Envelope question, answered by the orchestrator (owner to confirm): a
process-local stamp that matches again after Redis has recovered and failed
a second time, with no request in between, is inside the envelope. The plan
was tightened for it after the round (Decision 1, U1 Do 6 and Acceptance: a
local stamp carries a value chosen at process start, and a shared read drops
what was stamped locally). That change was not reviewed as a plan round; the
unit review of U1 reads the code against it.

## Unit review U1, round 1 — 2026-12-12, reviewed at f6308a0d (unit/735-u1 against 1dfcd827)

Triage approved by the orchestrator under the owner's delegation of
2026-12-12.

Envelope question, answered by the orchestrator (owner to confirm): a local
stamp that matches again after Redis recovered and failed a second time is
inside the envelope when the API made any successful shared read during the
recovery; it is outside when the API saw no Redis success at all in that
window, since it then has no way to know Redis came back.

### U1R1-1 — A local stamp matches again after Redis recovered and failed a second time, when no share request for that trip landed in between
- Trigger: a visitor opens a link while the API's Redis read fails (features kept under a local stamp); Redis answers again and a worker job changes the trip, counted in Redis only; nobody requests that link while Redis answers; Redis fails again and a visitor requests /geo or a tile → the API computes the same local stamp, finds the features and tile folder kept under it, and serves the routes from before the change
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/shared, confidence=verified
- Decision: Fix now (D3, floor F3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (daabb260)

## Unit review U2, round 1 — 2026-12-12, reviewed at f31eda7f (unit/735-u2 against 1dfcd827)

Triage approved by the orchestrator under the owner's delegation of
2026-12-12.

Envelope question, answered by the orchestrator (owner to confirm): after an
account deletion, the 60 s share lookups of other users' trips the account
had rows in are not evicted; that is covered by the plan leaving the 60 s
share lookups as they are.

### U2R1-1 — Without a broker the share refresh runs inline in the three jobs, between the bust and the cache warm, and can hold the job on the token's tile lock
- Trigger: a visitor opens the share link of a long trip on a server with no Redis (the pre-render holds the token lock); the owner re-fetches an activity, resolves a route, or an enrichment batch ends → the job waits in the share refresh until the pre-render ends, before the geo and meta caches are warmed; the owner's reload hits a cold compute
- Scores: trigger=plausible, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Revisit when: —
- Guard: the inline share refresh logs a warning with the trip id and the elapsed seconds when it takes more than 5 s (no token in the line); if it fires, the call moves after the warm calls
- Override: —
- Outcome: guard added (5a067d7b)

## Unit review U1, round 2 — 2026-12-12, reviewed at daabb260 (fixes only)

No findings.

Envelope question, answered by the orchestrator (owner to confirm): "a
successful shared read" means the generation reads and bumps in `api/geo.py`,
not every Redis call the API makes (queueing a job, the log-level store). No
path was found where the difference matters: the one handler that hands a
route change to a worker bumps the generation before it queues the job.

## Integrated review, round 1 — 2026-12-12, reviewed at 9900b38c (fix/735-share-tiles against origin/main)

Triage approved by the orchestrator under the owner's delegation of
2026-12-12.

Envelope questions, answered by the orchestrator (owner to confirm): "gone"
in the Definition of done means removed from disk for a deleted trip and a
deleted account, not only never served; a truncated tile left by a
pre-render that died with its worker job and then served is inside the
envelope.

### I1-1 — A worker's pre-render is killed with its job and can leave a truncated tile in the current generation folder, which the API then serves as-is
- Trigger: on a server with a broker, an owner edits a shared trip → the worker job starts the pre-render and returns; the work-horse exits while a tile file is open → a 0-byte or partial PNG stays in the generation's folder → a visitor on a build that still draws raster tiles gets it with a 200 until the trip's next change or an API restart
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible (corrected from silent), later=cheap, fix=S/local, confidence=verified (corrected from inferred)
- Decision: Defer (D10)
- Revisit when: a 0-byte or non-PNG file is found under data/tiles, or a blank or broken tile is reported on a share link; or a later change makes the worker's pre-render outlive its job or moves more tile writing into the worker
- Guard: —
- Override: —
- Outcome: fixed (ae939c08 — a worker no longer writes tiles, so no work-horse exit can truncate one)

### I1-2 — A share refresh already past its token read re-creates the tile folder and the cached features of a trip or account deleted meanwhile
- Trigger: an owner's edit or a background job ending starts the share refresh; while it loads the trip and builds features the owner deletes the trip or the account → the deletion clears the folder, then the refresh stores features and pre-renders for the dead token → the rendered routes of a deleted trip or account are on disk again until the next API start; a tile request already past the link lookup can write one tile the same way
- Scores: trigger=plausible, impact=silent-wrong (corrected from cosmetic), detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D3, floor F3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (94f36e3f; completed by I2-1)

## Integrated review, round 2 — 2026-12-12, reviewed at 94f36e3f (fixes only; Opus reviewer and triager: Fable limit reached)

Triage approved by the orchestrator under the owner's delegation of
2026-12-12.

Envelope question, answered by the orchestrator (owner to confirm): a writer
killed between its write and its check is inside the envelope. Round 1
accepted that a worker's pre-render may die with its job, not that what it
wrote after a deletion's clear stays on disk.

### I2-1 — In a worker, the pre-render's "check after the write" can be cut off by the work-horse exit, so tiles written after a deletion's clear can stay on disk
- Trigger: on a server with a broker, an owner edits a shared trip; the worker's job starts the pre-render and returns, and the work-horse exits; the trip or account is deleted, or the link revoked, between the pre-render's last check and its next tile write, and the horse is killed before the next check → the tiles written after the deletion's clear stay on disk until the next API start
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified (corrected from inferred)
- Decision: Fix now (D3, floor F3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (ae939c08; plan Decision 7 updated)

## Integrated review, round 3 — 2026-12-12, reviewed at 22939340 (fixes only; Opus)

Triage approved by the orchestrator under the owner's delegation of
2026-12-12. Round cap reached.

### I3-1 — worker.main() leaves TRAXJOURNEY_ROLE=worker set for the rest of the pytest session, so later refresh tests run the new worker branch and the #132 coalescing guards fail
- Trigger: CI runs the full suite in default order → a worker-start test sets the role in the process environment and nothing restores it → the share-refresh coalescing tests take the worker branch and fail (reproduced: test_heif_config_startup.py then test_share_tile_coalescing.py, 2 failed)
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified (corrected from inferred)
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (4ff2a996)

## Delivery

Split not shown to the owner before dispatch: silent run (owner's delegation
of 2026-12-12). Reviews moved to Opus from integrated round 2: the Fable limit
was reached.

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Tiles per generation; token resolved before disk; ETag of the bytes; single-flight | Opus | S4 | 1 (relaunched after Docker went down; U1R1-1 fixed by the same implementer) | no | yes | U1R1-1 (fixed), I1-1, I2-1 |
| U2 | The five writers, worker refresh, tile cleanup on trip and account deletion | Opus | S4 | 1 (relaunched after Docker went down) | no | yes | U2R1-1 (guard), I1-2 |
| G1 | Guard U2R1-1 | Sonnet | — | 1 | no | yes | — |
| F1 | Fixes I1-1, I1-2, I2-1: a worker writes no tiles; liveness check after writes | Opus | S4 | 1 | no | yes | I2-1, I3-1 |
| F2 | Fix I3-1: role environment variable leaking between tests | Sonnet | — | 1 | no | yes | — |
| F3 | Flaky tests/test_import_replace.py: pre-render threads reaching other tests' databases | Opus | S4 | 1 | X3 (Scope widened to tests/test_import_replace.py) | yes | — |

F3 found that the flake was test isolation only (the in-memory test engine
shares one connection; production pools connections). On the way it found
a production defect on main, unrelated to this plan: #767.
