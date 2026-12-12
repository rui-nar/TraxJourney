"""The share link's preview card (issue #712).

A 1200×630 PNG drawn for ``GET /api/share/{token}/preview.png``: the trip's
track and connecting segments, its name, its declared dates and the
TraxJourney mark, on a plain branded background. No basemap and no external
request, so an anonymous fetch costs CPU only and never Mapbox money.

What may reach the card is deliberately narrow: the trip's name and dates
(which the link already shows to anyone who opens it) and the features the
share tiles draw — never a memory, whatever the token type, so both links of a
trip give the same picture.

The card is never written to disk. :func:`card_for` keeps the most recently
used cards in memory, keyed by :data:`RENDER_VERSION`, the name as drawn, the
date line and the drawn geometry, so a revoked link or a deleted trip leaves no
file behind and a new design reaches every card by bumping the constant.
"""
from __future__ import annotations

import functools
import hashlib
import io
import json
import math
import threading
import weakref
from collections import OrderedDict
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw

from src.brand import BRAND_MARK
from src.poster.typography import (
    _PRESENTATION_MARKS,
    FontStack,
    Run,
    covers,
    load_emoji_face,
    load_face,
    measure_runs,
    split_runs,
)
from src.utils.encryption_check import is_encrypted_envelope

# Bump to redraw every cached card with a new design (part of the cache key).
RENDER_VERSION = 1

WIDTH, HEIGHT = 1200, 630

# Most recently used cards kept in memory (Decision 7).
_CARD_CACHE_SIZE = 64
# Tokens whose last-seen trip object is remembered; a forgotten one only costs
# a feature build and a hash on its next request.
_MEMO_SIZE = 1024

# ── Design (open decision O1: the owner looks at one on validation) ──────────
_BACKGROUND = (15, 34, 54)        # deep navy
_PANEL = (24, 48, 74)             # the map's frame, a shade lighter
_ACCENT = (239, 68, 68)           # kAccentDark, readable on the navy
_TRACK = (239, 68, 68)
_SEGMENT = (148, 163, 184)
_NAME = (255, 255, 255)
_DATES = (203, 213, 225)
_MARK = (148, 163, 184)

_MARGIN = 60
_TEXT_RIGHT = 560                 # the text column ends here
_MAP_BOX = (600, 40, 1160, 590)   # left, top, right, bottom
_MAP_PAD = 36                     # kept clear inside the map's frame
_SUPERSAMPLE = 2                  # the route is drawn at 2× and scaled down
_TRACK_WIDTH = 5
_SEGMENT_WIDTH = 3
_DOT_RADIUS = 9

_NAME_PX = 64
_NAME_LINES = 2
# Trip names have no length limit, and every measure below is linear in the
# text, so the name is cut to this many characters before anything is
# measured. The narrowest glyph of the bold face at 64 px is about 19 px
# (DejaVu's apostrophe), so two 500 px lines hold at most ~52 characters:
# 200 leaves a wide margin and never changes what is drawn for a name that
# could fit.
_NAME_MAX_CHARS = 200
_DATE_PX = 34
_MARK_PX = 22
# The size coverage is asked at (see _runs).
_PROBE_PX = 32

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


# ── The words on the card ────────────────────────────────────────────────────

def _parse_date(value: Optional[str]) -> Optional[date]:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _format_date(d: date) -> str:
    # Not strftime("%b"): that follows the process locale.
    return f"{d.day} {_MONTHS[d.month - 1]} {d.year}"


def date_line(trip_start: Optional[str], trip_end: Optional[str]) -> Optional[str]:
    """The trip's declared dates as the preview shows them (Decision 3).

    Both parse → "3 Mar 2026 – 18 Mar 2026"; only the start → "From 3 Mar
    2026"; anything else → None. Never inferred from activities.
    """
    start = _parse_date(trip_start)
    if start is None:
        return None
    end = _parse_date(trip_end)
    if end is None:
        return f"From {_format_date(start)}"
    return f"{_format_date(start)} – {_format_date(end)}"


