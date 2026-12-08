# Review ledger — Share links: link previews and a guest prompt (#712)

Subject: docs/plans/SHARE_PREVIEWS_PLAN.md
Envelope: the plan's "Review envelope" section, plus REVIEW.md defaults

## Round 1 — 2026-12-08, reviewed at 6f390f9d

Triage approved by the orchestrator under the owner's delegation of 2026-12-07.
Decided by the orchestrator straight from the REVIEW.md table.

Envelope questions, answered by the orchestrator: the card bypasses the tile
machinery (no pre-render, its own lock); a Redis worker refreshing tiles in
another process is inside the envelope and the card no longer depends on that
refresh; the image address carries a version so apps that cache by address
fetch it again after a rename, and the policy sentence covers renames and, for
a link to one memory, that memory's name; `FRONTEND_ORIGIN` unset or wrong is
the operator's configuration, outside the envelope and documented.

### R1-1 — The card bakes in the name and dates, but a rename or a date change never clears it
- Trigger: an owner renames a shared trip or changes its dates → the page's title follows within 60 s but the image keeps the old name and dates
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7 — the card is cached by a hash of name, date line and features; the image address carries a version)

### R1-2 — With a Redis worker, the card is redrawn from the API process's never-expiring feature cache
- Trigger: on a deployment with a worker, an owner edits an activity after the card was fetched → the next fetch redraws the old route and caches it until the API restarts
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=cheap, fix=M/shared, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7 — features are built directly from the trip on each request, never through `get_or_build_features`)

### R1-3 — Revoke evicts caches before its commit, so a request in between re-caches the revoked link for 60 s
- Trigger: an owner revokes a link while a robot fetches the page or the image between the eviction and the commit → the revoked link serves tags and a fresh card for up to 60 s and the file stays on disk
- Scores: trigger=plausible, impact=security, detect=silent, later=cheap, fix=S/shared, confidence=verified
- Decision: Fix now (D3)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7a — evictions after the commit in both revoke handlers; closes the same window for the existing share routes)

### R1-4 — Drawing the card under the tiles' lock makes it wait for the whole tile pre-render
- Trigger: a robot fetches the image of a long trip on a cold process → the request blocks on the lock until the pre-render ends, the robot times out, the paste shows no image
- Scores: trigger=concrete, impact=wrong-visible, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7 — own lock, no pre-render started; acceptance asserts both)

### R1-5 — The shell route put a full trip load before the first byte, and did not say the handler must be sync
- Trigger: a guest opens a large shared trip with a cold cache → the HTML waits for every polyline; written `async def`, every other request stalls
- Scores: trigger=concrete, impact=degraded-ux, detect=silent, later=cheap, fix=S/local, confidence=inferred
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 1 — light lookup, plain `def`)

### R1-6 — The date line was undefined for an ongoing trip, inferred dates and an unparseable date
- Trigger: an owner shares a trip in progress (start set, no end) → the description and card show whatever the implementer guesses, or the page raises
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 3 — one `date_line` rule; Decision 1 — any failure building tags serves the unchanged shell)

### R1-7 — The title replacement could treat the trip name as a regex replacement template
- Trigger: an owner names a trip with a backslash and someone opens its link → with `re.sub` and a string replacement the page answers 500 or rewrites the name
- Scores: trigger=plausible, impact=wrong-visible, detect=logged, later=cheap, fix=S/local, confidence=inferred
- Decision: Defer (D10)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: done anyway while rewriting Decision 1 (replacement by slicing; a backslash case in U2's acceptance)

### R1-8 — The card's fonts have no CJK, Thai or Arabic glyphs
- Trigger: an owner whose trip name is in Japanese shares the link → the image shows the name as boxes
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=inferred
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 5 — the name is left off the card when the fonts cannot draw it; orchestrator default, owner to confirm that no CJK font is shipped)

### R1-9 — Deleting a shared trip leaves the card on disk
- Trigger: an owner deletes a trip that still has a share link → `data/tiles/<token>/` with the card (name, dates, outline) is never removed
- Scores: trigger=concrete, impact=maintainability, detect=silent, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 7a — `delete_project` clears both tokens' directories after its commit)
