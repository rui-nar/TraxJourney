"""The public marketing site: settings, crawler files and page headers (#710).

Two settings, both off by default (docs/plans/CRAWLABLE_HOME_PLAN.md D2):
``MARKETING_SITE`` serves the marketing pages, ``SITE_INDEXABLE`` lets search
engines index this host. Both are read per call, like ``billing_enabled()``.
"""
from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image

from src.web_pages.polarsteps_content import MEDIA_SLOTS

_TRUE = ("1", "true", "yes", "on")

#: Marketing pages, in sitemap order: ``(path, changefreq)``. Later pages
#: register here and so are listed in the sitemap and left indexable.
PAGES: list[tuple[str, str]] = [
    ("/", "weekly"),
    ("/polarsteps-alternative", "monthly"),
    ("/import-from-polarsteps", "monthly"),
]

#: Where the optional screenshots of the pages live (#711, plan Decision 7):
#: the owner drops them in, by a volume or in the image, with no code change.
MEDIA_DIR = Path(__file__).resolve().parents[2] / "assets" / "site"

#: The only file names ``/site-media/`` serves, one per screenshot slot.
MEDIA_NAMES: tuple[str, ...] = tuple(f"polarsteps-{slot}.png" for slot in MEDIA_SLOTS)

#: The URL prefix the media route owns.
MEDIA_PREFIX = "/site-media/"

#: The legal pages are always indexable on a server that sets SITE_INDEXABLE.
_LEGAL_PATHS = ("/privacy", "/terms")

#: The two images the pages show a search engine (og:image and the icon).
_IMAGE_PATHS = ("/favicon.png", "/icons/Icon-512.png")

#: Decision 4: a signed-in visitor goes to the app; the session lives in
#: localStorage, not a cookie, so only the browser can tell. It only chooses
#: between two of our own paths and never reads the token's value.
REDIRECT_SCRIPT = (
    "try{if(localStorage.getItem('flutter.traxjourney_jwt'))"
    "location.replace('/start')}catch(e){}"
)


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUE


def marketing_enabled() -> bool:
    """Serve the marketing pages (off on a self-hosted server)."""
    return _flag("MARKETING_SITE")


def indexable() -> bool:
    """Let search engines index this host (on in production only)."""
    return _flag("SITE_INDEXABLE")


def sitemap_served() -> bool:
    return marketing_enabled() and indexable()


def public_origin() -> str:
    return (os.environ.get("FRONTEND_ORIGIN") or "http://localhost:5500").rstrip("/")


def indexable_paths() -> frozenset[str]:
    """Paths that may be indexed when ``indexable()``; all others say noindex."""
    paths = set(_LEGAL_PATHS) | set(_IMAGE_PATHS)
    if marketing_enabled():
        paths.update(path for path, _ in PAGES)
        paths.update(MEDIA_PREFIX + name for name in MEDIA_NAMES if media_path(name))
    return frozenset(paths)


def media_path(name: str) -> Path | None:
    """The screenshot file ``name`` names, or None when it is not one of
    :data:`MEDIA_NAMES` or the file is absent.

    The name is only compared: the path is built from the listed name, never
    from the caller's text.
    """
    for known in MEDIA_NAMES:
        if name == known:
            path = MEDIA_DIR / known
            return path if path.is_file() else None
    return None


def media_size(name: str) -> tuple[int, int] | None:
    """Width and height of the screenshot ``name``, read from the PNG itself;
    None when it is absent or not a readable PNG (the page then shows no
    image). Only the header is read."""
    path = media_path(name)
    if path is None:
        return None
    try:
        with Image.open(path) as img:
            if img.format != "PNG":
                return None
            return img.size
    except (OSError, Image.DecompressionBombError):
        return None


def sitemap_paths() -> list[str]:
    return [path for path, _ in PAGES] + list(_LEGAL_PATHS)


def robots_txt() -> str:
    """Forbid nothing: a ``Disallow`` would keep a crawler from reading the
    ``noindex`` of a URL and let a linked bare address into results (D7)."""
    lines = ["User-agent: *", "Disallow:"]
    if sitemap_served():
        lines.append(f"Sitemap: {public_origin()}/sitemap.xml")
    return "\n".join(lines) + "\n"


def sitemap_xml() -> str:
    origin = public_origin()
    freq = dict(PAGES)
    urls = []
    for path in sitemap_paths():
        entry = f"<loc>{escape(origin + path)}</loc>"
        if path in freq:
            entry += f"<changefreq>{freq[path]}</changefreq>"
        urls.append(f"<url>{entry}</url>")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(urls) + "\n</urlset>\n"
    )


_SCRIPT_HASH = base64.b64encode(
    hashlib.sha256(REDIRECT_SCRIPT.encode("utf-8")).digest()).decode("ascii")

_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
    f"font-src 'self'; script-src 'sha256-{_SCRIPT_HASH}'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def page_headers() -> dict[str, str]:
    """Headers of a marketing page. The robots header is the middleware's."""
    return {"Cache-Control": "no-cache", "Content-Security-Policy": _CSP}