def _stored_name(name: Optional[str]) -> str:
    """The trip's name as the server holds it; an encryption envelope is empty."""
    if not name or is_encrypted_envelope(name):
        return ""
    return name


@functools.lru_cache(maxsize=16)
def _stack(weight: str, size_px: int) -> FontStack:
    """The poster's face for *weight* plus its emoji fallback, built once per
    size: coverage answers are cached per face object, so a fresh face per
    request would never hit that cache."""
    faces = [load_face(weight, size_px)]
    scales = [1.0]
    loaded = load_emoji_face(size_px)
    if loaded is not None:
        emoji_face, native = loaded
        faces.append(emoji_face)
        scales.append(size_px / native if native else 1.0)
    return FontStack(faces=tuple(faces), size_px=size_px, scales=tuple(scales))


def _runs(text: str, weight: str, size_px: int) -> List[Run]:
    """*text* split into font runs, faces chosen at :data:`_PROBE_PX`.

    ``covers()`` renders a glyph into a 48 px box: at the card's 64 px a
    period or an ellipsis sits below that box and reads as "no glyph", so the
    face is chosen at a size the poster also draws at and the run is then
    given the same face at *size_px*.
    """
    probe = _stack(weight, _PROBE_PX)
    big = _stack(weight, size_px)
    out = []
    for run in split_runs(text, probe):
        index = probe.faces.index(run.face)
        out.append(Run(run.text, big.faces[index], big.scale_for(index)))
    return out


def drawable_name(name: Optional[str]) -> Optional[str]:
    """*name* when the card's fonts can draw all of it, else None.

    Empty, an encryption envelope, or any character neither the text face nor
    the emoji face covers (asked the way the poster asks it) → None, and the
    card is drawn without a name; the page's title still carries it.
    Presentation marks (variation selectors, the zero-width joiner) do not
    count: no face has a glyph for them, and "Iceland ❄️" must keep its name.
    """
    # Cut first (see _NAME_MAX_CHARS): what lies past the cut is never drawn,
    # so it is neither checked nor part of the card's key.
    stored = " ".join(_stored_name(name).split())[:_NAME_MAX_CHARS].rstrip()
    if not stored:
        return None
    stack = _stack("bold", _PROBE_PX)
    for ch in stored:
        if ch.isspace() or ch in _PRESENTATION_MARKS:
            continue
        if not any(covers(face, ch) for face in stack.faces):
            return None
    return stored


def preview_version(name: Optional[str], date_line: Optional[str], lock_version: Any) -> str:
    """The ``v`` of the image address (Decision 7a): 12 hex characters.

    *name* is the trip's name as stored — never a page title, which may carry
    a memory's name or the fallback text; an envelope counts as empty.
    """
    payload = json.dumps([_stored_name(name), date_line or "", int(lock_version or 0)])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


# ── Drawing ──────────────────────────────────────────────────────────────────

def _mercator(lon: float, lat: float) -> Tuple[float, float]:
    lat = max(-85.051129, min(85.051129, lat))
    return math.radians(lon), math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def _cut_longitude(spans: Sequence[Tuple[float, float]]) -> float:
    """Where to cut the globe open for lines covering *spans* (west, east; in
    degrees, east possibly past 180): the eastern edge of the widest stretch of
    longitude no line touches. Lines placed from there eastwards sit side by
    side as they do on the globe, so a trip around Fiji is framed around Fiji
    and not across the whole world. -180 when the lines leave no stretch free."""
    pieces: List[Tuple[float, float]] = []
    for west, east in spans:
        if east - west >= 360.0:
            return -180.0
        start = west % 360.0
        end = start + (east - west)
        if end > 360.0:
            pieces.append((start, 360.0))
            pieces.append((0.0, end - 360.0))
        else:
            pieces.append((start, end))
    pieces.sort()
    cut, widest = -180.0, 0.0
    # The stretch before the first piece continues the one after the last.
    reach = pieces[-1][1] - 360.0
    for start, end in pieces:
        if start - reach > widest:
            cut, widest = start, start - reach
        reach = max(reach, end)
    return cut


