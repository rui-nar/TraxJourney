# Review ledger — Train lookup outside timetable data (#669)

Subject: docs/plans/TRAIN_LOOKUP_OUTSIDE_DATA_PLAN.md
Envelope: plan section `## Review envelope` + REVIEW.md defaults

## Round 1 — 2026-12-02, reviewed at fe1930b4

Envelope question raised: pre-data segments are stored `route_hafas_failed`
and `sweep_degraded_segments` retries them up to `MAX_DEGRADE_RETRIES` (5)
times. Should a "before the timetable data" verdict be exempt from that
sweep? Owner decision (2026-12-02): within the envelope; leave the sweep as it is.

### R1-1 — Empty forward board plus empty probe is reported as a date problem when the anchor simply has no rail data
- Trigger: a user pins a segment start more than 2 km from any rail station Transitous indexes, for a date inside the data → the forward board and the probe are both empty → route_error says "No timetable data for <date> at <bus stop>", so the user is told the date is the cause.
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended)

### R1-2 — D4 catches only HafasError, so a probe timeout, connection error, 4xx or malformed body still replaces "not found" with a transport error
- Trigger: Transitous times out, drops the connection, answers a 4xx or returns non-JSON on the backward probe → the user gets "Train route lookup failed: <requests error>" instead of "not found departing", and an ERROR with traceback is logged.
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Defer (D10)
- Revisit when: (superseded by override) the worker log shows "train route lookup failed unexpectedly" with a traceback through `_has_data_before`, or a user reports "Train route lookup failed" on a pre-data segment.
- Guard: —
- Override: user: Fix now — a few lines, and it makes the plan's 'a failed probe never changes the message' promise true
- Outcome: fixed (plan amended)

### R1-3 — The "probe fails with three 503s" test cannot be built on the _Motis fake as the plan describes
- Trigger: the implementer writes the D4 test with `_Motis(statuses=[503,503,503])` → reverse-geocode consumes the 503s and the probe is never reached, so the unit escalates or lands a weaker test.
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan amended)

## Round 2 — 2026-12-02, reviewed at 4d1208cb

Fixes only (fe1930b4..4d1208cb). No envelope questions. No Fix now, so the
review stops here (§6).

### R2-1 — A 200 probe body that is a dict without a `stopTimes` key reads as "no data before" and yields the pre-data verdict
- Trigger: Transitous (or a proxy in front of it) answers the backward probe with HTTP 200 and a JSON object that has no `stopTimes` key → `_has_data_before` returns False → route_error says "No timetable data" for a date that may be inside the data. Never observed from Transitous.
- Scores: trigger=theoretical, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=inferred
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: open

## Integrated review — round 1 — 2026-12-05, reviewed at fa6b4e27 (298af3fe..fa6b4e27)

No findings, so no triage, and the review stops here (§6).

Envelope question raised: a date **after the end** of Transitous's data
(a train entered for a trip months ahead) gets an empty forward board, so no
probe runs (`scan.first_after is None`) and `route_error` still says "not
found departing": the same wrong-cause report as #669, on the other side of
the data range. The plan maps an empty forward board to "not found" (R1-1).
Owner decision (2026-12-05): out of scope; no issue to be opened.

## Delivery

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Detect and report a date before the timetable data | Sonnet | — | 1 | — | yes | — |

Notes:
- U1 was built in an earlier session whose implementer ended before reporting;
  the work was found uncommitted in `E:/Dev/TraxJourney-669-u1` and verified on
  its own diff (pass), then committed as c3f920be.
- Integration: `test_every_plan_is_in_the_index` failed on the base because
  the plan was not in `docs/plans/README.md`; fixed by the orchestrator in
  fa6b4e27 (index row only).
- Full suite (verifier, 2026-12-05): 7499 passed, 39 skipped. Osmium-importing
  rail tests could not be collected locally (Smart App Control blocks the
  DLL) and were left to CI. Four poster tests failed on a full disk (E: at
  100%) and passed once space was recovered.
