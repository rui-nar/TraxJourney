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
- Outcome: fixed (plan: Decision 8, U1 Do 4 and Acceptance — the ETag carries a value chosen at API start)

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