def _projected(features: Sequence[Dict[str, Any]]) -> List[Tuple[bool, List[Tuple[float, float]]]]:
    """Each drawable feature as (is_segment, Web Mercator points).

    Longitudes are shifted by whole turns, which moves nothing on the globe:
    within a line so that no step is longer than half a turn (a leg across the
    180th meridian is drawn the short way, not back across the card), and line
    by line so that they all start within one turn east of ``_cut_longitude``.
    """
    lines: List[Tuple[bool, List[Tuple[float, float]]]] = []
    for feat in features:
        coords = (feat.get("geometry") or {}).get("coordinates") or []
        pts: List[Tuple[float, float]] = []
        for c in coords:
            if len(c) >= 2:
                lon = float(c[0])
                if pts:
                    lon -= 360.0 * round((lon - pts[-1][0]) / 360.0)
                pts.append((lon, float(c[1])))
        if pts:
            is_segment = (feat.get("properties") or {}).get("type") == "segment"
            lines.append((is_segment, pts))
    if not lines:
        return []
    wests = [min(p[0] for p in pts) for _, pts in lines]
    cut = _cut_longitude([(west, max(p[0] for p in pts))
                          for west, (_, pts) in zip(wests, lines)])
    out = []
    for west, (is_segment, pts) in zip(wests, lines):
        # The same ``west % 360`` the cut was chosen among, so the line that
        # starts exactly on the cut compares equal to it.
        start = west % 360.0
        shift = west - start - (360.0 if start < cut else 0.0)
        out.append((is_segment, [_mercator(lon - shift, lat) for lon, lat in pts]))
    return out


def _draw_route(card: Image.Image, features: Sequence[Dict[str, Any]]) -> None:
    """Fit the features into the map box and draw them, segments under tracks."""
    lines = _projected(features)
    if not lines:
        return
    xs = [p[0] for _, pts in lines for p in pts]
    ys = [p[1] for _, pts in lines for p in pts]
    min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)

    s = _SUPERSAMPLE
    left, top, right, bottom = _MAP_BOX
    box_w, box_h = (right - left) * s, (bottom - top) * s
    inner_w, inner_h = box_w - 2 * _MAP_PAD * s, box_h - 2 * _MAP_PAD * s
    span_x, span_y = max_x - min_x, max_y - min_y
    scale_candidates = [d for d in (inner_w / span_x if span_x > 0 else None,
                                    inner_h / span_y if span_y > 0 else None) if d]
    # No extent at all (one point, or every point the same): centred, any scale.
    scale = min(scale_candidates) if scale_candidates else 1.0
    cx, cy = (min_x + max_x) / 2, (min_y + max_y) / 2

    def to_px(p: Tuple[float, float]) -> Tuple[float, float]:
        return (box_w / 2 + (p[0] - cx) * scale, box_h / 2 - (p[1] - cy) * scale)

    layer = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for want_segments in (True, False):
        for is_segment, pts in lines:
            if is_segment != want_segments:
                continue
            color = _SEGMENT if is_segment else _TRACK
            width = (_SEGMENT_WIDTH if is_segment else _TRACK_WIDTH) * s
            # Points closer than one output pixel add nothing but time.
            px: List[Tuple[float, float]] = []
            for p in pts:
                q = to_px(p)
                if not px or abs(q[0] - px[-1][0]) >= s or abs(q[1] - px[-1][1]) >= s:
                    px.append(q)
            if len(px) >= 2:
                draw.line(px, fill=color, width=width, joint="curve")
            else:
                r = _DOT_RADIUS * s
                x, y = px[0]
                draw.ellipse((x - r, y - r, x + r, y + r), fill=color)
    layer = layer.resize((right - left, bottom - top), Image.LANCZOS)
    card.alpha_composite(layer, (left, top))


def _width(text: str, weight: str, size_px: int) -> float:
    return measure_runs(_runs(text, weight, size_px))


