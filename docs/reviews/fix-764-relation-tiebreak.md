# Review ledger — Route relations: break near-ties on length (#764)

## Round 1 — 2026-12-14, reviewed at b5b30eca (fix/764-relation-tiebreak against origin/main; Fable reviewer, Opus triager)

Envelope questions raised (to the owner):
- When two legitimate lines join the same two stations and no intermediate stops are used, is "the shorter line" the intended answer, or is such a leg unknowable? (R1-2, R1-5, and whether the R1-1 bump may move existing legs between lines.)
- Is Overpass-backed production inside the envelope for the 100-candidate ceiling, which was sized on local France/Germany stores?

### R1-1 — RESOLVER_VERSION is not bumped, so the fix never reaches rail segments already drawn on the wrong line
- Location: src/jobs/route_jobs.py:72; cause at src/services/overpass_service.py (_best_relation_geometry, _route_relation_segment)
- Trigger: A user with a Hamburg -> Munich segment drawn through Berlin opens the trip after release -> it still shows the Berlin line: stamped version 1, constant still 1, the sweep skips it.
- Scores: concrete · silent-wrong · silent · cheap · S · shared · verified
- Decision: Fix now — D3
- Reason: The diff changes the polyline for unchanged segments, which is the bump test in route_jobs.py:58-63. The owner's tie-break answer should be in before the bump ships.
- Outcome: fixed (RESOLVER_VERSION 1 -> 2).

### R1-3 — Among relations on the same line, the tie-break now prefers the one that stops short of the station
- Location: src/services/overpass_service.py (_best_relation_geometry, min key (length, ends))
- Trigger: A user resolves a leg whose stations have two relations over the same track, one ending a few hundred metres short -> the shorter, truncated one wins and the line starts up to 0.5 km from the station.
- Scores: concrete · cosmetic · user-visible · cheap · S · local · inferred
- Decision: Fix now — D7
- Reason: Introduced by the diff; a length tie band, then ends, removes it.
- Outcome: fixed (lengths within 1 km or 1 % of the shortest are one line; ends decide among them).

### R1-2 — The tie-break picks the shortest line even when the leg's intermediate stops say the train took the other one
- Location: src/services/overpass_service.py (_resolve_rail hands strategies only the end stops)
- Trigger: A user adds a Copenhagen -> Odense train calling at Roskilde; MOTIS has no shape, its stops go to get_rail_geometry -> drawn via Koege Nord, 12 km from Roskilde.
- Scores: plausible · wrong-visible (triager corrected from silent-wrong) · user-visible · cheap · M · shared · verified
- Decision: Defer — D10. **Floor flag:** scored silent-wrong (F3) by the reviewer, it would be Fix now under D3.
- Reason: The old code ignored the stops too (it chose on tens of metres of end noise); a gap that existed before, not one the diff opened.
- Revisit when: a user reports a train drawn away from a stop it calls at, or the owner says intermediate stops should choose between lines.

### R1-4 — Strategy B still scores only the ten lowest relation ids, and Hamburg -> Munich now depends on it
- Location: src/services/overpass_service.py (_via_train_relations_endpoints); config/route_corpus.yml
- Trigger: An OSM change pushes the direct relation out of the ten lowest common ids; the monthly gate runs -> Hamburg -> Munich FAILs and the extract is refused.
- Scores: plausible · wrong-visible · logged · cheap · S · local · inferred
- Decision: Defer — D10
- Reason: Unchanged by the diff and caught by the gate. Note: the new comment on _MAX_RELATION_CANDIDATES wrongly says each candidate costs a geometry fetch (it is one query for all ids).
- Outcome: deferred; the wrong comment, written in this diff, was corrected with the R1-1/R1-3 fixes.
- Revisit when: the gate fails Hamburg -> Munich for this reason, or a measured common set shows correct relations past the tenth id.

### R1-5 — The Copenhagen -> Odense corpus leg now requires one of two legitimate lines
- Location: config/route_corpus.yml (via Koege Nord)
- Trigger: A monthly OSM refresh tips the tie back to the Roskilde line; the gate runs -> "via Koege Nord" FAIL and the extract is refused, though the Roskilde line is correct.
- Scores: plausible · maintainability · logged · cheap · S · local · inferred
- Decision: Defer — D10
- Reason: Depends on the owner's tie-break answer.
- Revisit when: the gate fails Copenhagen -> Odense on the Koege Nord via point, or the owner says either line is acceptable.

Approved by the owner, 2026-12-14 ("table approved"), including R1-2's re-score.

Owner's answers to the envelope questions:
- The 100-candidate ceiling also holds for Overpass-backed production: yes.
- Several legitimate lines between the same stations: the owner asked for a proposal to let the user choose the line. Until that ships, the shorter line is the default.
