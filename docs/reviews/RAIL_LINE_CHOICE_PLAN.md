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

## Round 2 — 2026-12-14, reviewed at 5b3a624d (fixes only; Fable reviewer, Opus triager)

Envelope question raised (to the owner):
1. Once a line is chosen, the app has no way back to automatic: the chooser offers only lines, and dismiss exists only on the lost notice. Intended, or should the chooser offer a way to drop the choice?

### R2-1 — A chosen line that a strategy C resolve does not draw is reported nowhere, and nothing retries it
- Location: Decision 6, U3 Do 3 and acceptance; src/services/overpass_service.py:396-412, 451-484
- Trigger: A user saves the Nancy line; a later resolve has A/B fail and C answer coordinate_dijkstra (not degraded) -> route_lines [] and route_line_lost unchanged (False); the default is drawn, no notice, no sweep retries it.
- Scores: plausible · silent-wrong · silent · cheap · S · local · verified
- Decision: Fix now — D3
- Reason: F3, plausible; the revision's "leave the flag as it was" rule creates the path.

### R2-2 — The lost notice has no state gate; dismiss is refused with 400 where it can still show; key null's 202 path can discard a manual track
- Location: Decision 8, U4 Do 2, Conventions Endpoint, Decision 6b, U3 Do 5; api/segments.py:217-230
- Trigger: A lost choice and "Follow rail lines" turned off -> notice under a great-circle arc, dismiss gets 400. Separately, key null with the choice drawn enqueues a resolve without checking route_edited -> the job overwrites the manual track and clears route_edited.
- Scores: plausible · data-loss · user-visible · cheap · S · local · verified (triager corrected impact to data-loss)
- Decision: Fix now — D3
- Reason: F2 floor with a plausible trigger.

### R2-3 — The revision requires drawing a line not among the stored ones (new evidence for R1-5)
- Location: U2 Do 3 and acceptance, Decision 8, U4 Do 3
- Trigger: A leg with 4+ lines; a refresh reorders the kept 3 so the chosen one is outside -> route_line names a key absent from route_lines.
- Scores: plausible · wrong-visible · user-visible · cheap · S · local · inferred
- Decision: Defer — D10
- Revisit when: U2's France or corpus checks find a real leg with 4+ distinct lines, or U4 must render a route_line key not in route_lines.

### R2-4 — U2's Scope lacks the tests that call the relation helpers directly
- Location: U2 Scope and Do 1; tests/test_rail_issue_359.py, _363, test_rail_stop_anchor.py, test_vr_hafas.py, test_rail_source.py, test_rail_extract.py
- Trigger: U2 changes _best_relation_geometry's return -> those tests fail outside Scope -> X3 stop.
- Scores: plausible · maintainability · user-visible · cheap · S · local · verified
- Decision: Defer — D10
- Revisit when: U2 escalates X3 over these files, or changes the return type instead of adding a second function.

### R2-5 — Decision 6b and the Conventions contradict the units they feed
- Location: Decision 6b vs Decision 6 / U3 Do 5; Conventions resolver result vs U2 Do 3; U4 acceptance "with 1 line"
- Trigger: An implementer follows Decision 6b and keeps the choice across an endpoint change, or stubs preference_found from the narrower Conventions rule.
- Scores: plausible · maintainability · user-visible · cheap · S · local · verified
- Decision: Defer — D10
- Revisit when: Decision 6, 6b or the Conventions are edited for R2-1/R2-2 (fold the correction in then), or a unit builds against the contradicted text.

Owner, 2026-12-14: table approved, with an override on R2-5: Fix now (its revisit trigger is met by the R2-1/R2-2 edits to the same sections). Envelope answer: add an "Automatic" option to the chooser.
Override: R2-5 Defer -> Fix now; the contradictions sit in the sections the R2-1/R2-2 fixes rewrite.

Outcomes (plan revised):
- R2-1: fixed — every rail resolve given a preference flags a choice it did not draw, strategy C and straight included; preference_found defined accordingly; motis_trip clears the flag (Decision 6, Conventions, U2, U3).
- R2-2: fixed — notice gated like the hint; key null accepted on any train segment, never resolves over a manual track; great-circle paths clear route_line_lost; app mirrors the clears locally (Decisions 6b, 8, Conventions, U3, U4).
- R2-5: fixed — Decision 6b, Conventions preference_found and U4's "1 line" case corrected.
- R2-3, R2-4: deferred.
- Envelope: "Automatic" tile added to the chooser (Decision 8, U4).

## Round 3 — 2026-12-14, reviewed at ee1d3ba4 (fixes only; Fable reviewer, Opus triager)

No envelope questions.

