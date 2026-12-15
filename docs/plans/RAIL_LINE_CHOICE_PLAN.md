# Choose the rail line — Plan for #780

## Problem

Some train legs can follow more than one real rail line between the same two stations. Paris Est → Strasbourg runs on the LGV Est (438 km) or the classic line through Nancy (500 km). Copenhagen → Odense runs via Køge Nord (157 km) or via Roskilde (160 km). Hamburg → Munich runs via Hannover and Würzburg (776 km) or via Berlin (934 km).

The rail resolver picks one line and throws the others away. Since #764, it picks the shortest among relations whose ends fit the stations equally well. A traveller who took the other train can only fix the map by redrawing the track by hand, point by point.

The #764 review also found that a train matched by MOTIS, but with no track shape, ignores the intermediate stops it does have. That finding is R1-2 in `docs/reviews/fix-764-relation-tiebreak.md`. So a train calling at Roskilde can still be drawn via Køge Nord.

Owner decisions, 2026-12-14:
- The choice is shown as a quiet hint, never a prompt.
- At most 3 alternatives are offered.
- Each line is labelled with a station name ("via Nancy"), which needs station names in the rail stores.
- The chooser shows every line on a map preview.

## Current state

- **Resolver** (`src/services/overpass_service.py`):
  - `_resolve_rail` tries strategy A (`relation_uic`), then B (`relation_endpoints`), then C (`coordinate_dijkstra` or `straight`).
  - A and B both judge their candidates in `_best_relation_geometry`. It builds `(ends_km, length_km, geom)` for every relation whose ends are within 5 km of the stops. It applies the #764 tie rules and returns one `geom`, dropping the relation's id and tags.
  - `RailGeometry` carries `polyline`, `strategy`, `degraded` and `source`.
  - Only the first and last stop reach strategies A and B (`_resolve_rail`, `enriched[0]` and `enriched[-1]`).
- **Sources:**
  - `RailSource` is the protocol in `src/services/rail_source.py`, with `LocalRailSource` alongside it.
  - The Overpass source is in `overpass_service.py`.
  - Relation elements carry `tags`. The local store keeps only `route` and `name` (`src/rail/store.py`). Overpass keeps every tag.
- **Rail store** (`src/rail/builder.py`, `src/rail/store.py`, `SCHEMA_VERSION = 4`):
  - The `station` table holds `osm_type, osm_id, lat, lon, uic`, with no name.
  - The rail extract keeps every OSM tag (`scripts/build_rail_extract.py`, `LAYER_TAGS` strips only ferry and bus), so station names are already in the published `.osm.pbf` files.
  - The reader accepts an explicit set of schemas (`_SUPPORTED_SCHEMAS`).
  - A box rebuilds a store whose sidecar schema differs at its next refresh (`scripts/fetch_rail_data.py`).
- **Segment:**
  - Segments are stored as JSON in `segment_json`, with fields defined on `ConnectingSegment` (`src/models/project.py`).
  - `_resolve_route_job` (`api/segments.py`) writes the verdict through `update_segment_fields`, guarded by the `route_started_at` token.
  - `edit_segment_track` sets `route_edited` and `route_strategy="manual"`.
  - `resolve_segment_route` returns 409 on an edited track unless `force` is passed.
  - The stale-resolver sweep (`src/jobs/route_jobs.py`) skips edited segments and segments with a train number.
  - Segments reach the app and `.traxj` exports through `ConnectingSegment.to_dict()` (`src/project/project_io.py`). Import validates them through `src/project/traxj_schema.py` `_Segment` (`extra="ignore"`).
- **App:**
  - `ActivityPanel._segmentStatusLine` (`flutter_client/lib/src/projects/activity_panel.dart`) shows the pending, failed and approximate route lines under a segment.
  - `SegmentDialog` (`segment_dialog.dart`) has the "Follow rail lines" choice and "Edit track manually".
  - `LocationPickerDialog` embeds a `FlutterMap` with a `PolylineLayer`, which is the closest map-preview pattern.
  - `flutter_client/lib/src/map/polyline_decoder.dart` decodes Google-encoded polylines.

## Decisions

1. **A "line" is a group of relations that run the same way.** Two kept candidates belong to the same line when each has at least 90 % of its points (sampled every 2 km) within 1 km of the other. The line is drawn with the candidate the #764 rules would pick within the group. Paris Est → Strasbourg has 32 relations but two or three lines. *Ruled out:* offering relations, which would list 25 copies of the LGV; grouping by length alone, which puts different lines of similar length (157 against 160 km) together.
   - **How the comparison is bounded** (review R1-6). A pairwise comparison of full tracks would be about 10⁹ distance computations on Paris Est → Strasbourg (32 candidates of about 6,500 points each).
     - Each candidate is reduced to its 2 km samples once, which gives at most about 500 points for 1,000 km.
     - Grouping is greedy. Candidates are taken in the #764 order, and each is compared only with the first member of each existing group. So there are at most candidates × groups comparisons, not candidates².
     - "Within 1 km of the other" is measured from each sample to the nearest segment of the other candidate's sampled track. Those segments are found through a grid of cells about 2 km wide, so each sample checks only the segments in its own cell and the neighbouring ones.
     - U2's acceptance bounds the cost in time (see U2).
