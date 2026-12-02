# Train lookup: say when the date is before the timetable data — Plan for #669

## Problem

A train segment dated before the start of Transitous's timetable data cannot
be resolved, and the user is told the wrong reason. Seen on the VPS,
2026-12-02, segment `eb03cf21…` (ICE 75, Hamburg Hbf, 2026-08-24):

```
train lookup failed: 'ice 75' not on the 2026-08-24 departure board at Hamburg Hauptbahnhof
seg=… train lookup failed (train='ice 75'): Train 'ice 75' not found departing Hamburg Hauptbahnhof on 2026-08-24 — degrading to straight-line geometry
```

ICE 75 does run from Hamburg Hbf. Live Transitous, queried the same day:

| `/stoptimes` request at Hamburg Hbf | Result |
|---|---|
| forward from `2026-08-24T00:00Z` | 500 entries, the **first on 2026-11-01** |
| forward from `2026-12-03T00:00Z` | 500 entries from 2026-12-03, ICE 75 among them |
| backward (`arriveBy=true`) from `2026-08-25T00:00Z` | **0 entries** |
| backward (`arriveBy=true`) from `2026-12-04T00:00Z` | entries |

Transitous holds only its current feeds, which start around 2026-11-01. So
**no** train dated before then can be matched. Most segments are entered after
the trip, so this affects most past train segments. The message
"Train 'ice 75' not found departing …" is stored in `route_error`, and the app
shows it verbatim in brackets. The user reads it as a typo in the train
number, or a train that didn't run.

Scope, as decided by the owner on 2026-12-02: **report the real cause only**. No
other-day fallback, no change to the geometry the segment ends up with.

## Current state

- `src/services/hafas_service.py:_iter_trip_ids` scans the departure board for
  the requested service day. It returns early when the first page is empty
  (`if not entries: return`), or when an entry is already past the day's end
  (`when >= end`). On a pre-data date the first entry is weeks later, so it
  yields nothing.
- `get_train_route` then sees `tried == 0` and raises
  `HafasError(f"Train {name!r} not found departing {anchor['name']} on {date}")`,
  logged as WARNING `train lookup failed: %r not on the %s departure board at %s`.
- `api/segments.py:121-128` catches the `HafasError` and stores
  `route_error = f"Train lookup failed: {exc}"[:200]`, sets
  `route_hafas_failed = True`, and falls back to OSM geometry. That path stays
  as it is.
- Tests: `tests/test_motis_train_route.py` (`_Motis` fake: it serves
  `boards` in order and repeats the last one) and
  `tests/test_hafas_service_logging.py::TestTrainNotOnTheBoard` (patches
  `_iter_trip_ids` to `iter([])`).

## Decisions

- **D1 — Tell the two cases apart with one backward board probe.** The board
  scan reports whether *any* rail departure fell inside the service-day
  window, and the first entry after it. Only when no departure fell inside
  the window **and** the board did show a later departure, `get_train_route`
  makes one more `/stoptimes` request: `arriveBy=true`, `time` = window end,
  `n=1`, the same `stopId`, `radius` and `mode`. Zero entries means the feed
  has rail data at this station after the day but none on or before it, so
  the date is before the timetable data. Any entry means the station simply
  had no matching departure, so the existing "not found" message stands.
  Verified live (table above).
  An **empty forward board** (no rail departure at all from the requested day
  on) gets no probe and keeps the existing "not found" message. That is what a
  start pin more than 2 km from any indexed rail station produces, and the
  date is not the cause there (review R1-1).
  *Ruled out:* calling it outside the data whenever the first board entry
  falls after the day. A seasonal or weekend-only line legitimately has empty
  days, sometimes months of them, and would be mislabelled. Also ruled out:
  probing on every not-found. Cheap as it is, it adds a request when the day
  had departures but none matched, which is the common typo case and needs
  no probe (`test_stops_paging_once_the_board_runs_past_the_service_day`
  asserts one `/stoptimes` call).
- **D2 — Name the first date that has data, when we already have it.** The
  forward scan's first entry is the earliest data at that station. It costs
  nothing extra, so the message includes it, as a local date in the anchor's
  timezone. Since D1 only reports a pre-data date when that later entry
  exists, the message always has the date.