### R3-1 — The app never refreshes the four line fields after a resolve
- Location: U4 Do 3 and Do 5, Decision 8; flutter_client/lib/src/projects/project_segment_crud_mixin.dart:564-577 (applyResolvedSegment), :487-488 (_pollResolves)
- Trigger: A user picks the Nancy line -> 202 -> the poll applies the resolve through applyResolvedSegment, which copies a fixed field list -> the map redraws, but the hint names the old line, the chooser shows "Automatic" selected and cannot save it, and a lost flag shows no notice, until reload.
- Scores: concrete · wrong-visible · user-visible · cheap · S · local · verified
- Decision: Fix now — D6
- Reason: The file is in U4's Scope; carry the four fields through applyResolvedSegment and add an acceptance case.

### R3-2 — "Automatic" from the dialog row on an edited segment asks to discard the manual track, then discards nothing
- Location: Decision 8 (dialog row), U4 Do 4, Conventions Endpoint (key null)
- Trigger: A user picks a line, edits the track by hand, then saves "Automatic" from the Line row -> discard confirm and force sent -> server 200, choice cleared, manual track kept.
- Scores: plausible · degraded-ux · user-visible · cheap · S · local · verified
- Decision: Defer — D10
- Revisit when: U4 builds the Line row's confirm path (skip the confirm for "Automatic" at no cost), or a user reports a discard prompt after which the manual track stayed.

Owner, 2026-12-14: table approved as is; no fourth round.

Outcomes (plan revised):
- R3-1: fixed — applyResolvedSegment carries the four line fields; local prefer set on save; acceptance case added (U4 Scope, Do 5, acceptance).
- R3-2: deferred.

## Delivery decisions

- 2026-12-15, U2 escalated (X2): on the December France data Paris Est -> Strasbourg has 5 distinct lines (LGV 437.5, via Metz 456.0 and 468.7, via Nancy 476.1 and 500.4 km). Decision 2 offered the two shortest alternatives, both via Metz; Decision 3 labelled the Nancy line "via Nancois-Tronville". R2-3's revisit trigger (a real leg with 4+ lines) is met. Orchestrator ruling under the owner's silent-run delegation, for the owner to confirm: labels use the named station that the most route relations stop at (new `station.routes`, schema 5 still unreleased); alternatives are deduplicated by their label against the default line before the 2 shortest are kept. Measured route counts (France store): Strasbourg 87, Metz 48, Nancy 42, Champagne-Ardenne TGV 32, Lorraine TGV 16, Sarrebourg 14, Lutzelbourg 8, Nancois-Tronville 4. Plan Decisions 2, 3, 4, Conventions (station names) and U2's acceptance revised. Re-split: fix unit U2b on Opus, on top of U2's work, scope widened to the store files.

## Unit U3 review — round 1, 2026-12-15, reviewed at 12733d38 (Fable reviewer, Opus triager)

DELIVERY.md §5 point 3 (stored data, export format). No envelope questions. Table approved by the orchestrator under the owner's silent-run delegation.

### U3-R1-1 — key: null treats a matched train's own track as "the choice is drawn" and replaces it
- Location: api/segments.py:917-920, :966-968, :275-281
- Trigger: A motis_trip verdict keeps route_line_prefer with lost False; a stale session saves "Automatic" -> 202, resolve with params {} -> the rail resolver overwrites the MOTIS track; nothing restores it.
- Scores: plausible · data-loss · silent · expensive · S · local · verified
- Decision: Fix now — D3

### U3-R1-2 — A resolve in flight writes route_line_lost and the preferred line from the choice it loaded, after the choice was dropped
- Location: api/segments.py:229-242, :275-281, :915-920, :959-964, :521-524
- Trigger: A resolve is running; the user dismisses (200) or changes date/train -> the job's token still matches -> the notice returns with nothing chosen, or the dropped line stays drawn.
- Scores: plausible · wrong-visible · user-visible · cheap · S · local · verified
- Decision: Defer — D10
- Revisit when: a segment has route_line_lost True with empty route_line_prefer; a user reports the notice returning after dismissal or a dropped line staying drawn under Automatic; or the U3-R1-1 fix changes which key-null calls take the 200 path.

### U3-R1-3 — "Automatic" re-resolves without the train number
- Location: api/segments.py:966-968
- Trigger: A numbered train whose shape-less MOTIS stops picked the longer line; the user tries a line then saves "Automatic" -> endpoint default drawn.
- Scores: plausible · wrong-visible · user-visible · cheap · S · local · verified
- Decision: Defer — D10
- Revisit when: the U3-R1-1 fix changes key null's params or redraw rule (decide with R1-4), a numbered non-motis train draws the endpoint default after an Automatic save, or R1-4's trigger fires.
- U3-R1-1 outcome: fixed in 68a6ab50 (key null redraws only a relation_uic/relation_endpoints track); test proven failing on 12733d38.

