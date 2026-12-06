# Photo upgrade: carry the review across scans — Plan for #657

## Problem

When a new "Upgrade photos from Immich" scan reaches `ready`, it deletes the
person's earlier scans of that trip, and their review goes with them. Their
rejections survive: the new scan carries them. Their ticks and "Choose
another" picks do not.

Two kinds of loss follow:

1. **A partly read scan.** If Immich, or a proxy in front of it, fails on and
   off during a scan, some album photos cannot be read. The trip photos they
   matched show "No match". The earlier review, which had those matches, is
   already gone. Scanning again restores the matches, but not the picks.
2. **Any rescan.** A person who unticked a confident match, ticked a medium
   one, or chose another album photo finds every one of those choices reset
   by the next scan, even one that read every photo.

The scan's "is Immich down?" rule, a control fetch of an already read
thumbnail, cannot tell an intermittent outage from a working Immich. Rounds
3–6 of the #33 review (INT-R3-1 … INT-R6-1 in
`docs/reviews/IMMICH_ALBUM_UPGRADE_PLAN.md`) alternated between two errors
when tuning that rule. The owner ruled that only a design change ends that
class of bug: keep the earlier review until the person accepts a scan with
unread photos, or carry ticks and picks across scans. Issue #657 meets
INT-R6-1's fourth revisit trigger, because it changes the rule that replaces
the earlier review.

## Current state