- **D3 — Same exception type, new message.** It stays a plain `HafasError`.
  Every caller treats all `HafasError`s alike, and nothing would branch on a
  subclass. The message (it reaches `route_error`, which has a 200-character
  cap, behind the `"Train lookup failed: "` prefix):
  `No timetable data for {date} at {anchor}: train schedules are available from {first_date}`.
  It must not contain "not found departing". The log line is a distinct
  WARNING: `train lookup failed: %r on %s is before the timetable data at %s (earliest %s)`.
- **D4 — A failed probe does not hide the original answer.** If the probe
  raises **any** exception (`HafasError` after retries, a `requests` timeout
  or connection error, a non-retryable 4xx from `raise_for_status`, a non-JSON
  body, or a body that is not a dict), log it at INFO, without a traceback,
  and raise the existing "not found" error. The probe only refines a message.
  A transport hiccup on the probe must not turn "not found" into a transport
  error (review R1-2, owner override 2026-12-02). The catch is scoped to the
  probe call alone, so failures in the forward board and the trip lookup keep
  their current handling.
- **D5 — The scan reports through an optional out-parameter, not a new
  return type.** `_iter_trip_ids` stays a lazy generator with the same yields.
  It takes an optional `scan: _BoardScan | None = None`, a small dataclass with
  `day_had_departures: bool = True` and `first_after: datetime | None = None`.
  The scan sets the fields when it is passed one. The default is True, so a
  caller or test that patches `_iter_trip_ids` (as `TestTrainNotOnTheBoard`
  does) never triggers a probe. *Ruled out:* returning a tuple, or making the
  scan eager, which would break the lazy single-match contract
  `_iter_trip_ids` documents.

## Review envelope

REVIEW.md defaults apply. Added: no new external service. The change makes at
most one extra Transitous `/stoptimes` request, only on the failure path, and
only when the requested day had no rail departure at all. It still goes
through `_get`, so retries and metrics are unchanged.

## Boundaries crossed

- **API contract:** none. `route_error` stays a free-text string. Only its
  wording changes for this case. Old clients (E5) display it verbatim as they
  do today.
- **Schema / stored data:** none. Segments that already failed keep their old
  message until they are resolved again.
- **Export format:** none.

## Conventions

- The commit carries a `Release-Note:` trailer (docs/RELEASING.md), e.g.
  `Release-Note: When a train's date is older than the available timetable data, the route error now says so instead of reporting the train as not found.`

## Open decisions

