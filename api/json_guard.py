"""Refuse a JSON request body holding a value no trip may hold (issue #462).

Python's JSON parser reads ``NaN``, ``Infinity``, a literal too large for a
float, an integer of any length and a lone ``\\ud800`` escape, and pydantic
passes them all on unless a field says otherwise. Stored, each breaks the
trip: the client's JSON parser refuses the first two, SQLite refuses to bind
the last two, and the trip-file import refuses all of them, so a trip holding
one could not be exported and imported back.

The trip-file import checks a whole document for these with
:func:`src.project.traxj_schema._bad_value`; this runs the same check on every
JSON request body, in front of every route, so that no field of any endpoint,
however loosely its model types it, can store one. A body that is not valid
JSON is left to the route, which answers it as it always has.

It reads the body before any route or authentication does, so it bounds what
it reads: past :data:`MAX_JSON_BYTES` it answers 413, by the declared length
before reading a byte, or as soon as the bytes that arrive pass it. A body
sent without a Content-Type is judged as JSON: FastAPI parsed one as JSON
before 0.132, and the requirements' floor is not all that stands between.

A body of any other type is bounded too (integrated review I1-1): FastAPI and
Starlette read it, into memory or a spooled temp file, before a route's own
check or its authentication runs, so an anonymous endless ``text/plain`` body
would otherwise be buffered until the process ran out of memory. It is not
held here, only counted as the route reads it: past :data:`MAX_OTHER_BYTES`,
or past the larger limit of a route that takes uploads (:data:`_UPLOAD_LIMITS`),
it is answered 413, by the declared length before the route runs, or as soon
as the bytes that arrive pass it, the route then seeing the client gone.
"""
from __future__ import annotations

import importlib
import json
import re
from email.message import Message
from functools import lru_cache

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from src.project.traxj_schema import _bad_value
from src.utils.logging import request_id_var

#: The largest JSON body read, 50 MB. The largest the app sends is a track
#: edit: 69 bytes a point measured, so 12 MB for a 48-hour activity recorded
#: at 1 Hz (170,000 points); the encrypted-fields update of the same activity
#: is less (51 bytes a point). Four times the first leaves room for any real
#: activity, and it is the budget MAX_IMPORT_BYTES already gives a trip file.
MAX_JSON_BYTES = 50 * 1024 * 1024

#: The largest body of any other type read where no upload limit below
#: applies, 1 MB. Those routes take a form or a webhook at most: the largest
#: limit any of them sets itself is the Stripe webhook's 256 KB, and the
#: Apple callback's 128 KB is the largest form. 1 MB is also the most
#: Starlette keeps of one multipart form field.
MAX_OTHER_BYTES = 1024 * 1024

#: Room above an upload's file limit for the multipart envelope (boundaries,
#: part headers) and the form fields beside the file: 1 MB, the most Starlette
#: keeps of one field. Looser than the routes' own checks on purpose, so a
#: route keeps answering an upload just over its file limit itself.
_MULTIPART_ALLOWANCE = 1024 * 1024

#: The routes that take an upload, each with the module constant that is its
#: file limit, read per request so the route and this always agree. A route
#: not listed here gets :data:`MAX_OTHER_BYTES`.
_UPLOAD_LIMITS = (
    ("POST", "/api/projects/{trip_id}/activities/gpx/inspect", "src.gpx.importer", "MAX_IMPORT_BYTES"),
    ("POST", "/api/projects/{trip_id}/activities/import-gpx", "src.gpx.importer", "MAX_IMPORT_BYTES"),
    ("POST", "/api/projects/{trip_id}/activities/import-gpx-tracks", "src.gpx.importer",
     "MAX_IMPORT_BYTES"),
    ("POST", "/api/journal/{journal_id}/photos", "api.journal", "_MAX_PHOTO_UPLOAD_BYTES"),
    ("PUT", "/api/journal/{journal_id}/photos/{old_uuid}/replace", "api.journal",
     "_MAX_PHOTO_UPLOAD_BYTES"),
    ("POST", "/api/memories/{memory_id}/photos", "api.memories", "_MAX_PHOTO_UPLOAD_BYTES"),
    ("PUT", "/api/memories/{memory_id}/photos/{old_uuid}/replace", "api.memories",
     "_MAX_PHOTO_UPLOAD_BYTES"),
    ("POST", "/api/people/{person_id}/avatar", "api.people", "_MAX_AVATAR_UPLOAD_BYTES"),
    ("POST", "/api/projects/import", "api.project_transfer", "MAX_IMPORT_BYTES"),
    ("POST", "/api/projects/import-zip", "api.project_transfer", "MAX_ZIP_IMPORT_BYTES"),
)


