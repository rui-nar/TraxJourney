# Review ledger — Choose the rail line (#780)

## Round 1 — 2026-12-14, reviewed at 6bd2ae6c (Fable reviewer, Opus triager)

Envelope questions raised (to the owner):
1. Trains already drawn on the wrong line that carry a train number (the #764 R1-2 population) are reached by no sweep. Accept that they stay as drawn until their owner re-resolves or picks a line?
2. Is an Overpass-backed resolve inside the envelope (relation-name labels, strategy B's 10-id cap, a preference chosen under one source possibly not found under the other)?
3. #764's R1-5 and R2-1 (Copenhagen -> Odense corpus leg pinned to Koege Nord) revisit when this ships: change that corpus leg in this plan, or keep them deferred?
4. Any trip editor, a companion included, can change the line (and discard a manual track with force). Is editor the intended role?

### R1-1 — A chosen line that disappears is reported only while two or more lines remain
- Location: Decisions 6 and 8, Conventions, U4
- Trigger: A user picks the Nancy line; a refresh leaves one line; a later resolve -> default drawn, route_line_lost set, but route_lines is [] so the lost hint never shows.
- Scores: plausible · silent-wrong · silent · cheap · S · local · verified
- Decision: Fix now — D3
- Reason: F3 with a plausible trigger. The fix should also let the user acknowledge the lost notice.

### R1-2 — The preference lives only inside route_lines, which a no-lines verdict clears
- Location: Decisions 5-6, Conventions, U3 Do 2-3
- Trigger: A user picks a line; a later resolve comes back straight (local degraded, Overpass unreachable) -> route_lines cleared with the only copy of the ids; the degraded sweep draws the default, no notice.
- Scores: plausible · silent-wrong · silent · cheap · S · local · verified
- Decision: Fix now — D3
- Reason: The preference needs its own field that survives a verdict with no lines.

### R1-3 — route_lines outlive the route they describe
- Location: Decisions 6 and 8, U3 Do 5; api/segments.py update_segment
- Trigger: A user turns off "Follow rail lines" -> great_circle, status stays resolved, route_lines kept -> the hint shows on a straight arc and PUT accepts the old key.
- Scores: concrete · wrong-visible · user-visible · cheap · S · local · verified
- Decision: Fix now — D6

### R1-6 — Grouping cost is unbounded by the plan
- Location: Decisions 1 and 5, envelope Scale, U2
- Trigger: A user resolves Paris Est -> Strasbourg (32 candidates of ~6,500 points) -> a naive pairwise grouping is ~10^9 distance computations; the resolve holds the worker for minutes.
- Scores: concrete · degraded-ux · user-visible · cheap · S · local · inferred
- Decision: Fix now — D7
- Reason: Add a time bound to U2's acceptance and say how samples are compared.

### R1-7 — U1 cannot add stations_near to the RailSource ABC within its Scope
- Location: U1 Do 3 and Scope; src/services/rail_source.py; src/services/overpass_service.py
- Trigger: U1 adds stations_near as @abstractmethod -> OverpassRailSource() raises TypeError at import, collection fails.
- Scores: concrete · maintainability · user-visible · cheap · S · local · verified
- Decision: Fix now — D7

### R1-8 — U3 changes _compute_segment_geometry's return, but the tests stubbing it are outside its Scope
- Location: U3 Do 2 and Scope; tests/test_resolve_route_async.py, tests/test_vr_hafas.py, tests/test_route_source_metrics.py and others
- Trigger: U3 returns extra values -> tests unpacking a 4-tuple fail outside Scope -> X3 stop.
- Scores: concrete · maintainability · user-visible · cheap · S · local · verified
- Decision: Fix now — D7

### R1-4 — The route-line resolve's params are unspecified; the stored train number can fail a past train's lookup
- Location: envelope, Conventions Endpoint, U3 Do 4
- Trigger: A user picks another line on a past-dated train segment with a train number -> MOTIS fails -> route_hafas_failed and the degraded sweep retries it.
- Scores: plausible · degraded-ux · user-visible · cheap · S · local · inferred
- Decision: Defer — D10
- Revisit when: a route-line save on a past-dated train ends with route_hafas_failed, or U3 builds the params from the stored train number.

### R1-5 — The drawn line may not be one of the 3 stored
- Location: Decisions 2, 6, 7, Conventions, U4
- Trigger: A multi-stop train between stations joined by 4+ lines where the stops pick the 4th -> route_line names a key the chooser lacks.
- Scores: plausible · wrong-visible · user-visible · cheap · S · local · inferred
- Decision: Defer — D10
- Revisit when: a segment has a route_line key missing from route_lines, or a real leg has 4+ distinct lines.

### R1-9 — route_lines enters through .traxj import as unvalidated dicts
- Location: Boundaries (export), Conventions, U3 Do 1; src/project/traxj_schema.py
- Trigger: A user imports a hand-edited .traxj with malformed or huge route_lines -> stored, served in /meta, relation_ids handed to the resolver.
- Scores: plausible · degraded-ux · user-visible · cheap · S · local · inferred
- Decision: Defer — D10
- Revisit when: an imported route_lines entry fails to parse in the app or resolver, another tool writes .traxj files, or U3 types route_lines as a plain list[dict].

Owner, 2026-12-14: table approved. Envelope answers: (1) yes, accepted; (2) agreed: Overpass inside the envelope, a lost choice kept and flagged, not deleted; (3) ok: Copenhagen -> Odense corpus leg changed in this plan; (4) any trip editor.

Outcomes (plan revised):
- R1-1: fixed — lost notice shown whatever the number of lines, dismissable via `key: null` (Decisions 6, 8; U3, U4).
- R1-2: fixed — choice stored in `route_line_prefer`, never written by a resolve (Decision 6, Conventions, U3).
- R1-3: fixed — great-circle paths clear `route_lines`/`route_line`; hint requires `route_mode == "rail"` (Decision 6b, U3, U4).
- R1-6: fixed — bounded grouping method and time bounds in U2's acceptance (Decision 1, U2).
- R1-7: fixed — `stations_near` is a concrete ABC method returning [] (Conventions, U1).
- R1-8: fixed — stubbing tests added to U3's Scope.
- R1-4, R1-5, R1-9: deferred.
