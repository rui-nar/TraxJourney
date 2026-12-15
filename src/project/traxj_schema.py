"""The values a .traxj trip file may hold (issue #462).

:meth:`ProjectIO.from_dict` reads a parsed trip document into a Project. This
module says which documents it may read: :func:`fault` names the first value a
file written by the app could not hold, or answers None.

Two passes:

* one over the whole document, whatever the field: no number that is not
  finite (``NaN``, ``Infinity``, or a literal too large for a float), no
  integer past 64 bits, no text holding a lone UTF-16 surrogate. The app's
  database, its JSON responses and the client's parser refuse each of these;
* the models below, one per object of the format, which type every field the
  import reads, as the writers emit it (``ProjectIO.to_dict``, the export
  endpoints, each model's ``to_dict``).

The models mirror the writers, and every version of them: a field any past
version left out may be missing, and one it wrote as null may be null. A field
the writers emit but the import does not read is listed as ``Any`` and never
refused. A field no writer emits is ignored, whatever it holds.

A fault is described by where it is (``items[3].memory.lat``), never by what
it holds: the message goes back to whoever uploaded the file, and must not
echo it. Nor may it hold a double quote, which ends the message the client
lifts out of the response.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from typing import Annotated, Any, Dict, List, Optional, Tuple

from pydantic import (
    AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError,
)
from pydantic_core import PydanticCustomError

from src.models.track_edit import repair_elapsed, repair_elevations
from src.models.value_bounds import (
    finite_or_none,
    DISTANCE_MAX_M, ELEVATION_MAX_M, ELEVATION_MIN_M, Count, Distance, Duration,
    Elevation, Gain, HeartRate, Lat, Lon, Speed,
)
from src.utils.photo_paths import is_photo_name

#: An integer the database can bind: a 64-bit INTEGER.
_INT_MIN, _INT_MAX = -(2 ** 63), 2 ** 63 - 1

def _refuse(message: str) -> PydanticCustomError:
    return PydanticCustomError("traxj", message)


# ── Value types ─────────────────────────────────────────────────────────────



def _latlng(value: List[float]) -> List[float]:
    """An activity's start or end: ``[lat, lng]``, or ``[]`` when Strava
    has no position for it (an indoor ride)."""
    if value and (len(value) != 2 or not -90 <= value[0] <= 90
                  or not -180 <= value[1] <= 180):
        raise _refuse("is not a latitude and longitude")
    return value


LatLng = Annotated[List[float], AfterValidator(_latlng)]


def _date_time(value: str) -> str:
    """An activity's start, as ``to_strava_dict`` writes it: ISO 8601, or
    empty for none."""
    if value:
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise _refuse("is not a date and time") from None
    return value


DateTime = Annotated[str, AfterValidator(_date_time)]


#: A client-side E2EE ciphertext envelope, as EncryptedField.encode() writes
#: one (e2ee_crypto.dart): ``v1.<wrapped key>.<ciphertext>``, both standard
#: base64. Stricter than is_encrypted_envelope, which only tells an envelope
#: from plaintext: a file may put nothing else where one belongs (#466).
_ENVELOPE = re.compile(r"v1\.[A-Za-z0-9+/]+={0,2}\.[A-Za-z0-9+/]+={0,2}")


def _envelope(value: str) -> str:
    if not _ENVELOPE.fullmatch(value):
        raise _refuse("is not an encrypted envelope")
    return value


Envelope = Annotated[str, AfterValidator(_envelope)]


def _photo_name(value: Optional[str]) -> Optional[str]:
    """A photo the app stored itself names it with a uuid (issue #471)."""
    if value is not None and not is_photo_name(value):
        raise _refuse("is not a photo name")
    return value


PhotoName = Annotated[Optional[str], AfterValidator(_photo_name)]


def _route_polyline(value: Optional[str]) -> Optional[str]:
    """A resolved route: JSON text of ``[[lon, lat], …]``, which the map
    draws in place of a great circle (``_segment_feature`` in api/geo.py).

    Checked whatever the segment's route_mode: every writer stored it in this
    form, and switching a segment back to a great circle leaves it in place.
    """
    if not value:
        return value

    def _no_constant(_name: str) -> Any:
        raise ValueError

    try:
        points = json.loads(value, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise _refuse("is not a route") from None
    if not isinstance(points, list) or not all(
        isinstance(p, list) and len(p) >= 2
        and all(type(c) in (int, float) for c in p)
        and -180 <= p[0] <= 180 and -90 <= p[1] <= 90
        for p in points
    ):
        raise _refuse("is not a route")
    return value


RoutePolyline = Annotated[Optional[str], AfterValidator(_route_polyline)]


def _numbers(lo: float, hi: float) -> Any:
    """A list of numbers within [*lo*, *hi*], checked where it stands. An
    elevation profile can hold millions of them, and ``List[float]`` would
    validate a copy."""
    def check(value: Any) -> Any:
        if type(value) is not list:
            raise _refuse("is not a list")
        if not set(map(type, value)) <= {int, float}:
            raise _refuse("is not a list of numbers")
        if value and not (lo <= min(value) and max(value) <= hi):
            raise _refuse("holds a number out of range")
        return value
    return AfterValidator(check)


#: A profile's distances, km, and elevations, m (src/models/value_bounds.py).
Distances = Annotated[Any, _numbers(0, DISTANCE_MAX_M / 1000)]
Elevations = Annotated[Any, _numbers(ELEVATION_MIN_M, ELEVATION_MAX_M)]


# ── The format ──────────────────────────────────────────────────────────────

class _Model(BaseModel):
    # strict: a value of another type is refused, never converted ("45.9"
    # is not a latitude, 1 is not true); a float field takes an integer, as
    # JSON does not tell 45 from 45.0. extra="ignore": unknown fields stay
    # ignored, as they always were.
    model_config = ConfigDict(strict=True, extra="ignore")


class _Social(_Model):
    network: Optional[str] = None
    handle: Optional[str] = None


class _Person(_Model):
    id: Optional[int] = None
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    polarsteps: Optional[str] = None
    notes: Optional[str] = None
    avatar_photo: PhotoName = None
    socials: Optional[List[_Social]] = None
    nationalities: Optional[List[str]] = None
    residence: Optional[str] = None
    group_id: Optional[int] = None


class _Group(_Model):
    id: Optional[int] = None
    name: Optional[str] = None
    nationalities: Optional[List[str]] = None
    socials: Optional[List[_Social]] = None


class _Memory(_Model):
    id: Optional[int] = None
    public_id: Optional[str] = None
    name: Optional[str] = None
    date: str = ""
    time: Optional[str] = None
    description: Optional[str] = None
    photos: List[PhotoName] = []
    photo_refs: Any = None          # the ZIP export's photo paths
    geo_mode: str = "start_of_day"
    lat: Optional[Lat] = None
    lon: Optional[Lon] = None
    comment_count: Any = None
    like_count: Any = None


class _Journal(_Model):
    id: Optional[int] = None
    date: str = ""
    time: Optional[str] = None
    description: Optional[str] = None
    photos: List[PhotoName] = []
    geo_mode: str = "start_of_day"
    lat: Optional[Lat] = None
    lon: Optional[Lon] = None


class _Encounter(_Model):
    id: Optional[int] = None
    person_id: Optional[int] = None
    group_id: Optional[int] = None
    date: str = ""
    time: Optional[str] = None
    description: Optional[str] = None
    geo_mode: str = "start_of_day"
    lat: Optional[Lat] = None
    lon: Optional[Lon] = None


class _Endpoint(_Model):
    lat: Lat = 0.0
    lon: Lon = 0.0
    source: str = "auto"


class _RouteLine(_Model):
    """``RailLine.to_dict``: one line a rail resolve could have drawn (#780)."""
    key: str
    label: str
    length_km: float
    relation_ids: List[int]
    shortest: bool
    preview: str


class _Segment(_Model):
    id: str = ""
    segment_type: str = "flight"
    label: str = ""
    date: Optional[str] = None
    start: _Endpoint = _Endpoint()
    end: _Endpoint = _Endpoint()
    route_mode: str = "great_circle"
    train_number: Optional[str] = None
    hafas_provider: Optional[str] = None
    route_polyline: RoutePolyline = None
    route_status: str = "idle"
    route_error: Optional[str] = None
    route_started_at: Optional[str] = None
    route_degraded: bool = False
    route_hafas_failed: bool = False
    route_degrade_retries: int = 0
    route_edited: bool = False
    route_resolver_version: int = 0
    route_strategy: Optional[str] = None
    route_lines: List[_RouteLine] = []
    route_line: Optional[str] = None
    route_line_prefer: List[int] = []
    route_line_lost: bool = False


class _ActivityItem(_Model):
    item_type: Optional[str] = None
    activity_id: Optional[int] = None


class _MemoryItem(_Model):
    item_type: Optional[str] = None
    memory: _Memory = _Memory()


class _JournalItem(_Model):
    item_type: Optional[str] = None
    journal: _Journal = _Journal()


class _EncounterItem(_Model):
    item_type: Optional[str] = None
    encounter: _Encounter = _Encounter()


class _SegmentItem(_Model):
    item_type: Optional[str] = None
    segment: _Segment = _Segment()


#: Each item's model, by the kind ProjectIO reads it as: any item_type it does
#: not know, or none, is read as a segment.
_ITEMS = {
    "activity": _ActivityItem,
    "memory": _MemoryItem,
    "journal": _JournalItem,
    "encounter": _EncounterItem,
}


class _Map(_Model):
    summary_polyline: Optional[str] = None


class _ElevationProfile(_Model):
    distances_km: Distances
    elevations_m: Elevations


#: A Strava activity id: Strava numbers its activities from 1.
StravaId = Annotated[int, Field(gt=0)]


class _Activity(_Model):
    """``Activity.to_traxj_dict``: a Strava activity, plus the app's own.

    Its numbers are typed as numbers, not as the int or float of the
    dataclass: Strava sends ``max_heartrate`` as a float, SQLite hands a
    whole REAL back as an int, and the database binds either. Each is bounded
    by physical plausibility (src/models/value_bounds.py): past the bounds,
    the trip's totals overflow. The edit snapshot (``original_*``) is bounded
    as the live figures are, since a reset puts it back in their place.
    """
    id: Optional[int] = None
    name: str = ""
    type: str = ""
    distance: Distance = 0.0
    moving_time: Duration = 0
    elapsed_time: Duration = 0
    total_elevation_gain: Gain = 0.0
    start_date: DateTime = ""
    start_date_local: DateTime = ""
    timezone: str = "UTC"
    achievement_count: Count = 0
    kudos_count: Count = 0
    comment_count: Count = 0
    athlete_count: Count = 0
    photo_count: Count = 0
    trainer: bool = False
    commute: bool = False
    manual: bool = False
    private: bool = False
    flagged: bool = False
    average_speed: Speed = 0.0
    max_speed: Speed = 0.0
    has_heartrate: bool = False
    pr_count: Count = 0
    total_photo_count: Count = 0
    has_kudoed: bool = False
    gear_id: Optional[str] = None
    average_heartrate: Optional[HeartRate] = None
    max_heartrate: Optional[HeartRate] = None
    heartrate_opt_out: bool = False
    display_hide_heartrate_option: bool = False
    elev_high: Optional[Elevation] = None
    elev_low: Optional[Elevation] = None
    start_latlng: Optional[LatLng] = None
    end_latlng: Optional[LatLng] = None
    map: _Map = _Map()
    elevation_profile: Optional[_ElevationProfile] = None
    is_edited: bool = False
    split_parent_id: Optional[int] = None
    # Written since #592; a file before it carries none.
    strava_id: Optional[StravaId] = None
    split_root_id: Optional[int] = None
    split_base_name: Optional[str] = None
    original_polyline: Optional[str] = None
    original_elevation_profile: Optional[_ElevationProfile] = None
    original_elevation_profile_enc: Optional[Envelope] = None
    original_start_latlng: Optional[LatLng] = None
    original_start_latlng_enc: Optional[Envelope] = None
    original_end_latlng: Optional[LatLng] = None
    original_end_latlng_enc: Optional[Envelope] = None
    original_total_elevation_gain: Optional[Gain] = None
    original_distance: Optional[Distance] = None
    original_moving_time: Optional[Duration] = None
    original_elapsed_time: Optional[Duration] = None
    original_average_speed: Optional[Speed] = None
    original_elev_high: Optional[Elevation] = None
    original_elev_low: Optional[Elevation] = None
    refresh_status: Optional[str] = None
    refresh_started_at: Optional[str] = None
    refresh_error: Optional[str] = None
    source: Optional[str] = None
    source_id: Optional[str] = None
    start_latlng_enc: Optional[Envelope] = None
    end_latlng_enc: Optional[Envelope] = None
    elevation_profile_enc: Optional[Envelope] = None


class _FilterState(_Model):
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    activity_types: Optional[List[str]] = None


def _day_counts(value: Any) -> Any:
    """A day's counter entries: ``[{name, value}, ...]``, or the
    ``{name: value}`` map written before a counter could repeat in a day
    (until 1f40c355). Read by ``day_counters_from_json``."""
    def number(v):
        return type(v) in (int, float)
    if value is None:
        return value
    if isinstance(value, dict):
        if all(isinstance(k, str) and number(v) for k, v in value.items()):
            return value
    elif isinstance(value, list):
        if all(isinstance(e, dict) and isinstance(e.get("name"), str)
               and number(e.get("value", 0)) for e in value):
            return value
    raise _refuse("is not a list of counts")


class _DayMeta(_Model):
    difficulty: Optional[str] = None
    sleeping: Optional[str] = None
    weather: Optional[str] = None
    journal: Optional[str] = None
    tags: Optional[List[str]] = None
    counters: Annotated[Any, AfterValidator(_day_counts)] = None


class _Counter(_Model):
    name: str
    start: float = 0.0


class _Trip(_Model):
    version: int = 1
    name: Optional[str] = None
    trip_start: Optional[str] = None
    filter_state: Optional[_FilterState] = None
    # Each item is checked by its own kind's model, below.
    items: List[Dict[str, Any]]
    activities: List[_Activity] = []
    people: List[_Person] = []
    groups: List[_Group] = []
    day_meta: Optional[Dict[str, _DayMeta]] = None
    sleeping_options: Optional[List[str]] = None
    # The trip's settings (issue #465). A colour or width the client cannot
    # draw was normalised to None (its default) by normalise().
    trip_end: Optional[str] = None
    sleeping_option_groups: Optional[Dict[str, str]] = None
    counters: Optional[List[_Counter]] = None
    track_color: Optional[str] = None
    track_secondary_color: Optional[str] = None
    track_width: Optional[float] = None
    alternating_track_colors: Optional[bool] = None
    elevation_chart_color: Optional[str] = None
    elevation_chart_show_line: Optional[bool] = None
    color_by_type: Optional[bool] = None
    type_styles: Optional[Dict[str, Dict[str, Any]]] = None
    languages: Optional[List[str]] = None
    # Written, never read back: the server's own optimistic-lock counter.
    lock_version: Any = None


# ── Reporting ───────────────────────────────────────────────────────────────

def _field_names(model: type[BaseModel], into: set) -> set:
    for name, info in model.model_fields.items():
        into.add(name)
        for arg in _nested_models(info.annotation):
            _field_names(arg, into)
    return into


def _nested_models(annotation: Any):
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        yield annotation
    for arg in getattr(annotation, "__args__", ()) or ():
        yield from _nested_models(arg)


#: Every field name of the format: the only keys a message names. Any other
#: key is the file's own text (a day, or a field no writer emits).
_NAMES = frozenset().union(*(
    _field_names(m, set()) for m in (_Trip, _SegmentItem, *_ITEMS.values())))

#: What a message says of each kind of fault pydantic reports.
_SAYS = {
    "string_type": "is not text",
    "int_type": "is not a whole number",
    "float_type": "is not a number",
    "bool_type": "is not true or false",
    "list_type": "is not a list",
    "dict_type": "is not an object",
    "model_type": "is not an object",
    "missing": "is missing",
    "greater_than": "is out of range",
    "greater_than_equal": "is out of range",
    "less_than_equal": "is out of range",
}


def _where(path: Tuple[Any, ...]) -> str:
    """*path* as ``items[3].memory.lat``, naming only the format's fields."""
    out = ""
    for n, part in enumerate(path):
        if isinstance(part, int):
            out += f"[{part}]"
            continue
        if n and path[n - 1] == "day_meta":
            part = "<day>"
        elif part not in _NAMES:
            part = "<key>"
        out += f".{part}" if out else part
    return out or "the trip"


def _described(exc: ValidationError, prefix: Tuple[Any, ...] = ()) -> str:
    error = exc.errors(include_url=False, include_context=False, include_input=False)[0]
    says = error["msg"] if error["type"] == "traxj" else _SAYS.get(error["type"], "is not valid")
    return f"{_where(prefix + tuple(error['loc']))} {says}"


def _bad_text(text: str) -> bool:
    """True if *text* holds a lone surrogate, which UTF-8 cannot encode."""
    if text.isascii():
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def _bad_value(document: Any, *, floats: bool = True) -> Optional[str]:
    """The first value no field of the format may hold, wherever it is.

    With *floats* False, a non-finite float is let through: :func:`check`
    runs this first so that :func:`normalise` never meets an integer past 64
    bits or a lone surrogate, and normalise repairs the non-finite
    elevations past writers stored.

    Depth first, holding one open iterator and one key per level of nesting,
    never a path per container: a file of a million tiny lists would
    otherwise cost a queued path for each, well past the memory reading it
    takes. The path is only put together once a fault is found.
    """
    keys: List[Any] = []            # the key each open level was entered by
    stack = [_pairs(document)]
    while stack:
        for key, value in stack[-1]:
            if type(key) is str and _bad_text(key):
                return f"{_where(tuple(keys))} has a field name that is not valid text"
            kind = type(value)
            if kind is float:
                if floats and value - value != 0:  # inf - inf and nan - nan are nan
                    return f"{_where((*keys, key))} is not a finite number"
            elif kind is str:
                if _bad_text(value):
                    return f"{_where((*keys, key))} is not valid text"
            elif kind is int:
                if not _INT_MIN <= value <= _INT_MAX:
                    return f"{_where((*keys, key))} is a number out of range"
            elif kind is dict or kind is list:
                keys.append(key)
                stack.append(_pairs(value))
                break
        else:
            stack.pop()
            if keys:
                keys.pop()
    return None


def _pairs(node: Any):
    return iter(node.items()) if type(node) is dict else enumerate(node)


def check(document: Dict[str, Any]) -> Optional[str]:
    """What is wrong with the trip *document*, or None, once what past
    writers stored has been brought into the format (in place).

    Integers past 64 bits and lone surrogates are refused before anything
    is normalised: normalising compares figures with float bounds, and such
    an integer cannot be made a float (issue #462).
    """
    found = _bad_value(document, floats=False)
    if found is not None:
        return found
    normalise(document)
    return fault(document)


def _app_measured(act: Dict[str, Any], by_id: Dict[int, Dict[str, Any]],
                  known: Dict[int, bool]) -> bool:
    """Whether the app measured *act*'s figures: a GPX upload, or a piece
    split out of one. Tails split before #462 have no source of their own, so
    theirs is found up the chain of pieces they were cut from, in the file.

    *known* holds each answer found, by ``id()`` of the activity, so a long
    chain is walked once, not once per piece. Only an integer
    ``split_parent_id`` is followed: anything else is left for fault() to
    name. A loop ends where it meets a piece already on the path.
    """
    path = []
    on_path = set()
    answer = False
    while isinstance(act, dict):
        key = id(act)
        if key in known:
            answer = known[key]
            break
        if key in on_path:
            break                           # a loop: no source found
        source = act.get("source")
        if source is not None:
            answer = source == "gpx"
            break
        path.append(key)
        on_path.add(key)
        parent = act.get("split_parent_id")
        act = by_id.get(parent) if type(parent) is int else None
    for key in path:
        known[key] = answer
    if isinstance(act, dict) and id(act) not in known:
        known[id(act)] = answer
    return answer


_DAY_TEXT = ("difficulty", "sleeping", "weather", "journal")


def _as_text(value: Any) -> Any:
    """A day note kept as text: a number or true/false as JSON writes it,
    which loses nothing; anything text cannot stand for dropped (None). A
    non-finite number is left for fault() to refuse."""
    if isinstance(value, bool) or (isinstance(value, int)) or (
            isinstance(value, float) and math.isfinite(value)):
        return json.dumps(value)
    if isinstance(value, (list, dict)):
        return None
    return value


def _normalise_days(day_meta: Any) -> None:
    """Day notes brought into the format: text, and tags a list of text.

    Nothing checked their types until #462, and PUT /day-meta still keeps a
    field a save leaves as it was, so a stored day may hold ``journal: 5``
    or a bare tag. Such a trip must export to a file its import takes. The
    client never showed either: it reads a note as a String (and throws on a
    number); where it shows tags it skips a value that is not a list, so the day inherits the
    tags before it. So a number becomes its text, and a bare tag is dropped,
    which leaves the day inheriting exactly as it was shown.
    """
    if not isinstance(day_meta, dict):
        return
    for day in day_meta.values():
        if not isinstance(day, dict):
            continue
        for key in _DAY_TEXT:
            if key in day and day[key] is not None and not isinstance(day[key], str):
                day[key] = _as_text(day[key])
        tags = day.get("tags")
        if isinstance(tags, list):
            day["tags"] = [t if isinstance(t, str) else _as_text(t)
                           for t in tags if isinstance(t, str) or _as_text(t) is not None]
        elif tags is not None and not (isinstance(tags, float) and not math.isfinite(tags)):
            day["tags"] = None


#: A colour as the settings screen writes one, and the client draws.
_COLOUR = re.compile(r"#[0-9A-Fa-f]{6}")

#: Widest track line kept: far past the settings slider's 6, which the
#: settings API never enforced.
_TRACK_WIDTH_MAX = 50.0


def _normalise_style(document: Dict[str, Any]) -> None:
    """A colour or track width the client cannot draw becomes None, the
    default (issue #465). The settings API took any text and any width, so
    a past trip may hold one; it is not worth refusing the file for, nor
    worth keeping (the client throws on a colour of other hex digits)."""
    for key in ("track_color", "track_secondary_color", "elevation_chart_color"):
        value = document.get(key)
        if isinstance(value, str) and not _COLOUR.fullmatch(value):
            document[key] = None
    width = document.get("track_width")
    if (type(width) in (int, float) and finite_or_none(width) is not None
            and not 0 < width <= _TRACK_WIDTH_MAX):
        document["track_width"] = None


def normalise(document: Dict[str, Any]) -> None:
    """Bring what past writers stored into the format, in place.

    Before issue #462 an activity could be exported holding a non-finite or
    implausible elevation (a GPX ``NaN``, ``inf`` or ``65535`` in its profile
    and high/low, a gain measured from them) or an elapsed time decades long
    (one stray GPX stamp). Every file a past version wrote must still import,
    so these are repaired as the writers now store them
    (``repair_elevations``, ``repair_elapsed``), not refused. Anything else
    is left for :func:`fault` to judge.
    """
    _normalise_days(document.get("day_meta"))
    _normalise_style(document)
    activities = document.get("activities")
    if not isinstance(activities, list):
        return
    by_id = {a.get("id"): a for a in activities
             if isinstance(a, dict) and type(a.get("id")) is int}
    known: Dict[int, bool] = {}
    for act in activities:
        if not isinstance(act, dict):
            continue
        # The live figures, then the edit snapshot (#592): a reset puts the
        # snapshot in their place, and it was taken from rows that could
        # hold the same faults.
        for prefix in ("", "original_"):
            _repair_figures(act, prefix, by_id, known)


def _repair_figures(act: Dict[str, Any], prefix: str,
                    by_id: Dict[int, Dict[str, Any]], known: Dict[int, bool]) -> None:
    """*act*'s elevation figures and elapsed time, or those of its snapshot
    (*prefix* ``original_``), repaired as :func:`normalise` says."""
    ep = act.get(prefix + "elevation_profile")
    profile = None
    if (isinstance(ep, dict) and isinstance(ep.get("distances_km"), list)
            and isinstance(ep.get("elevations_m"), list)):
        profile = (ep["distances_km"], ep["elevations_m"])
    figures = {prefix + k: act.get(prefix + k)
               for k in ("total_elevation_gain", "elev_high", "elev_low")}
    if not all(v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))
               for v in figures.values()):
        return              # a wrong type: fault() names it
    new_profile, gain, high, low = repair_elevations(
        profile, *figures.values(), app_measured=_app_measured(act, by_id, known))
    if new_profile is not profile:
        act[prefix + "elevation_profile"] = (
            None if new_profile is None
            else {**ep, "distances_km": new_profile[0], "elevations_m": new_profile[1]})
    for key, value in zip(figures, (gain, high, low)):
        if key in act:
            act[key] = value
    if prefix + "elapsed_time" in act:
        act[prefix + "elapsed_time"] = repair_elapsed(
            act[prefix + "elapsed_time"], act.get(prefix + "moving_time"))


