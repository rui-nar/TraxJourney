"""The share page's link-preview tags (issue #712).

``/share/<token>`` answers with the Flutter shell; a chat app that is given
the link reads only its ``<head>``. These pure functions build the trip's
title, description and image address and write them into the shell's text,
so a pasted link shows the trip instead of the generic app.

Only the trip's name and declared dates are used — what the link already
shows to anyone who opens it — plus, for a with-memories link to one memory,
that memory's name when it is not encrypted. Every value is HTML-escaped for
an attribute and every URL part is quoted. The shell is edited by slicing at
anchors found in it, never with a regular-expression replacement string, so
a backslash in a name is only a character.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import quote

from src import share_preview
from src.brand import APP_NAME
from src.utils.encryption_check import is_encrypted_envelope

#: The title when the trip has no readable name.
FALLBACK_TITLE = f"A trip on {APP_NAME}"

_TITLE_OPEN = re.compile(r"<title\b[^>]*>", re.IGNORECASE)
_TITLE_CLOSE = re.compile(r"</title\s*>", re.IGNORECASE)
_HEAD_CLOSE = re.compile(r"</head\s*>", re.IGNORECASE)
_DESCRIPTION = re.compile(
    r"""<meta\b[^>]*\bname\s*=\s*["']?description["']?[^>]*>""", re.IGNORECASE)


@dataclass(frozen=True)
class ShareHead:
    title: str
    description: str
    url: str
    image: str


def _readable(name: Any) -> str:
    """*name* when it is text worth showing, else ''. An envelope is empty."""
    if not isinstance(name, str) or not name.strip() or is_encrypted_envelope(name):
        return ""
    return name


def _memory_name(project: Any, memory_public_id: str) -> str:
    """The readable name of the trip's memory *memory_public_id*, else ''."""
    for mem in getattr(project, "memories", None) or []:
        if getattr(mem, "public_id", None) == memory_public_id:
            return _readable(getattr(mem, "name", None))
    return ""


def build_tags(project: Any, token: str, token_type: str,
               memory_public_id: Optional[str], origin: str) -> ShareHead:
    """The preview of *token*'s page (Decisions 3 and 4).

    A ``?memory=`` id changes the title only for the with-memories token, a
    memory of this trip, and a name that is not encrypted; in every other
    case the tags are the trip's. The image is the trip's in all cases, under
    the ``v`` the image route answers with long caching.
    """
    trip_title = _readable(project.name) or FALLBACK_TITLE
    title = trip_title
    memory_used = False
    if token_type == "full" and memory_public_id:
        memory_name = _memory_name(project, memory_public_id)
        if memory_name:
            title = f"{memory_name} · {trip_title}"
            memory_used = True

    line = share_preview.date_line(project.trip_start, project.trip_end)
    description = (f"{line} · shared on {APP_NAME}" if line
                   else f"A trip shared on {APP_NAME}")

    quoted_token = quote(token, safe="")
    url = f"{origin}/share/{quoted_token}"
    if memory_used:
        url += f"?memory={quote(memory_public_id, safe='')}"
    # The trip's stored name, never the title: the image route hashes the same.
    version = share_preview.preview_version(project.name, line, project.lock_version)
    image = f"{origin}/api/share/{quoted_token}/preview.png?v={quote(version, safe='')}"
    return ShareHead(title=title, description=description, url=url, image=image)


def _attr(value: str) -> str:
    return html.escape(value, quote=True)


def _tags(head: ShareHead) -> str:
    def prop(name: str, value: str) -> str:
        return f'<meta property="{name}" content="{_attr(value)}">\n'

    def named(name: str, value: str) -> str:
        return f'<meta name="{name}" content="{_attr(value)}">\n'

    return (
        prop("og:title", head.title)
        + prop("og:description", head.description)
        + prop("og:url", head.url)
        + prop("og:type", "website")
        + prop("og:site_name", APP_NAME)
        + prop("og:image", head.image)
        + prop("og:image:width", str(share_preview.WIDTH))
        + prop("og:image:height", str(share_preview.HEIGHT))
        + named("twitter:card", "summary_large_image")
        + named("twitter:title", head.title)
    )


def inject(shell_text: str, head: ShareHead) -> str:
    """*shell_text* with *head* written into its ``<head>`` (Decision 1).

    The first ``<title>…</title>`` and the ``<meta name="description">`` are
    replaced and the tags inserted before the first ``</head>``; everything
    else is the shell's text unchanged. Without a ``</head>`` or a title
    inside the head, *shell_text* is returned as it is.
    """
    head_close = _HEAD_CLOSE.search(shell_text)
    if head_close is None:
        return shell_text
    end = head_close.start()
    title_open = _TITLE_OPEN.search(shell_text, 0, end)
    title_close = _TITLE_CLOSE.search(shell_text, title_open.end(), end) if title_open else None
    if title_close is None:
        return shell_text

    # (start, stop, text): the slices to swap, in document order.
    edits = [(title_open.start(), title_close.end(), f"<title>{_attr(head.title)}</title>")]
    description = f'<meta name="description" content="{_attr(head.description)}">'
    meta = _DESCRIPTION.search(shell_text, 0, end)
    if meta is not None:
        edits.append((meta.start(), meta.end(), description))
        extra = ""
    else:
        # A shell without one still gets the trip's description.
        extra = description + "\n"
    edits.append((end, end, extra + _tags(head)))
    edits.sort(key=lambda e: e[0])

    out = []
    pos = 0
    for start, stop, text in edits:
        out.append(shell_text[pos:start])
        out.append(text)
        pos = stop
    out.append(shell_text[pos:])
    return "".join(out)