@lru_cache(maxsize=None)
def _template_pattern(template: str) -> re.Pattern:
    """*template*'s ``{param}`` as one path segment, as Starlette matches it."""
    parts = re.split(r"\{[^}]+\}", template)
    return re.compile("[^/]+".join(re.escape(p) for p in parts) + r"\Z")


def _other_limit(scope: Scope):
    """(bytes read at most, file limit to name) for a body that is not JSON."""
    method, path = scope.get("method"), scope.get("path", "")
    for verb, template, module, name in _UPLOAD_LIMITS:
        if verb == method and _template_pattern(template).match(path):
            limit = getattr(importlib.import_module(module), name)
            return limit + _MULTIPART_ALLOWANCE, limit
    return MAX_OTHER_BYTES, MAX_OTHER_BYTES


def _is_json(scope: Scope) -> bool:
    for name, value in scope.get("headers") or ():
        if name == b"content-type":
            message = Message()
            message["content-type"] = value.decode("latin-1")
            subtype = message.get_content_subtype()
            return (message.get_content_maintype() == "application"
                    and (subtype == "json" or subtype.endswith("+json")))
    return True                         # none given: judged as JSON


def _declared_length(scope: Scope):
    for name, value in scope.get("headers") or ():
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


def body_fault(body: bytes):
    """What no trip may hold in the JSON *body*, or None."""
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):
        return None                     # not JSON: the route answers it
    if not isinstance(document, (dict, list)):
        return None
    return _bad_value(document)


def _answer(status: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status,
                        content={"detail": detail, "request_id": request_id_var.get()})


def _too_large(limit=None) -> JSONResponse:
    limit = MAX_JSON_BYTES if limit is None else limit
    gb = 1024 * 1024 * 1024
    shown = (f"{limit // gb} GB" if limit >= gb and limit % gb == 0
             else f"{limit // (1024 * 1024)} MB")
    return _answer(413, f"The request is too large. The limit is {shown}.")


class RefuseUnstorableJson:
    """ASGI middleware: 413 for a JSON body past the cap, 422 for one
    holding a value no trip may hold; 413 for a body of another type past
    its route's cap."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if not _is_json(scope):
            await self._bound_other(scope, receive, send)
            return
        declared = _declared_length(scope)
        if declared is not None and declared > MAX_JSON_BYTES:
            await _too_large()(scope, receive, send)
            return
        chunks = []
        size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":   # the client went away
                await self.app(scope, _replay([message], receive), send)
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_JSON_BYTES:
                await _too_large()(scope, receive, send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        fault = body_fault(body)
        if fault is not None:
            await _answer(422, f"The request holds a value that cannot be stored: {fault}.")(
                scope, receive, send)
            return
        await self.app(scope, _replay(
            [{"type": "http.request", "body": body, "more_body": False}], receive), send)


    async def _bound_other(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass a non-JSON body through as it streams, 413 once past its cap.

        Past the cap the 413 is sent here and the route is told the client
        went away; whatever it then sends or raises is dropped, its answer
        having been given.
        """
        limit, shown = _other_limit(scope)
        declared = _declared_length(scope)
        if declared is not None and declared > limit:
            await _too_large(shown)(scope, receive, send)
            return
        seen = 0
        started = False
        refused = False

        async def counted() -> dict:
            nonlocal seen, refused
            if refused:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    refused = True
                    if not started:
                        await _too_large(shown)(scope, receive, send)
                    return {"type": "http.disconnect"}
            return message

        async def guarded(message: dict) -> None:
            nonlocal started
            if refused:
                return
            started = True
            await send(message)

        try:
            await self.app(scope, counted, guarded)
        except Exception:
            if not refused:
                raise


def _replay(messages, receive: Receive) -> Receive:
    """A receive channel that hands out *messages*, then the real one."""
    pending = list(messages)

    async def replayed():
        if pending:
            return pending.pop(0)
        return await receive()
    return replayed
