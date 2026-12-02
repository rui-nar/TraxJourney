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
