# Review ledger — Binary memory units in the worker topology test (#642)

Subject: branch fix/642-binary-memory-units
Envelope: REVIEW.md defaults

## Round 1 — 2026-12-06, reviewed at f8ab749b

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.

Envelope questions raised, answered with orchestrator defaults, owner to
confirm:
- Should the memory guard be judged against one stack on the host, or prod plus
  val? Default: one stack. The test pins the one-stack total so it cannot grow
  unnoticed; host capacity stays the open item in docs/DEPLOYMENT_VPS.md.
- With binary units, one stack's limits (4224 MiB) exceed the whole 4 GB host.
  Does "restate the bound, do not cut a measured limit" still hold? Default:
  yes. The limits were sized from measured peaks (#209, docs/VIDEO.md); cutting
  them below those peaks swaps a host lockup for OOM-killed jobs. The fix is
  host RAM, and the documents now say one stack alone exceeds the host (R1-1).

### R1-1 — The guard's comment and the documents it cites say the limits are only too big for two stacks; in binary units one stack exceeds the host
- Trigger: an operator reads the test comment, docker-compose.yml.example's sizing note or docs/DEPLOYMENT_VPS.md's open item to decide how to make prod safe on the 4 GB VPS → concludes one stack fits and stopping val's workers is enough, when prod's limits alone (4224 MiB) are above the host's RAM.
- Scores: trigger=concrete, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Guard: —
- Override: —
- Outcome: fixed

### R1-2 — The one-stack budget sums a hard-coded list of five services, so a new memory-limited service is not counted
- Trigger: a developer adds a sixth service with deploy.resources.limits.memory → the stack's real total rises above 4224 MiB and the budget test still passes.
- Scores: trigger=plausible, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Guard (D9)
- Guard: test_every_memory_limited_service_is_in_the_budget — the services with a memory limit in docker-compose.yml.example must equal _LIMITED_SERVICES.
- Override: —
- Outcome: guard added

## Round 2 — 2026-12-06, reviewed at 2b443475 (fixes only)

No findings.