## Unit U3 review — round 2, 2026-12-15, reviewed at 68a6ab50 (fixes only)

No findings; the unit review stops here. U3-R1-2's revisit trigger is met (key null on a motis_trip or strategy C segment now takes the 200 path); revisited with no new evidence, its scores are unchanged: still Defer — D10.

## Integrated review — round 1, 2026-12-15, reviewed at 6a3344b4 (Fable reviewer, Opus triager)

Envelope question: the plan's Scale envelope said labels add at most 3 station lookups per resolve; the code does one per 2 km sample of each labelled stretch. Answered by the orchestrator under the owner's silent-run delegation (recommended option): the envelope is restated as the time bound U2's acceptance measures (no more than 1 s over main; +0.5-0.6 s measured).

Floor flag for the owner: I-R1-1 is F3 with a theoretical trigger, kept as a Guard rather than fixed.

### I-R1-1 — A segment-dialog save silently drops the line choice when stored endpoints have more than 6 decimals
- Location: api/segments.py:515-524; segment_dialog.dart:127-131, :366-369; project_segment_crud_mixin.dart:226-231
- Trigger: Endpoints stored with more than 6 decimals; the user saves the dialog unchanged -> coordinates rounded to 6 decimals compare unequal -> choice cleared, default redrawn, no notice.
- Scores: theoretical · silent-wrong · silent · cheap · S · local · inferred
- Decision: Guard — D4
- Guard: in update_segment, when coords_changed, route_line_prefer is non-empty and the largest endpoint change is under 1e-6 degrees, log a warning naming the segment and the delta; a test asserts it.

### I-R1-2 — Lines are offered for the matched train's stops, but a chosen line is resolved between the segment's own endpoints
- Location: api/segments.py:124-160, :974-977; src/services/overpass_service.py:474-476, :508-513
- Trigger: A shape-less MOTIS match built the lines from the train's stops; the user picks a line -> PUT route-line resolves from the segment endpoints, which snap to other stations -> chosen ids missing -> default drawn with "could not be drawn".
- Scores: plausible · wrong-visible · user-visible · cheap · S · local · verified
- Decision: Defer — D10
- Revisit when: a route-line save on a numbered segment without a matched track ends with route_line_lost true, or R1-4 or U3-R1-3 is taken up (decide the three together: which stops or params the route-line resolve uses).


- I-R1-1 outcome: guard added in 3015a98b (warning log + 3 tests; proven failing without the log line).
- I-R1-2 and the German label coverage: follow-up issue #784 (labels); I-R1-2 stays deferred.

## Delivery

Owner instruction 2026-12-15: "run silently" — the split was shown, then dispatched; review tables approved by the orchestrator strictly by docs/REVIEW.md.

| Unit | Goal | Route | Rule | Attempts | Escalated | Verified first time | Findings traced |
|---|---|---|---|---|---|---|---|
| U1 | Rail store: station names (schema 5) | Sonnet | — | 1 | — | yes | R1-7 |
| U4 | App: hint, notice, chooser | Sonnet | — | 1 | — | yes | R1-1, R1-3, R2-2, R3-1 |
| U2 | Resolver: lines, labels, preference, stops | Opus | S2 | 1 | X2 → re-split (U2b) | no (escalated) | R1-6, R2-1, R2-3 |
| U2b | Labels by best-served station; distinct ways (scope widened to store files) | Opus | S2 | 1 | — | yes | Delivery decisions |
| U3 | Segments: fields, endpoint, keep the choice | Opus | S4 | 1 | — | yes | R1-2, R1-3, R1-8, U3-R1-1..3 |
| U3-fix | key null never re-resolves a non-relation track | Opus | S4 | 1 | — | yes | U3-R1-1 |
| I-guard | Warn when a sub-1e-6 endpoint change clears a choice | Sonnet | — | 1 | — | yes | I-R1-1 |

Notes:
- U1 edited three tests pinning schema 4 outside its named test files (X3); Scope widened after the fact.
- U2 escalated on real data (5 lines on Paris Est -> Strasbourg); plan Decisions 2, 3, 4 revised (orchestrator ruling, owner to confirm).
- Checks on the integrated branch (6a3344b4): full pytest 9783 passed, 41 skipped (one git-dependent test deselected in the container); flutter analyze clean and flutter test 3500 passed (U4 verification; flutter untouched since); route corpus 12 rail legs pass on rebuilt December stores; Paris Est -> Strasbourg +0.5-0.6 s over main.