2. **Up to 3 lines, offered only when there are at least 2, from strategies A and B only.**
   - The default is the line the #764 rules choose today, so nothing changes for anyone who never opens the chooser.
   - Each must pass `_rail_length_ok`, as the drawn line does.
   - **The other lines offered are distinct ways, not the shortest ones** (revised at delivery, 2026-12-15; see the ledger's "Delivery decisions"). The December France data gives Paris Est → Strasbourg 5 lines: the LGV (437.5 km), two via Metz (456.0, 468.7) and two via Nancy (476.1, 500.4). The two shortest alternatives were both via Metz.
     - Each other line is first labelled against the default line alone (Decision 3).
     - Lines that get the same label station are one way to a traveller: only the shortest of them is kept.
     - The default line and the 2 shortest of what remains are offered. A line with no station label is its own way.
     - On that leg this offers the LGV, "via Metz" (456.0 km) and "via Nancy" (476.1 km).
     - A preference may still find any grouped line, offered or not (Decision 6).
   - Strategy C, `straight`, `motis_trip` and manual tracks offer no lines.
   - *Ruled out:* offering lines from strategy C. It is one Dijkstra path with no relations behind it.
3. **Each line is labelled with the best-served station that tells it apart** (revised at delivery, 2026-12-15).
   - The line's distinctive stretch is its points more than 5 km from every line it is compared with: the default line, when choosing which lines to offer (Decision 2); the other offered lines, for the default line's own label.
   - Its label is "via <name>", using the named station within 1 km of the distinctive stretch that the most route relations stop at (`routes`, Decision 4). Ties go to the station nearest the middle of the stretch.
   - *Why:* the station nearest the middle of the stretch was usually a small halt ("via Nançois-Tronville", 4 routes, for the line through Nancy, 42 routes). The number of routes stopping at a station tells towns a traveller knows from halts: Strasbourg 87, Metz 48, Nancy 42, Sarrebourg 14, Lutzelbourg 8.
   - Fallbacks, in order: the name of the relation the line is drawn with, then "Line N".
   - The shortest line is marked `shortest`.
   - Overpass-backed lookups get relation names only. Asking Overpass for station names would add a request against an API that has banned this deployment once (#345).
4. **The rail store gains station names: schema 5.**
   - `station.name` holds OSM `name`, nullable.
   - `station.routes` holds the number of distinct route relations with a located node member within 400 m of the station, computed at build time (added at delivery, 2026-12-15, while schema 5 is unreleased). It is 0 when none.
   - The reader accepts schemas 1–5. A store of schema 4 or older answers with no names, so its labels fall back.
   - The box rebuilds each store at its next monthly refresh, because the sidecar's schema changes. The published `.osm.pbf` files already carry the names, so no extract change and no manifest change are needed.
   - *Ruled out:* a separate names table fetched at resolve time. It would be the same data with a second lookup path.
5. **The segment stores the lines' identity and a small preview, not their full tracks.**
   - Each entry in `route_lines` holds `key`, `label`, `length_km`, `relation_ids`, `shortest`, and `preview`. The preview is a Google-encoded polyline of at most 150 points, about 600 bytes.
   - Three lines therefore add about 2 KB per segment to the trip payload and the export.
   - Choosing a line re-resolves the segment with that line preferred. The segment shows "Resolving route…" as any resolve does. Against local stores this takes a few seconds.
   - *Ruled out:* storing every line's full track, which would triple a rail segment's share of `/meta` (#276, the map-load work).
6. **A choice survives re-resolves.**
   - **The choice is stored in its own field** (review R1-2). Choosing a line copies that line's `relation_ids` into `route_line_prefer`. No resolve result writes that field, so a verdict with no lines (`straight`, a degraded resolve, Overpass unreachable) cannot erase the choice.
   - Every resolve of a segment with a non-empty `route_line_prefer` passes it as a preference. The resolver draws the line containing any of those relations, when it still exists. This covers retries, sweeps and a later `RESOLVER_VERSION` bump.
   - **When the chosen line is not drawn, the user is told** (review R2-1). `route_line_lost` is set by every rail resolve that was given a preference and drew a track without any of the preferred relations, whatever answered it: strategy A or B with no line, kept or not, containing them; or strategy C or `straight` after A and B failed. A strategy C result is not degraded, so no sweep retries it, and this flag is the only trace that the choice went undrawn.
     - The choice itself is kept, not deleted. A later resolve that draws the line again clears `route_line_lost`. That later resolve might run on local data after an Overpass one, or on fixed data.
     - A `motis_trip` result draws the train's own track, which overrides any line choice: it clears `route_line_lost` and keeps the choice for a later rail resolve.
   - **The notice is shown whatever the number of lines left** (review R1-1), including none. It reads "Your chosen line could not be drawn", since the cause may be the map data or a failed lookup. The user can dismiss it: dismissing clears the choice and the flag, and keeps the drawn track.
   - Changing the segment's endpoints, date or train number clears the choice and the flag, because they belonged to another leg.
   - *Ruled out:*
     - pinning the geometry the way a manual edit does, which would freeze the line against data fixes like #359 or #764;
     - deleting the choice when it is not found, because an Overpass answer or a data gap would then destroy it for good (owner, 2026-12-14).
6b. **Lines belong to the rail route only** (reviews R1-3, R2-2). Every path that sets `route_mode` to `great_circle` clears `route_lines`, `route_line` and `route_line_lost`: turning "Follow rail lines" off, and moving an endpoint. Turning "Follow rail lines" off keeps `route_line_prefer`, so turning it back on draws the chosen line again. Moving an endpoint clears `route_line_prefer` too, as Decision 6 says, because the choice belonged to another leg. The hint and the notice both require `route_mode == "rail"`.
7. **Intermediate stops choose the line when the user has not.**
   - When a resolve has more than two stops and no preference (a MOTIS match without a shape), the line whose track passes nearest the intermediate stops is drawn. Nearest means the smallest mean distance from each stop to the line.
   - This fixes R1-2.
   - A user's choice still wins over the stops.
8. **The app: a quiet hint and a chooser.**
   - **The hint** appears under a train segment that is in `route_mode == "rail"`, resolved, not degraded, not manually edited, and has at least 2 entries in `route_lines`. It reads "via Champagne-Ardenne TGV · 438 km · 1 other line ›", in `labelSmall` and the panel's muted colour, not a warning colour. Tapping it opens the chooser.
   - **The notice** replaces the hint when `route_line_lost` is set, under the same conditions as the hint except the number of lines (review R2-2): a train segment, `route_mode == "rail"`, resolved, not manually edited.
     - With at least 2 lines it reads "Your chosen line could not be drawn · 2 lines ›" and the tap opens the chooser.
     - With none it reads "Your chosen line could not be drawn", with no chooser.
     - Either way it has a small dismiss button, which sends `key: null` (see Conventions).
   - **The segment dialog** shows the same choice as a "Line" row under "Follow rail lines".
   - **The chooser** is a bottom sheet below 600 px wide and a dialog above. A map shows every line's preview: the selected one in `kColorTrain`, the others grey and dashed. Below it is a list of radio tiles with Cancel and Save.
     - The first tile is **"Automatic"**, with the subtitle "Picks the line that best fits the stations" (owner, 2026-12-14). It is selected when `route_line_prefer` is empty. Saving it sends `key: null`, so a user can always go back to the app's choice.
     - Then one tile per line: label, length, "shortest", and the relation name as subtitle. The drawn line's tile is marked as drawn. When a line is chosen, that tile is selected, not "Automatic".
   - Save calls the new endpoint.
   - On a manually edited segment the hint is not shown. The dialog row asks first with the existing "Discard manual route edits?" confirm, then passes `force`.
9. **No `RESOLVER_VERSION` bump in this change.** Offering lines does not change the drawn geometry, so it fails the bump test in `route_jobs.py`. Existing segments get their lines at their next resolve. #764's bump to 2, not yet released, already re-resolves every rail segment once that release ships; see Open decisions.

## Review envelope

REVIEW.md defaults apply, with these additions:
- **One new endpoint on the existing trip boundary.** `PUT …/segments/{seg_id}/route-line` takes the same `min_role="editor"` as the track edit. Any trip editor, a companion included, can change the line, and can discard a manual track with `force` (owner, 2026-12-14). Its input is a line key, which must be one of the segment's own stored keys, or null to drop the choice.
- **Overpass-backed resolves are inside the envelope** (owner, 2026-12-14).
  - Their labels are relation names.
  - Strategy B's cap of 10 candidates applies.
  - A line chosen under one source may not be found under the other. The choice is then kept and flagged, not deleted (Decision 6).
- **Accepted, not addressed** (owner, 2026-12-14): trains already drawn on the wrong line that carry a train number are reached by no sweep. They stay as drawn until their owner re-resolves them or picks a line.
- **Concurrency.** The new endpoint triggers a resolve exactly as `resolve-route` does. It stamps `route_started_at`, so the existing token guard in `_resolve_route_job` decides between racing resolves. No new locking.
- **Scale.**
  - Lines are built from candidates strategies A and B already score, so there is no extra Dijkstra work. Labels look stations up along each labelled line's own stretch (one local store lookup per 2 km sample). The bound is time: a resolve takes no more than 1 s longer than on main (measured +0.5 to 0.6 s on Paris Est → Strasbourg). Restated at the integrated review, 2026-12-15.
  - The payload grows by about 2 KB per segment that has lines. Most segments have none.
  - The store schema change rebuilds each region's store once on each box, at its next scheduled refresh.

## Boundaries crossed

- **API, additive.**
  - Segment dicts gain `route_lines`, `route_line`, `route_line_prefer` and `route_line_lost`. Older apps ignore them.
  - New endpoint: `PUT /api/projects/{trip_id}/segments/{seg_id}/route-line`.
  - A new app on an older server finds no `route_lines`, so it shows no hint and never calls the endpoint.
- **Stored data.**
  - The new fields go into `segment_json`, defaulting to `[]`, `None`, `[]` and `False` for existing rows. No migration.
- **Route corpus (`config/route_corpus.yml`).** The Copenhagen → Odense leg stops requiring the Køge Nord line. It keeps Ringsted and Nyborg, which both lines pass, so either line passes (owner, 2026-12-14). That leg's choice is now the user's to make.
- **Export format (`.traxj`).**
  - `_Segment` gains the four fields, so an exported trip keeps the user's choice.
  - An older export lacks them and imports with the defaults.
  - An older app version ignores them on import (`extra="ignore"`).
- **Rail store schema 4 → 5.**
  - The reader accepts 1–5, so code can ship before the data.
  - The builder writes 5.
  - The CI corpus gate builds stores with the repository's code, so it builds 5 from the first run after merge.
  - Boxes rebuild at their next refresh. Until then labels fall back to relation names.
  - Manifest: unchanged.

## Conventions

These are contracts between units. The units in wave 2, and the app unit in wave 1, build against them rather than against each other's code.

- **Resolver result.**
  - `RailGeometry` gains `lines: list[RailLine]` (empty unless at least 2 lines), `line_key: Optional[str]` (the drawn line's key, or None), and `preference_found: Optional[bool]`. It is None when no preference was given. Otherwise it is True when the drawn line contains a preferred relation, and False in every other case, including a strategy C or `straight` result (review R2-1).
  - `RailLine` is a dataclass in `overpass_service.py` with these fields:
    - `key: str`, which is `"r<smallest relation id in the line>"`;
    - `label: str`;
    - `length_km: float`, rounded to 0.1;
    - `relation_ids: list[int]`, sorted;
    - `shortest: bool`;
    - `preview: str`, a Google-encoded polyline, precision 5, at most 150 points.
  - It has a `to_dict()` that gives these same keys.
- **Resolver entry point.** `get_rail_geometry(stops, prefer_relations: Optional[Sequence[int]] = None) -> RailGeometry`. It keeps its existing behaviour when `prefer_relations` is None and there are two stops.
- **Station names** (review R1-7).
  - `RailSource.stations_near(lat, lon, radius_m) -> list[dict]` returns `{"lat", "lon", "name", "routes"}` per named station, nearest first.
  - On the `RailSource` ABC it is a concrete method that returns `[]`, not an `@abstractmethod`. So `OverpassRailSource` and any test double keep working unchanged.
  - `LocalRailSource` overrides it: it reads schema 5's `station.name`, and gets `[]` from older stores.
- **Segment fields.**
  - `route_lines: list[dict]` holds `RailLine.to_dict()` entries, 0 or 2–3 of them. It is written by every resolve.
  - `route_line: Optional[str]` is the drawn line's key. It is written by every resolve.
  - `route_line_prefer: list[int] = []` holds the chosen line's relation ids. It is the user's choice, and empty means none. Only the endpoint and the segment update write it, never a resolve.
  - `route_line_lost: bool = False` is written by every resolve given a preference, the endpoint and the segment update.
  - The app treats "chosen" as `route_line_prefer` being non-empty.
- **Endpoint.**
  - `PUT /api/projects/{trip_id}/segments/{seg_id}/route-line` takes the body `{"key": Optional[str], "force": bool = False}`.
  - **A key** sets `route_line_prefer` to that line's `relation_ids` and `route_line` to the key, clears `route_line_lost` and stamps pending, all in one payload write. It then enqueues the resolve and returns 202 `{"status": "pending", "route_status": "pending"}`.
  - **`key: null`** drops the choice: it clears `route_line_prefer` and `route_line_lost` (review R2-2).
    - It stamps pending, enqueues a resolve and returns 202 only when all of these hold: the choice was drawn (set and not lost), `route_mode == "rail"`, and `route_edited` is not set. A resolve would replace a manual track, so `key: null` never enqueues one on an edited segment, and it never takes `force`.
    - Otherwise it returns 200 with the segment's route status and enqueues nothing. The drawn track stays as it is.
  - Errors:
    - 404: unknown trip or segment;
    - 400: not a train segment; or, for a key only, not in `route_mode == "rail"` or a key not in its `route_lines`. `key: null` is accepted on any train segment, so a stale notice can always be dismissed;
    - 409: a key, with `route_edited` set and `force` false.

## Open decisions

- **Release timing against #764.** #764 (merged, not released) bumps `RESOLVER_VERSION` to 2, which re-resolves every rail segment once its release is deployed.
  - If #780 ships in that same release, every segment gets its lines from that one sweep.
  - If #764 is released first, existing segments only get lines when something else re-resolves them.
  - The owner decides at release time. The recommendation is one release for both if #780 lands within about two weeks; otherwise release #764 alone, because the December rail data depends on it. Then either accept that lines appear gradually, or bump to 3 in a follow-up and record why.

## Execution units

### Wave 1

#### U1 — Rail store: station names (schema 5)

- **Goal:** a rail store built by this code holds each station's OSM name, and the local source can list named stations near a point.
- **Scope:**
  - `src/rail/builder.py`, `src/rail/store.py`, and `src/services/rail_source.py` (the `RailSource` protocol and `LocalRailSource`);
  - tests: a new `tests/test_rail_store_schema5.py`, plus `tests/test_rail_store.py` and `tests/test_rail_source.py` where they pin the schema number.
- **Context:**
  - Read Decision 4, Boundaries crossed (rail store) and Conventions (station names).
  - Example to follow: the schema 3 → 4 change, which shows how a version joins `_SUPPORTED_SCHEMAS` with a comment saying what older versions lack. Its tests are in `tests/test_rail_store_schema4.py`.
  - `nearest_station` shows how the R-tree is queried in metres.
- **Do:**
  1. `builder.py`: add `name TEXT` to `station` and fill it from the OSM `name` tag for node, way and relation stations. Set `SCHEMA_VERSION = 5`.
  2. `store.py`:
     - accept 1–5, with a comment line for 5;
     - add `stations_near(lat, lon, radius_m) -> list[dict]`, returning `{lat, lon, name}`, named stations only, nearest first, in metres;
     - return `[]` for stores of schema 4 or older.
  3. `rail_source.py`: add `stations_near` to the `RailSource` ABC as a concrete method returning `[]`, not an `@abstractmethod`, so `OverpassRailSource` in `overpass_service.py` needs no change. `LocalRailSource.stations_near` overrides it, merging the stores covering the point and sorting by distance, as `nearest_station` does.
- **Acceptance:**
  - A store built from a small fixture `.osm.pbf` with named and unnamed stations reports `user_version` 5. `stations_near` returns the named ones nearest first and leaves out the unnamed ones.
  - A schema 4 store opens and returns `[]` from `stations_near`, and every other lookup answers as before.
  - Built from `E:\Dev\rail764\rail-france\france-rail.osm.pbf` (December 2026), the France store returns a station named "Nancy" (or "Nancy Ville") within 2 km of (48.6898, 6.1744).
  - `OverpassRailSource()` still instantiates: `overpass_service` imports cleanly.
  - The existing rail store, source and corpus tests pass. `pytest --collect-only -q` over the whole suite passes.
- **Out of scope:** the resolver; the extract script; ferry and bus layers (their stores get the column too, empty, since the builder is shared; nothing reads it).
- **Latitude:** how `stations_near` is indexed and merged across stores.
- **Escalate if:**
  - the rail `.osm.pbf` lacks `name` on stations;
  - `scripts/fetch_rail_data.py` does not rebuild a store whose schema changed;
  - a file outside Scope is needed (X3).
- **Depends on:** nothing.

#### U4 — App: the hint and the chooser

- **Goal:** a user sees a quiet hint under a train segment that has other lines, opens a chooser with a map preview, and saves a line.
- **Scope:**
  - in `flutter_client/lib/src/projects/`: `activity_panel.dart` (`_segmentStatusLine`), `segment_dialog.dart` (a "Line" row), a new `route_line_chooser.dart`, `project_service.dart` (`setRouteLine`) and `project_segment_crud_mixin.dart` (a notifier method that marks the segment pending and calls the service, and `applyResolvedSegment`);
  - tests: new `flutter_client/test/route_line_hint_test.dart` and `flutter_client/test/route_line_chooser_test.dart`.
- **Context:**
  - Read Decisions 5, 6, 6b and 8, and Conventions (segment fields, endpoint).
  - Examples to follow:
    - `segment_degraded_route_indicator_test.dart`, for pumping the panel with a segment map;
    - `LocationPickerDialog`, for a `FlutterMap` with a `PolylineLayer` in a dialog;
    - `resolveTrainRoute` in `project_service.dart` and `project_segment_crud_mixin.dart`, for the call and the pending state;
    - `polyline_decoder.dart`, for decoding `preview`;
    - `design_tokens.dart` for `kColorTrain`.
  - Use design tokens for all colours.
- **Do:**
  1. Hint (Decision 8): only for train segments with `route_mode == 'rail'`, at least 2 `route_lines`, `route_status == 'resolved'`, not degraded, not `route_edited`. It has the text with the line count and a tap that opens the chooser.
  2. Notice (Decisions 6 and 8): shown when `route_line_lost` is set, on a train segment with `route_mode == 'rail'`, resolved, not `route_edited`, whatever the number of lines. It opens the chooser only with at least 2 lines. A dismiss button calls the service with `key: null`.
  3. Chooser:
     - a bottom sheet below 600 px wide, a dialog above;
     - a map fitted to all previews: selected line `kColorTrain`, others grey and dashed;
     - an "Automatic" tile first, then radio list tiles with label, length, "shortest" and subtitle (Decision 8);
     - the current selection is "Automatic" when `route_line_prefer` is empty, else the chosen line;
     - Save is disabled until the selection differs from the current one. Saving "Automatic" sends `key: null`.
  4. Segment dialog: a "Line" row under "Follow rail lines" when the segment has lines and follows rail lines. On an edited segment it confirms with the existing discard dialog and sends `force`.
  5. Service and notifier: `PUT …/route-line` with a key or `null`. On a 202, mark the segment pending, as a retry does, and set `route_line_prefer` locally to the chosen line's `relation_ids` (or `[]` for "Automatic"). When the poll applies the finished resolve, `applyResolvedSegment` in `project_segment_crud_mixin.dart` copies `route_lines`, `route_line`, `route_line_prefer` and `route_line_lost` from the server's segment, with the route fields it copies today (review R3-1). Otherwise the hint, the notice and the chooser's selection read stale state until the trip reloads. On a 200 (a dismissal with nothing to redraw), clear `route_line_prefer` and `route_line_lost` locally.
  6. Local segment updates: when the notifier's segment update changes endpoints, date or train number, or turns "Follow rail lines" off, it clears the same fields locally as the server does (Decisions 6 and 6b), so no stale hint or notice shows until the next reload.
- **Acceptance:**
  - Widget tests:
    - The hint shows with 2 and with 3 lines.
    - The hint is hidden with 0 or 1 lines, when pending, degraded or edited, and when `route_mode` is `great_circle` even though `route_lines` is not empty.
    - The notice shows when `route_line_lost` with 2 lines and with none. It opens the chooser only with 2. Its dismiss button calls the service with `null`. It is hidden when `route_mode` is `great_circle`, or when the segment is edited or pending.
    - Tapping the hint opens the chooser.
    - The chooser lists "Automatic" and every line with its label and length, marks the current selection ("Automatic" when nothing is chosen), and keeps Save disabled until another is picked. Saving "Automatic" calls the service with `null`.
    - After a local segment update that moves an endpoint or turns "Follow rail lines" off, the hint and notice are gone without a reload.
    - After a resolve finishes (`applyResolvedSegment` with a server segment whose `route_line`, `route_lines`, `route_line_prefer` and `route_line_lost` differ from local state), the hint names the new drawn line, the chooser selects the new choice, and a newly set `route_line_lost` shows the notice, all without a reload.
    - Saving calls the service with the picked key.
    - The bottom sheet shows on a 400 px wide screen and the dialog on 1200 px.
  - `flutter analyze` is clean, and `flutter test` passes.
- **Out of scope:** the server; tapping a line on the map to select it (list selection only); any change to how the main map draws segments.
- **Latitude:** widget structure, and where the chooser's map fit is computed.
- **Escalate if:**
  - the segment map the panel receives does not carry new server fields through unchanged (it would need a change to the payload mapping outside Scope);
  - a file outside Scope is needed (X3).
- **Depends on:** nothing; it builds against Conventions.

### Wave 2

#### U2 — Resolver: lines, labels, preference and stops

- **Goal:** `get_rail_geometry` returns up to 3 labelled lines, draws a preferred line when asked, and lets intermediate stops choose.
- **Scope:**
  - `src/services/overpass_service.py`;
  - `config/route_corpus.yml`, the Copenhagen → Odense leg only;
  - tests: a new `tests/test_rail_lines.py`, plus `tests/test_rail_issue_764.py` and `tests/test_rail_relation_roles.py` if a signature they call changes.
- **Context:**
  - Read Decisions 1, 2, 3 and 7, and Conventions (resolver result, entry point, station names).
  - Examples to follow:
    - `tests/test_rail_issue_764.py`, for building synthetic relations and a fake source;
    - `_best_relation_geometry`'s `kept` list, which already holds every candidate.
  - Python's `polyline` library is already a dependency (`src/models/track_edit.py`).
- **Do:**
  1. `_best_relation_geometry` keeps its winner rule and also returns the kept candidates with their relation ids. Thread this through `_route_relation_segment`, `_via_route_relations` and `_via_train_relations_endpoints` without changing which polyline is drawn when there is no preference.
  2. Group the candidates into lines with the bounded method in Decision 1, keep at most 3 (Decision 2), and label them (Decision 3) with `source.stations_near`. U1 gives the ABC a default that returns `[]`, so the Overpass source needs no change.
  3. `prefer_relations`: draw the line containing any of them, searching every line grouped, not only the 3 kept, and set `preference_found` as Conventions define it: None with no preference, otherwise True only when the drawn line contains a preferred relation, False for a strategy C or `straight` result.
  4. More than two stops and no preference: draw the line nearest the intermediate stops (Decision 7).
  5. Fill `RailGeometry.lines` and `line_key`.
  6. `config/route_corpus.yml`, Copenhagen → Odense: drop the Koege Nord `via` and keep Ringsted and Nyborg. Widen `length_km` only if Roskilde's 160 km falls outside it (it does not today: [150, 170]). Update the measured comment.
- **Acceptance:**
  - Unit tests on synthetic relations:
    - two lines plus a near-duplicate of one give exactly 2 lines;
    - five distinct lines give 3;
    - one line gives `lines == []`;
    - the drawn polyline is the same as today with no preference;
    - `prefer_relations` draws the other line and sets `preference_found`, and an unknown id gives the default with `preference_found=False`;
    - five distinct lines and a preference for the 5th (not kept) draws the 5th, with `preference_found=True`;
    - a straight or strategy C result with a preference gives `preference_found=False`;
    - grouping 32 synthetic candidates of 6,500 points each takes under 1 s on the CI runner;
    - three stops with the middle one on the longer line draw the longer line;
    - labels use `stations_near` when it returns names and fall back to the relation name, then "Line N".
  - On a France store built from the December 2026 extract with the revised builder, Paris Est → Strasbourg offers 3 lines: the drawn LGV, about 438 km; one labelled with a station within 15 km of Metz; one labelled with a station within 15 km of Nancy (revised at delivery, 2026-12-15). Its whole resolve takes no more than 1 s longer than on main (3.4 s measured on main for #764), timed the same way on both.
  - The route corpus on the December stores (`E:\Dev\rail764`, rebuilt with U1's builder) still gives all 12 rail legs pass.
  - `tests/test_rail_*.py`, `tests/test_overpass_*.py` and `tests/test_route_corpus.py` pass. Collect-only over the suite passes.
- **Out of scope:** segments and the API; ferry and bus resolvers; `RESOLVER_VERSION`.
- **Latitude:** how candidates are threaded out (a richer return type or a second function), and the sampling used for grouping, within Decision 1's thresholds.
- **Escalate if:**
  - grouping puts the LGV and the Nancy line together, or splits the LGV into more than one line, on the December France store;
  - a file outside Scope is needed (X3).
- **Depends on:** U1.

#### U3 — Segments: store, choose and keep the line

- **Goal:** a resolved train segment stores its lines, the new endpoint switches the line, and every later resolve keeps the user's choice.
- **Scope:**
  - `src/models/project.py` (`ConnectingSegment` fields and `to_dict`/`from_dict`), `src/project/repo_row_mappers.py`, `src/project/traxj_schema.py`, `api/segments.py` (the resolve job, the new endpoint, clearing the choice in the segment update), and `src/jobs/route_jobs.py` only if a sweep must pass the preference;
  - tests:
    - a new `tests/test_segment_route_line_api.py`;
    - `tests/test_project_io.py` where it enumerates segment fields;
    - every test that stubs or unpacks `_compute_segment_geometry`, where its return changes (review R1-8): `tests/test_resolve_route_async.py`, `tests/test_route_job_recovery.py`, `tests/test_route_source_ferry_bus.py`, `tests/test_route_source_metrics.py`, `tests/test_segment_track_edit_api.py`, `tests/test_jobs_survive_rename.py`, `tests/test_share_refresh_writers.py`, and any other file `grep -rl _compute_segment_geometry tests/` lists when the unit starts.
- **Context:**
  - Read Decisions 5, 6, 6b and 9, Boundaries crossed, and Conventions (resolver result, entry point, segment fields, endpoint).
  - Examples to follow:
    - `resolve_segment_route`, for the trigger, the 409 on `route_edited`, `route_started_at` and enqueueing;
    - `edit_segment_track`, for a payload write;
    - `tests/test_segment_track_edit_api.py`, for the API test harness.
  - Stub `get_rail_geometry` in tests; U2 builds the real one in parallel.
- **Do:**
  1. Add the four fields, with defaults, to `ConnectingSegment`, its mappers and `_Segment`.
  2. `_compute_segment_geometry`: pass `prefer_relations=seg.route_line_prefer` when it is not empty, and return the lines, key and `preference_found` to the job.
  3. `_resolve_route_job`:
     - write `route_lines` and `route_line` from every result. A result with no lines (`motis_trip`, `straight`, strategy C) writes `[]` and None;
     - when a preference was passed: a `motis_trip` result clears `route_line_lost`; any other result sets it to `not preference_found`;
     - never write `route_line_prefer` (Decision 6, review R1-2).
  4. The new endpoint, per Conventions, with a key or `null`.
  5. The segment update (`update_segment`):
     - a change of endpoints, date or train number clears `route_line_prefer` and `route_line_lost`;
     - every path that sets `route_mode = "great_circle"` also clears `route_lines`, `route_line` and `route_line_lost` (Decision 6b, reviews R1-3, R2-2).
- **Acceptance:**
  - API tests with a stubbed resolver:
    - a resolve stores 3 lines;
    - PUT with a stored key gives 202 and a resolve that receives `prefer_relations`;
    - an unknown key gives 400, a non-train segment 400, and an edited segment 409 without `force` and 202 with it;
    - a lost preference sets `route_line_lost` and keeps `route_line_prefer`;
    - a lost choice with a resolve that leaves only one line still sets `route_line_lost`;
    - a later resolve that finds the preference again clears `route_line_lost`;
    - a `straight` or `coordinate_dijkstra` result with a preference keeps `route_line_prefer` and sets `route_line_lost`, and the next rail resolve still passes the preference;
    - a `motis_trip` result with a preference clears `route_line_lost` and keeps `route_line_prefer`;
    - a later automatic resolve passes the stored preference;
    - `key: null` on a lost choice clears both fields with 200 and no resolve; on a drawn choice it gives 202 and a resolve with no preference;
    - `key: null` on a drawn choice with `route_edited` set gives 200, enqueues nothing, and leaves the manual track and `route_edited` untouched;
    - `key: null` on a `great_circle` train segment gives 200 and clears the fields;
    - an endpoint change clears the choice;
    - turning off "Follow rail lines" (`route_mode: great_circle`) clears `route_lines` and `route_line`, and a later PUT with an old key gives 400;
    - a `motis_trip` result clears the lines.
  - `.traxj`: an export then import round trip keeps the four fields, and an older export without them imports with the defaults.
  - The existing segment, route-job and project IO tests pass. Collect-only over the suite passes.
- **Out of scope:** the resolver's internals; the app; `RESOLVER_VERSION`.
- **Latitude:** where the preference is read inside the job, and the response model's name.
- **Escalate if:**
  - the stale or degraded sweeps resolve without going through the job's preference path;
  - a file outside Scope is needed (X3).
- **Depends on:** nothing in code (it builds against Conventions). It merges after U2, because it uses `RailGeometry.lines`.

## Definition of done

- On the December 2026 France data, Paris Est → Strasbourg resolves on the LGV and stores at least 2 lines, one labelled with a station near Nancy.
- In the app, that segment shows "via … · 438 km · 1 other line ›". Picking the Nancy line redraws the segment on it after "Resolving route…", and a later retry keeps it.
- A train matched by MOTIS without a shape, with an intermediate stop on the longer line, is drawn on that line.
- A segment with one line, a manual track, a `motis_trip` track, a straight line or "Follow rail lines" turned off shows no hint.
- A chosen line that is not drawn, whatever the reason, is reported, whatever the number of lines left. A resolve with no lines never erases the choice, and the user can dismiss the notice without ever losing a manual track.
- The chooser's "Automatic" option drops the choice and returns to the app's own pick.
- The Copenhagen → Odense corpus leg accepts either line.
- Rail store schema 5 holds station names; a schema 4 store still answers with relation-name labels.
- The route corpus still passes all 12 rail legs on the December stores.
- The new fields round-trip through a `.traxj` export.
- Unit, API and widget tests cover each of the above. `flutter analyze` is clean, and the full pytest and flutter test suites pass on CI.