def _wrap(text: str, weight: str, size_px: int, max_width: float,
          max_lines: int) -> List[str]:
    """Greedy word wrap; a single word wider than a line keeps its own line.

    Stops once it has one line more than *max_lines* — enough for the caller
    to know the text was cut."""
    lines: List[str] = []
    current = ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if not current or _width(trial, weight, size_px) <= max_width:
            current = trial
        else:
            lines.append(current)
            if len(lines) > max_lines:
                return lines
            current = word
    if current:
        lines.append(current)
    return lines


def _fit_line(text: str, weight: str, size_px: int, max_width: float,
              force_ellipsis: bool) -> str:
    """*text* cut by characters (a long word has no space to wrap at) so that
    it fits, with an ellipsis when anything was cut or *force_ellipsis*.

    The longest fitting prefix is found by bisection: a logarithmic number of
    measures, not one per character removed."""
    if not force_ellipsis and _width(text, weight, size_px) <= max_width:
        return text

    def fits(n: int) -> bool:
        return _width(text[:n].rstrip() + "…", weight, size_px) <= max_width

    lo, hi = 0, len(text)  # fits(lo) is assumed; find the largest n that fits
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fits(mid):
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


def _draw_text_line(card: Image.Image, text: str, weight: str, size_px: int,
                    x: int, y: int, fill: Tuple[int, int, int]) -> None:
    """Draw one line run by run: Pillow has no font fallback of its own, and a
    fixed-strike colour emoji face is drawn at its strike and scaled down."""
    draw = ImageDraw.Draw(card)
    stack = _stack(weight, size_px)
    ascent = stack.primary.getmetrics()[0]
    offset = 0.0
    for run in _runs(text, weight, size_px):
        if run.text.strip():
            if run.scaled:
                face = run.face
                w = max(1, round(draw.textlength(run.text, font=face)))
                a, d = face.getmetrics()
                tile = Image.new("RGBA", (w, max(1, a + d)), (0, 0, 0, 0))
                ImageDraw.Draw(tile).text((0, 0), run.text, font=face, embedded_color=True)
                tile = tile.resize((max(1, round(w * run.scale)),
                                    max(1, round((a + d) * run.scale))), Image.LANCZOS)
                dy = max(0, ascent - round(a * run.scale))
                card.alpha_composite(tile, (round(x + offset), y + dy))
            else:
                draw.text((round(x + offset), y), run.text, font=run.face, fill=fill,
                          embedded_color=run.face is not stack.primary)
        offset += run.advance