None. (The tracking issue, #669, was opened 2026-12-02.)

## Execution units

### Wave 1

#### U1 — Detect and report a date before the timetable data

- **Goal:** a train lookup whose service day is before Transitous's data
  raises and logs "no timetable data", with the first available date when
  known. Every other lookup behaves as it does today.
- **Scope:**
  - `src/services/hafas_service.py`
  - `tests/test_motis_train_route.py`
  - `tests/test_hafas_service_logging.py`
- **Context:**
  - This plan's D1–D5.
  - `hafas_service.py`: `get_train_route`, `_iter_trip_ids`,
    `_service_window`, `_entry_time`, `_get`, `_zone`.
  - Example to follow: the `_TripRejected` handling in `get_train_route`
    (distinct WARNING message per failure cause, `HafasError` raised with a
    user-facing message), and
    `test_all_candidates_rejected_is_not_reported_as_not_found` for the
    test shape, built on the `_Motis` fake with an ordered `boards` list.
  - Backward board responses carry `place.arrival` rather than
    `place.departure`. The probe only checks whether `stopTimes` is empty.
- **Do:**
  1. Add the `_BoardScan` dataclass (D5). In `_iter_trip_ids`, when `scan` is
     given: set `scan.day_had_departures = False` at the start, and set it True
     when an entry's time falls inside `[start, end)`. Record the first entry
     at or after `end` in `scan.first_after`. Every yield and early return
     stays as it is.
  2. Add `_has_data_before(stop_id, when) -> bool`: one `_get("/stoptimes", …)`
     with `arriveBy="true"`, `time=_iso_z(when)`, `n=1`, `radius`, `mode` as
     the forward scan uses. It returns `bool(stopTimes)`.
  3. In `get_train_route`, pass a `_BoardScan` to `_iter_trip_ids`. When
     `tried == 0`, `not scan.day_had_departures` **and**
     `scan.first_after is not None` (D1), call `_has_data_before` with the
     window end (from `_service_window(date, anchor["tz"])`). Wrap only that
     call in `try/except Exception` (D4): on any exception log at INFO without
     a traceback and treat it as "has data". On False, log D3's WARNING and
     raise D3's message. Format `first_after` as a local `YYYY-MM-DD` in the
     anchor tz, or in UTC when `_zone` gives None. Otherwise fall through to
     the existing not-found warning and raise.
  4. Tests in `tests/test_motis_train_route.py`:
     - pre-data date: the Hamburg board with every entry moved past the window
       (e.g. requested `2026-08-24`, board entries in November), then an empty
       probe board → `HafasError` whose message contains "No timetable data"
       and the first entry's local date, and not "not found departing". The
       second `/stoptimes` call has `arriveBy == "true"` and `n == 1`.
     - empty forward board (`{"stopTimes": []}`) → "not found departing", and
       exactly one `/stoptimes` call: no probe is made (R1-1).
     - empty day but the probe finds data → "not found departing" (seasonal /
       quiet station).
     - probe fails → "not found departing" (D4), one test per failure: three
       503s (retries exhausted), one 404 (non-retryable `raise_for_status`),
       a `requests.Timeout` raised by the fake, and a JSON body that is a list
       rather than an object. No ERROR record is logged in any of them.
       To fail only the probe, add an optional keyword to the `_Motis` fake,
       e.g. `path_statuses: dict[str, list]` keyed by the request path,
       served in order **after** the existing global `statuses` queue. An item
       is an int (HTTP status), an exception instance (raised), or a payload
       wrapper. Existing callers pass nothing and behave exactly as before.
       The probe is told apart from the forward board by `arriveBy` in its
       params, so key the probe queue on that (e.g.
       `"stoptimes?arriveBy"`), or route by params in the fake. The
       `statuses` queue and its consumers stay as they are (R1-3).
     - the day had departures but no match: the existing tests keep their
       single `/stoptimes` call (no probe).
  5. In `tests/test_hafas_service_logging.py`, add a case asserting the
     pre-data WARNING names the station and the date.
- **Acceptance:**
  - `uv run python -m pytest tests/test_motis_train_route.py tests/test_hafas_service_logging.py tests/test_resolve_route_async.py -q`
    passes, including the new tests.
  - The existing tests pass **unmodified**, in particular
    `test_stops_paging_once_the_board_runs_past_the_service_day`,
    `test_similar_train_number_is_not_matched_off_the_board` and
    `TestTrainNotOnTheBoard`.
  - The full `uv run python -m pytest -q` suite passes.
- **Out of scope:** resolving a pre-data date from another day's train,
  warning when a matched train stops short of the pin, any client change, any
  change to `api/segments.py` or the OSM fallback, and caching the probe
  result.
- **Latitude:** none.
- **Escalate if:** an existing test would need editing to pass; a file
  outside Scope must change (X3); the `_Motis` fake cannot fail the probe
  alone without changing how its existing `statuses` queue behaves; the
  `_Motis` fake cannot serve an ordered
  forward-then-probe sequence without changing its existing behaviour.
- **Depends on:** —

## Definition of done

- A train segment dated before Transitous's data stores a `route_error` that
  says there is no timetable data for that date, and names the first
  available date.
- The worker log shows the distinct "before the timetable data" WARNING
  instead of "not on the … departure board".
- A day with departures but no matching train still costs one board request
  and still says "not found departing".
- A failed probe (any exception) never changes the message from "not found"
  to a transport error, and logs no ERROR.
- A start pin with no rail departures at all near it (empty board) still says
  "not found departing", with no probe request.
- Tests above added and passing; full suite green; graphify updated after
  merge.
