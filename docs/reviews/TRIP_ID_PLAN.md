# Review ledger — Trips addressed by a permanent id (#681)

Subject: docs/plans/TRIP_ID_PLAN.md
Envelope: plan §Review envelope (REVIEW.md defaults, E5 suspended by owner decision)

## Round 1 — 2026-12-04, reviewed at 0fddef9c

### R1-1 — Screens opened from `?trip=<id>` lose the trip's owner; imports encrypt a shared trip's memories under the companion's key
- Trigger: a companion (editor) with an unlocked encrypted account opens /polarsteps-import?trip=<id> or the sync-import dialog on a trip whose owner is also encrypted, and imports steps → memory name and description stored as envelopes under the companion's key, unreadable by the owner and other members, nothing reported (refused per step if the owner is not encrypted; import refuses to start if the companion's key is locked)
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=expensive, fix=M/shared, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (D9b, D14; U1, U2, U4, U5)

### R1-2 — The Polarsteps steps query becomes `trip_id` on a route whose path parameter is already `trip_id`, and a mismatch is swallowed
- Trigger: U9 picks another query name or reuses the path value while U4 sends ?trip_id=<hex> → resolver error swallowed (`proj = None`), every step shows already_imported=false; re-importing is harmless (create_memory dedups by step id / name+date)
- Scores: trigger=plausible, impact=degraded-ux (triager corrected from silent-wrong), detect=silent, later=cheap, fix=S/local, confidence=verified (triager)
- Decision: Guard (D9)
- Revisit when: —
- Guard: Conventions name the query explicitly (FastAPI alias); U9 Acceptance test that an imported step comes back already_imported=true through that query; `_log.warning` in the `except HTTPException: proj = None` branch with user id and the query value
- Override: —
- Outcome: guard planned (Conventions `for_trip`; U6 step 4 and its test)

### R1-3 — Wave 3 units cannot each be green and still integrate: server test files mix routes owned by different units
- Trigger: U6 and U7 run in parallel worktrees; tests/test_activity_ownership.py needs /activities (U7) by id and /meta (U6) by name to pass → each unit green, integrated branch fails, fix in no unit's Scope; or both edit the same file and conflict
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (wave 3 is one unit, U6; cleanup renumbered U7)

### R1-4 — U3 makes `project_exists` take a project id, but all five callers ask whether a name is taken
- Trigger: U3 implementer converts project_exists as instructed → create and rename name checks break or are dropped; U10's "escalate if a name lookup has another use than import's on_conflict" fires on create and rename
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed in plan (U3 step 1 `name_taken`; U7 step 2)