- `src/photo_upgrade/scan_job.py` `_match`, l. 832–937. It matches the trip's
  photos against the album's fingerprinted photos, excluding the rejected
  pairs that `_earlier_rejections` reads. In **one transaction** that opens
  with the write that makes the scan `ready`, it:
  - re-reads the earlier rejections and reconciles the late and lifted ones;
  - writes the suggestions, with `selected = proposed and confidence high`
    (plan #33 D2);
  - deletes the person's earlier scans of the trip, except those whose apply
    is pending or running (D8).
- `_earlier_rejections`, l. 731–790. It walks the person's earlier scans of
  the trip, newest first; the newest scan with an opinion on a pair decides.
  This is the precedent for every rule below.
- `models/project_db.py` `DBPhotoUpgradeSuggestion`, l. 838–876. Its review
  state is `state`, `selected` and `asset_id`. A pick is the row's `asset_id`
  overwritten, with state `proposed`, confidence `high` and `selected` true
  (`api/photo_upgrade.py` PATCH, l. 550–694). **Nothing records that the
  asset was chosen by the person rather than the matcher.**
- `DBPhotoUpgradeAsset.fetch_failed`, l. 831, marks an album photo the scan
  listed but could not read. Such photos are never offered to the matcher.
- Tests: `tests/test_photo_upgrade_scan_job.py`, which covers replacement and
  rejection carry-over (l. 423–769, 1936–2019); `tests/test_photo_upgrade_api.py`;
  `tests/test_photo_upgrade_tables.py`.

## Decisions

- **D1 — Carry ticks and picks (option 2 of #657).** *Orchestrator default
  under the owner's delegation of 2026-12-06, owner to confirm.* A new
  scan's suggestions inherit the person's review from their earlier scans,
  the way rejections already do. The earlier review is still replaced when
  the scan is ready.
  *Ruled out:* option 1, keeping the earlier review until the person accepts
  a scan with unread photos. That needs a new state, a new choice in the
  client and a rule for which review applies meanwhile. It also only protects
  partly read scans: a rescan that reads everything still resets every
  choice, which is loss 2 above.
- **D2 — Record that a person chose an asset.** Add
  `photoupgradesuggestion.chosen` (boolean, not null, server default false).
  The PATCH sets it to true whenever `asset_id` changes the row's asset,
  including the D5 "Choose another" on an applied row. A carried pick (D3 C1)
  stays `chosen`. Nothing ever sets it back to false: a later pick replaces
  the asset and is still a pick, and a rejection makes the row `rejected`,
  which takes it out of the carry anyway.
  *Ruled out:* inferring a pick from `confidence == high` and the alternatives
  list. A confident match the matcher made and one the person chose look the
  same.
  The same goes for ticks. Add `photoupgradesuggestion.selected_by_person`
  (boolean, not null, server default false). It is true when the row's tick
  is the person's own call, false when it is the matcher's default. Who sets
  it, row by row:
  - **PATCH, true:** every request on a row that leaves it with a tick the
    person decided: a tick or untick, a pick (D2's `chosen`), a reject (the
    row is unticked; harmless, a rejected pair never carries) and an
    unreject (`rejected: false`, which leaves the row unticked unless the
    request ticks it). The PATCH branch that writes no `selected` sets it
    too, so an unreject is covered.
  - **Bulk `all`, true** on the rows it ticks: the person ticked rows the
    matcher left unticked.
  - **Bulk `failed`, false** on the rows it puts back. "Retry failed" moves
    failed rows back to `proposed`, ticked, as it always has (#33; the
    client says so). Those ticks are the retry's, not a per-row call, so
    they read as the matcher's default: a later rescan gives each such row
    the new scan's default tick. That can only drop a tick the person made
    before the apply, never keep one they did not make (reviews U1-R1-1,
    U1-R2-1).
  - **Bulk `none`, true** on every `proposed` row of the scan, ticked or
    not: after "Clear selection" nothing should come back ticked by itself.
    Its `update` widens from `selected == True` to every `proposed` row; the
    resulting ticks are the same.
  - **Bulk `confident`, false** on the rows it ticks: "Select all confident"
    re-applies the matcher's own rule (high is ticked), so it restates the
    default rather than making a per-row call (review R3-1). A low row the
    person ticked by hand is not touched by it and keeps its flag.
  - The scan's own default never sets it. A carried tick keeps it (D3), so
    the origin of a tick survives any number of rescans.
  *Ruled out:* inferring the person's tick from `selected != (confidence ==
  'high')`. Confidence changes between scans with which album photos were
  read, so a carried untick on a row rescanned as `low` looks like the
  default, and a third scan that rates it `high` ticks it again (review R2-1).
- **D3 — The carry rules.** For each trip photo of the new scan (photo key
  `kind:id:uuid`), the earlier row is the photo's row in the newest earlier
  scan that has one. Order by `created_at`, then `id`, as in
  `_earlier_rejections`. Only a row in state `proposed` or `failed` with an
  asset carries. Rows that are `applying`, `stale`, `applied`, `rejected`,
  `no_match` or `already_original` do not. An applied photo has a new uuid,
  so its key does not reach the new scan anyway. Call the earlier row's asset
  **A**.
  - **C1, a pick.** If the earlier row is `chosen`, A is in the new scan's
    album listing (a `photoupgradeasset` row of the new scan, read or not),
    and the pair is not rejected (D4), the new row becomes `proposed` with
    asset A, confidence `high`, the earlier `selected`, and `chosen`.
    Whatever the matcher found is replaced, and its proposal stays among the
    alternatives.
  - **C2, unread.** If the earlier row is not chosen and A is listed in the
    new scan but `fetch_failed`, the new row becomes `proposed` with A, the
    earlier confidence and the earlier `selected`. The matcher could not
    judge A this time, so the last judgement that could stands. This is what
    ends loss 1. The tick follows "whose tick it is" below, like C3: the
    earlier `selected` when it was the person's, else the default for the
    carried confidence (review R3-2), with one change: when the tick was
    not the person's, A is carried as `low` and unticked. The earlier
    confidence was made by a scan that may not have read A's rivals, and the
    new scan cannot tell whether it read one (a rival over MAX_SCORE leaves
    no trace in the match result), so a default tick never survives an
    unread rescan. The row keeps A, which still ends loss 1; a proposal the
    new match made comes first among the alternatives (integrated reviews
    I1-1, I2-1, I3-1; orchestrator default, owner to confirm).
  - **C3, the same match.** If the earlier row is not chosen and the new
    match proposes the same A, the new row keeps the person's tick, so an
    untick or a tick survives. Its score and confidence are the new scan's.
  - **Whose tick it is.** The earlier row's `selected` is the person's when
    the row is `chosen` or `selected_by_person` (D2). Then the new row takes
    that `selected` and `selected_by_person = true`. Otherwise the tick was
    the matcher's default (#33 D2: confident rows are ticked, rows to check
    are not), and the new row takes the new scan's default with
    `selected_by_person = false`. Without this, an untouched high row that
    the rescan rates `low` would arrive ticked, and Apply takes every ticked
    row whatever its confidence (review R1-2).
  - Otherwise the new scan's own result stands. That covers A missing from
    the album, A read but no longer the best match, and the matcher
    proposing another asset while A was read.
  - A carried row's `asset_*` sizes and mime come from the new scan's asset
    row for A. They come from the listing, so they exist for unread photos
    too.
- **D4 — Rejections still win.** The carry runs after the rejection handling
  that is already in the transaction, and never carries a pair in `still` or
  `late`. A carried pick or proposal of a rejected pair does not happen: the
  row keeps its rejection. The precedence is unchanged: rejection, then
  carry, then the matcher.
  The test is on the pair (photo key, A), never on the row's state. When the
  person rejected another asset A′ for the same photo and the matcher found
  nothing else, the existing code makes the row `rejected` with A′; C1 and C2
  still apply to it, because (key, A) is not rejected, and replace that row.
  Gating on the row's state instead would lose exactly the pick made with
  "Choose another" after a rejection, which the client offers on rejected
  rows (review R1-1).
- **D5 — Read inside the ready transaction.** The earlier rows are read inside
  `_match`'s one transaction, after `_hold`, exactly as `still` is. A tick or
  pick the person makes on the earlier review while the new scan matches is
  then either carried, or it lands on a scan the transaction deletes.
  *Ruled out:* reading before the match. A pick made during matching would be
  lost, which is the U9-R2-1 class.
- **D6 — Nothing else moves.** No API response change, no client change, and
  no change to the control-fetch rule. The client keeps showing the
  unreadable count. With carry, that count no longer costs the review. The
  control rule could later be simplified, but it is out of scope here.

## Review envelope

REVIEW.md defaults apply (SQLite only, per the owner's 2026-09-28 envelope
note). Concurrency: as today, one RQ worker runs the scan. The person's PATCH
requests on the earlier review run concurrently with the ready transaction,
and D5 handles that race as `still` does.

## Boundaries crossed

- **Schema:** one additive Alembic migration adding two columns to
  `photoupgradesuggestion`: `chosen` and `selected_by_person`, booleans, not
  null, server default false. Existing rows read as neither chosen nor
  ticked by the person, so a pick or tick made before the deploy is treated
  as the matcher's: a rescan proposing the same asset gives it the new
  scan's default tick, and a pick whose asset the matcher does not propose
  again is not carried. That is no worse than today, where a rescan drops
  every pick and tick. The downgrade drops both columns.
- **API contract:** none. `chosen` is not exposed.
- **Stored data:** none rewritten.
- **Export format:** none. Scans are not exported.

## Conventions

- The migration follows `alembic/versions/c5a1e8d27f40_add_photo_upgrade_scan_rejected_pairs.py`.
  Check that `alembic heads` shows one head after it is added (two sessions
  can race to the same head).
- Server tests need file-backed SQLite for anything concurrent, not
  StaticPool (see `tests/test_photo_upgrade_scan_job.py`'s existing
  fixtures).
- The commit that changes the carry carries
  `Release-Note: Rescanning an Immich album for photo upgrades now keeps your ticks and "Choose another" picks, and keeps earlier matches for album photos the new scan could not read.`

## Open decisions

None. D1 is an orchestrator default, to be confirmed by the owner. The
delivery does not wait on it.

## Execution units

### Wave 1

#### U1 — Record picks

- **Goal:** a suggestion row records whether its asset, and its tick, were chosen by the
  person.
- **Scope:**
  - `models/project_db.py`
  - `alembic/versions/<new>_add_photo_upgrade_suggestion_chosen.py` (new)
  - `api/photo_upgrade.py`
  - `tests/test_photo_upgrade_api.py`
  - `tests/test_photo_upgrade_tables.py`
- **Context:**
  - This plan's D2 and Boundaries crossed.
  - The PATCH route `update_photo_upgrade_suggestion` (l. 550–694).
  - Example to follow: the `rejected_pairs_json` migration
    (`c5a1e8d27f40`) and its test in `tests/test_photo_upgrade_tables.py`
    (l. 305).
- **Do:**
  1. Add `chosen: bool = sqlmodel.Field(default=False, sa_column_kwargs={"server_default": sa.false()})`,
     or the repo's existing boolean-default idiom, to
     `DBPhotoUpgradeSuggestion`.
  2. Add the migration: add the column with the server default, and drop it
     on downgrade with `batch_alter_table`.
  3. In the PATCH, when `body.asset_id` changes the row's asset (the first
     branch, including the applied-row D5 case), add `chosen=True` to
     `values`. No other branch changes it.
  4. Add `selected_by_person` the same way, and set it exactly as D2's
     list says: true in every PATCH that changes a row (tick, untick, pick,
     reject, unreject); in the bulk select route
     (`select_photo_upgrade_suggestions`, l. 735–770), true for `all` and
     `none` (widen `none` to every `proposed` row), false for `confident`
     and `failed` on the rows they tick.
  5. Tests:
     - A PATCH with a new `asset_id` sets `chosen`. A tick, a reject, an
       unreject, or choosing back the same rejected asset does not set it on
       a row that was not chosen.
     - A PATCH tick, untick, pick, reject and unreject each set
       `selected_by_person`. Bulk `all` and `none` set it on the rows D2
       names; `confident` clears it on the rows it ticks and leaves a
       hand-ticked low row's flag alone; `failed` leaves each row's flag as
       it was.
     - The migration adds both columns with a false default to existing rows,
       and the downgrade removes them.
     - A new row defaults to false on both.
- **Acceptance:**
  - `uv run python -m pytest tests/test_photo_upgrade_api.py tests/test_photo_upgrade_tables.py -q`
    passes.
  - `uv run alembic heads` shows one head.
  - The full suite passes. Run it in a Linux container if Smart App Control
    blocks osmium or `pillow_heif` on Windows.
- **Out of scope:** the carry (U2); exposing `chosen` in the API.
- **Latitude:** local design.
- **Escalate if:** the repo has two Alembic heads; an existing test must change
  to pass; a file outside Scope must change (X3).
- **Depends on:** —

### Wave 2

#### U2 — Carry ticks and picks into a new scan

- **Goal:** a scan that reaches `ready` inherits the person's ticks and picks,
  and the earlier proposals of album photos it could not read, as D3 says.
- **Scope:**
  - `src/photo_upgrade/scan_job.py`
  - `tests/test_photo_upgrade_scan_job.py`
- **Context:**
  - This plan's D3–D6.
  - `_match` and its one-transaction comment (l. 863–931).
  - Example to follow: `_earlier_rejections` (newest earlier scan decides,
    read in the transaction) and its tests (l. 423–769). Write the new
    reader in the same shape.
- **Do:**
  1. Add `_earlier_review(sess, scan) -> Dict[str, _Earlier]`: for each photo
     key, the newest earlier scan's row in state `proposed` or `failed` with
     an asset, as `(asset_id, selected, confidence, chosen)`. Same scan set
     and ordering as `_earlier_rejections`.
  2. In `_match`'s transaction, after `still` and `late` are known, read
     `earlier = _earlier_review(sess, scan)` and the new scan's listed asset
     rows (all, read or not). While building each suggestion, after the
     existing rejection overrides, apply C1, then C2, then C3, to every row
     whose carried pair (key, A) is not in `still` or `late`, including a
     row the overrides made `rejected` for another asset (D4). Set `chosen`
     on C1 rows. Decide the carried tick with D3's "whose tick it is" rule.
     For a carried asset, take the `asset_*` values from that asset's row.
  3. Log at INFO the number of rows carried by each rule.
  4. Tests, each on top of the existing fixtures:
     - **C1:** a pick survives a rescan. It is ticked or not as it was, it is
       `chosen`, and the matcher's proposal for that photo is not applied.
     - **C1 refused:** a pick whose asset is no longer in the album is not
       carried. Neither is a pick whose pair was rejected on a later scan.
     - **C2:** an earlier proposal whose asset is unread in the new scan is
       carried, with its earlier tick. This is the #657 scenario: the new row
       would otherwise be "No match". When the tick was the matcher's, A is carried
       `low` and unticked, whatever the new scan read (I1-1, I2-1, I3-1).
     - **C1 after a rejection:** the person rejects A′, picks B with "Choose
       another" on that row, and rescans; the matcher finds nothing but A′.
       The new row is B, `proposed`, `chosen`, not "You turned this one
       down" (R1-1).
     - **C2 after a rejection:** A′ rejected on scan 1, scan 2 proposes A,
       scan 3 cannot read A. The new row keeps A (R1-1).
     - **C3:** an untick, and a tick of a medium-confidence row, survive a
       rescan that proposes the same asset.
     - **C3, an untouched row:** an earlier high row, ticked by default and
       never touched, that the rescan proposes again as `low` arrives
       unticked; an earlier low row, unticked by default, that the rescan
       rates high arrives ticked (R1-2).
     - **Bulk actions across a rescan:** after "Select all confident", a
       row the rescan rates `low` arrives unticked (R3-1); after "Clear
       selection", a row the rescan rates `high` arrives unticked.
     - **An unreject across a rescan:** the person rejects then unrejects a
       confident match; a rescan proposing it as `high` keeps it unticked
       (R3-2).
     - **An untick across three scans:** the person unticks a high row;
       scan 2 rates it `low`, scan 3 `high`. It is unticked after both, and
       `selected_by_person` stays true (R2-1).
     - **No carry:** an earlier proposal whose asset was read and not proposed
       again gives way to the new match.
     - The newest earlier scan decides when two earlier scans disagree.
     - A tick made on the earlier review during the match is carried. Use the
       existing during-the-match test pattern
       (`test_a_rejection_made_during_the_match_is_carried`).
     - Rejections are unchanged. The existing carry-over tests pass
       unmodified.
- **Acceptance:**
  - `uv run python -m pytest tests/test_photo_upgrade_scan_job.py tests/test_photo_upgrade_api.py -q`
    passes.
  - The full suite passes.
- **Out of scope:** the control-fetch rule; client changes; carrying anything
  for applied rows.
- **Latitude:** local design.
- **Escalate if:** an existing test must change to pass; the carry cannot be
  read inside the ready transaction; a file outside Scope must change (X3).
- **Depends on:** U1.

## Definition of done

- A rescan keeps the person's picks (when the asset is still in the album and
  not rejected) and their ticks on matches the new scan proposes again.
- A trip photo whose earlier match is an album photo the new scan could not
  read keeps that match instead of showing "No match".
- Rejections behave exactly as before.
- `photoupgradesuggestion.chosen` and `selected_by_person` exist, set only by a pick and by the person's ticks, with a single
  Alembic head.
- Tests above added and passing; full suite and CI green; graphify updated
  after merge.