def fault(document: Dict[str, Any]) -> Optional[str]:
    """What is wrong with the trip *document*, or None if the app could
    have written it. *document* is the parsed JSON object of a trip file."""
    found = _bad_value(document)
    if found is not None:
        return found
    try:
        _Trip.model_validate(document)
    except ValidationError as exc:
        return _described(exc)
    for n, item in enumerate(document["items"]):
        kind = item.get("item_type")
        model = _ITEMS.get(kind, _SegmentItem) if isinstance(kind, str) else _SegmentItem
        try:
            model.model_validate(item)
        except ValidationError as exc:
            return _described(exc, ("items", n))
    return None


# ── The same rules, for a part of a trip written through the API ────────────
#
# Every trip the app holds must export to a file this module accepts, so the
# endpoints that write a part of one check it by the same models.

_DAYS = TypeAdapter(Dict[str, _DayMeta])
_LATLNG = TypeAdapter(Optional[LatLng], config=ConfigDict(strict=True))
_PROFILE = TypeAdapter(Optional[_ElevationProfile])


def _part_fault(adapter: TypeAdapter, value: Any, where: Tuple[Any, ...]) -> Optional[str]:
    """The fault of *value*, named by where it sits in a trip file."""
    wrapped = value
    for key in reversed(where):
        wrapped = {key: wrapped}
    found = _bad_value(wrapped)
    if found is not None:
        return found
    try:
        adapter.validate_python(value)
    except ValidationError as exc:
        return _described(exc, where)
    return None


def day_meta_fault(day_meta: Any) -> Optional[str]:
    """What is wrong with a trip's day notes, or None."""
    return _part_fault(_DAYS, day_meta, ("day_meta",))


def activity_fault(activity: Dict[str, Any], n: int) -> Optional[str]:
    """What is wrong with the *n*-th activity of a trip, as
    ``Activity.to_strava_dict`` writes it, or None."""
    return _part_fault(TypeAdapter(_Activity), activity, ("activities", n))


def stored_json_fault(field: str, text: Optional[str]) -> Optional[str]:
    """What is wrong with the plaintext an activity stores in its
    ``start_latlng_json``/``end_latlng_json`` (a start or end) or one of its
    ``*elevation_profile*_json`` columns (a profile), or None. The export
    parses and writes it as that field."""
    try:
        value = json.loads(text) if text is not None else None
    except (ValueError, RecursionError):
        return f"{field} is not valid JSON"
    adapter, exported_as = (
        (_LATLNG, field[:-len("_json")]) if "latlng" in field
        else (_PROFILE, "elevation_profile"))
    found = _part_fault(adapter, value, (exported_as,))
    return None if found is None else f"{field} holds what cannot be exported: {found}"
