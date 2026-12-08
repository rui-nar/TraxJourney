# Review ledger — Say what a plan limit left out, and offer the upgrade (#716)

Subject: docs/plans/LIMIT_FEEDBACK_PLAN.md
Envelope: the plan's "Review envelope" section, plus REVIEW.md defaults

## Round 1 — 2026-12-08, reviewed at b71fa801

Triage approved by the orchestrator under the owner's delegation of
2026-12-07. Decided by the orchestrator straight from the REVIEW.md table,
without a triager run: every decision below follows from the finding's own
scores.

Envelope questions, answered by the orchestrator:

- *Is the period after the import screen has closed, while fetches still
  run, inside the envelope?* Yes. Written into the envelope.
- *Is losing the left-out counts on a server roll-back acceptable?* Yes;
  the photos themselves are unaffected and a re-sync fetches them.
- *Must a screen opened by deep link, with no trip screen beneath it, show a
  refusal?* Yes: each dialog handles its own refusal (Decision 8).
- *Does every refusal stop an import?* Only account-level ones (`projects`,
  `storage`). A `trip_days` refusal is per step and the run continues.
- *May any member of a trip learn that the owner's storage is full?* Yes;
  a 402 on that trip already tells them.

### R1-1 — Nothing tells the app that the background fetches have finished
- Trigger: a user imports a Polarsteps trip whose photos tip storage over → the app reads the left-out count while fetches are still running and reports a complete import
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=costly, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decisions 3 and 4 — a `queued` row per fetch and a summary route with `pending`)

### R1-2 — Every existing writer of the photo-order record erases the left-out counter
- Trigger: a user reorders or uploads a photo on a memory with photos left out → the writer rebuilds the record from its four literal keys and the count is gone
- Scores: trigger=concrete, impact=silent-wrong, detect=silent, later=costly, fix=M/cross-cutting, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 3 — a table of its own, `photo_fetch`; the counter in `photo_order_json` is ruled out)

### R1-3 — Storage met during the photos never produces a 402 the app can turn into an upgrade sheet
- Trigger: a user's import is accepted with 202s and dropped in the background → the app has no refusal body to build the sheet or the recommended plan from
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 4 — the summary carries a `quota` object shaped like a 402 body; Decision 5 — a check at the door)

### R1-4 — A listener mounted with the trip screen opens the sheet under dialogs that pop their own route
- Trigger: a user saves a segment that is refused → the dialog pops, the input is lost and the sheet opens on a route the pop may also close; several refusals in one save stack sheets
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=M/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 8 — each dialog takes its own refusal through one shared helper; no global listener)

### R1-5 — The server's message, written to the payer, is shown to a companion
- Trigger: a companion is refused on the owner's trip → reads "your plan covers …" in the dialog or the import summary
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 2 and the Conventions — wording for a non-payer is composed by the client from `resource`, `limit`, `used`)

### R1-6 — U4's scope leaves out dialogs that can be refused
- Trigger: the U4 implementer follows the scope → the person, encounter and GPX dialogs, the settings screen and the photo-upgrade screen keep the raw error
- Scores: trigger=concrete, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D7)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: U4 scope and acceptance name every dialog)

### R1-7 — The cached trip payload would serve a stale counter
- Trigger: a fetch is dropped after the trip payload was cached → the app reads the old count
- Scores: trigger=plausible, impact=silent-wrong, detect=silent, later=cheap, fix=S/local, confidence=likely
- Decision: Guard (D9)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: moot by redesign (plan: the summary route is its own uncached read, `Cache-Control: no-store`)

### R1-8 — A re-sync counts the same left-out photo twice
- Trigger: a user re-syncs a memory whose photos were left out and storage is still full → the counter adds the second refusal to the first
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 3 — a re-sync deletes the memory's rows first; a late task finds no row)

### R1-9 — A refusal on a screen opened by deep link has no listener beneath it
- Trigger: a user opens trip settings by link and edits the dates → refused, nothing is shown
- Scores: trigger=plausible, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=likely
- Decision: Defer (D10)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: moot by redesign (plan: Decision 8 — no listener; U4 acceptance covers the settings screen as the only route)

### R1-10 — The pending-sync dialog keeps going after a refusal
- Trigger: a user over plan runs the pending sync → every remaining memory is posted and refused, each shown as raw text
- Scores: trigger=concrete, impact=wrong-visible, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Fix now (D6)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: fixed (plan: Decision 6 and U5 Do 6 — the same stop rule, and uploads check their status)

### R1-11 — The journal half of the counter has no caller
- Trigger: none in a first-party client: no client fetches journal photos by URL
- Scores: trigger=theoretical, impact=maintainability, detect=user-visible, later=cheap, fix=S/local, confidence=verified
- Decision: Reject (D11)
- Revisit when: —
- Guard: —
- Override: —
- Outcome: journal fetches removed from the plan's scope (Decision 3)
