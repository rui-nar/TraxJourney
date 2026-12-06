# Review ledger — Rail extract download retries (#670)

Subject: branch fix/670-rail-download-backoff
Envelope: REVIEW.md defaults

## Round 1 — 2026-12-06, reviewed at 13d774ea

Triage approved by the orchestrator under the owner's delegation of 2026-12-06.

Envelope question raised: what length of Geofabrik or runner network outage
should the monthly run survive unattended? The new schedule covers about 7.75
minutes per region; a longer outage still costs the month's release until
someone re-runs the failed jobs. Orchestrator default, owner to confirm: the
manual re-run of the failed jobs (prompted by the rail-data issue the notify
job opens) is the accepted recovery path for longer outages; no workflow-level
self-recovery.

### R1-1 — Deterministic failures (404, md5 mismatch) now run the full outage schedule, with two more full re-downloads
- Trigger: Geofabrik renames or removes a region path, or serves a file whose .md5 never matches → the build job tries 6 times instead of 4 and sleeps 465 s in all → it fails with the same error about 7.75 minutes later; an md5 mismatch re-streams the whole extract on each attempt.
- Scores: trigger=plausible, impact=degraded-ux, detect=logged, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: a run log shows a 404 or a repeated md5 mismatch using all 6 attempts on one region; Geofabrik rate-limits or complains about our traffic; or the rail-extract job gets a timeout-minutes / runner-time budget the 465 s worst case puts at risk.
- Guard: —
- Override: —
- Outcome: open