def render_card(features: Sequence[Dict[str, Any]], name: Optional[str],
                date_line: Optional[str]) -> bytes:
    """The 1200×630 card as PNG bytes.

    *name* is drawn only when given (pass :func:`drawable_name`'s answer),
    ellipsised to at most two lines; then the date line and the mark. Without
    drawable geometry the card shows the words alone.
    """
    card = Image.new("RGBA", (WIDTH, HEIGHT), _BACKGROUND + (255,))
    draw = ImageDraw.Draw(card)
    draw.rounded_rectangle(_MAP_BOX, radius=24, fill=_PANEL)
    _draw_route(card, features)

    text_w = _TEXT_RIGHT - _MARGIN

    lines: List[str] = []
    if name:
        wrapped = _wrap(name[:_NAME_MAX_CHARS], "bold", _NAME_PX, text_w, _NAME_LINES)
        lines = wrapped[:_NAME_LINES]
        cut = len(wrapped) > _NAME_LINES
        lines = [_fit_line(line, "bold", _NAME_PX, text_w, cut and i == len(lines) - 1)
                 for i, line in enumerate(lines)]

    name_lh = round(_NAME_PX * 1.18)
    date_lh = round(_DATE_PX * 1.3)
    block_h = len(lines) * name_lh + (date_lh if date_line else 0)
    if lines and date_line:
        block_h += 18
    # The words sit centred in the space above the mark, under a short accent rule.
    mark_y = HEIGHT - _MARGIN - _MARK_PX
    y = max(_MARGIN + 30, (mark_y - 40 - block_h) // 2 + 20)
    draw.rectangle((_MARGIN, y - 30, _MARGIN + 72, y - 22), fill=_ACCENT)
    for line in lines:
        _draw_text_line(card, line, "bold", _NAME_PX, _MARGIN, y, _NAME)
        y += name_lh
    if date_line:
        if lines:
            y += 18
        _draw_text_line(card, _fit_line(date_line, "medium", _DATE_PX, text_w, False),
                        "medium", _DATE_PX, _MARGIN, y, _DATES)
    _draw_text_line(card, _fit_line(BRAND_MARK, "regular", _MARK_PX, text_w, False),
                    "regular", _MARK_PX, _MARGIN, mark_y, _MARK)

    buf = io.BytesIO()
    card.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ── The in-process card cache (Decision 7) ───────────────────────────────────

_cards: "OrderedDict[Tuple[int, str], bytes]" = OrderedDict()
_cards_lock = threading.Lock()

# token -> (weak reference to the trip object last seen, its content digest)
_memo: "OrderedDict[str, Tuple[weakref.ref, str]]" = OrderedDict()
_memo_lock = threading.Lock()

_card_locks: Dict[str, threading.Lock] = {}
_card_locks_guard = threading.Lock()


def _card_lock(token: str) -> threading.Lock:
    """The card's own per-token lock — never the share tiles' one."""
    with _card_locks_guard:
        return _card_locks.setdefault(token, threading.Lock())


def _digest(name: Optional[str], date_line: Optional[str],
            features: Sequence[Dict[str, Any]]) -> str:
    """What the card shows: the name as drawn, the date line and the drawn
    geometry (feature kind and coordinates, nothing else of the feature)."""
    h = hashlib.sha256()
    h.update(json.dumps([name or "", date_line or ""]).encode("utf-8"))
    for feat in features:
        kind = (feat.get("properties") or {}).get("type", "activity")
        coords = (feat.get("geometry") or {}).get("coordinates") or []
        h.update(b"\x00" + str(kind).encode("utf-8") + b"\x01")
        h.update(repr(coords).encode("ascii"))
    return h.hexdigest()


def _cached_card(key: Tuple[int, str]) -> Optional[bytes]:
    with _cards_lock:
        png = _cards.get(key)
        if png is not None:
            _cards.move_to_end(key)
        return png


def _store_card(key: Tuple[int, str], png: bytes) -> None:
    with _cards_lock:
        _cards[key] = png
        _cards.move_to_end(key)
        while len(_cards) > _CARD_CACHE_SIZE:
            _cards.popitem(last=False)


def _remembered_digest(token: str, trip_obj: Any) -> Optional[str]:
    with _memo_lock:
        entry = _memo.get(token)
        if entry is None or entry[0]() is not trip_obj:
            return None
        _memo.move_to_end(token)
        return entry[1]


def _remember(token: str, trip_obj: Any, digest: str) -> None:
    with _memo_lock:
        _memo[token] = (weakref.ref(trip_obj), digest)
        _memo.move_to_end(token)
        while len(_memo) > _MEMO_SIZE:
            _memo.popitem(last=False)


def card_for(token: str, trip_obj: Any, build_features: Callable[[], List[Dict[str, Any]]],
             name: Optional[str], date_line: Optional[str]) -> bytes:
    """The card for *token*'s trip, drawn only when nothing cached matches.

    *trip_obj* is the share lookup's cached trip: while the lookup keeps
    returning that same object, its digest is remembered and the card is
    served without building features or hashing anything. A new object (an
    edit evicted the lookup, or its 60 s ran out) costs one feature build and
    one hash, and a render only if what the card shows has changed.
    """
    with _card_lock(token):
        features = None
        digest = _remembered_digest(token, trip_obj)
        if digest is None:
            features = build_features()
            digest = _digest(name, date_line, features)
            _remember(token, trip_obj, digest)
        key = (RENDER_VERSION, digest)
        png = _cached_card(key)
        if png is not None:
            return png
        if features is None:
            features = build_features()
        png = render_card(features, name, date_line)
        _store_card(key, png)
        return png
