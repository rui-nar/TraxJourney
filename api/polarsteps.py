"""Polarsteps integration endpoints (unofficial cookie-based API).

Routes:
    GET    /api/polarsteps/status              — connection status
    POST   /api/polarsteps/connect             — validate & store remember_token
    DELETE /api/polarsteps/disconnect          — remove stored token
    GET    /api/polarsteps/trips               — list user's trips
    GET    /api/polarsteps/trips/{id}/steps    — list published steps for a trip
"""
from __future__ import annotations

from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlmodel import select

from api.deps import get_current_user
from api.project_access import resolve_trip
from models.db import get_session
from models.project_db import DBMemory
from models.user import PolarstepsToken
from src.api.polarsteps_client import PolarstepsClient, format_step, format_trip
from src.project.memory_match import step_key
from src.utils.logging import get_logger

router = APIRouter(prefix="/api/polarsteps", tags=["polarsteps"])

_log = get_logger(__name__)

# Single-sourced so the client can reliably distinguish a Polarsteps cookie
# expiry from an app-JWT expiry (which uses "Token expired"). The substring
# "polarsteps" is the marker the Flutter client keys off — keep it in here.
POLARSTEPS_TOKEN_EXPIRED_DETAIL = "Polarsteps token expired"


# ── Response schemas ──────────────────────────────────────────────────────────

class PolarstepsStatusOut(BaseModel):
    connected: bool = Field(description="True if a Polarsteps token is stored for this user")
    username: Optional[str] = Field(None, description="Polarsteps username, or null if not connected")


class ConnectedOut(BaseModel):
    connected: bool = Field(description="Always true on success")
    username: str = Field(description="Polarsteps username verified from the API")


class DisconnectedOut(BaseModel):
    connected: bool = Field(False, description="Always false after disconnecting")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_token(user_info_id: int) -> PolarstepsToken | None:
    with get_session() as sess:
        return sess.exec(
            select(PolarstepsToken).where(PolarstepsToken.user_info_id == user_info_id)
        ).first()


def _require_client(user_info_id: int) -> PolarstepsClient:
    tok = _get_token(user_info_id)
    if tok is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Polarsteps not connected",
        )
    return PolarstepsClient(tok.remember_token)


def _persist_rotated_token(user_info_id: int, client: PolarstepsClient) -> None:
    """If Polarsteps refreshed the remember_token cookie, store the new value.

    Best-effort session extension: Polarsteps has no refresh endpoint, so the
    only way to keep a user connected is to capture any rotated cookie. No-op if
    the token is unchanged or the row vanished (disconnected concurrently).
    """
    if not getattr(client, "token_rotated", False):
        return
    with get_session() as sess:
        tok = sess.exec(
            select(PolarstepsToken).where(PolarstepsToken.user_info_id == user_info_id)
        ).first()
        if tok is not None:
            tok.remember_token = client.current_token
            sess.commit()


# ── Status ────────────────────────────────────────────────────────────────────

@router.get("/status", response_model=PolarstepsStatusOut,
            summary="Get Polarsteps connection status")
def polarsteps_status(
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Return whether the current user has a stored Polarsteps token."""
    user_info_id = int(current_user["sub"])
    tok = _get_token(user_info_id)
    if tok is None:
        return {"connected": False, "username": None}
    return {"connected": True, "username": tok.polarsteps_username}


# ── Connect ───────────────────────────────────────────────────────────────────

class ConnectRequest(BaseModel):
    remember_token: str = Field(description="Polarsteps `remember_token` cookie value")


def _is_malformed_token(token: str) -> bool:
    """True if `token` doesn't look like a Polarsteps remember_token.

    A well-formed token is "{user_id}|{hash}" (see PolarstepsClient). Given a
    token missing the "|" separator or with a non-numeric/non-positive prefix,
    PolarstepsClient silently falls back to user_id=0, and Polarsteps then
    404s on that garbage id — surfacing as a confusing "Could not reach
    Polarsteps: 404" instead of naming the actual problem, an invalid token.
    """
    parts = token.split("|", 1)
    if len(parts) != 2 or not parts[1]:
        return True
    try:
        return int(parts[0]) <= 0
    except ValueError:
        return True


@router.post("/connect", response_model=ConnectedOut, summary="Connect Polarsteps account")
def polarsteps_connect(
    body: ConnectRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Validate a Polarsteps remember_token against the Polarsteps API and store it.

    Returns the verified username on success. Returns 401 if the token is
    malformed or rejected by Polarsteps, and 502 if Polarsteps is unreachable.
    """
    user_info_id = int(current_user["sub"])
    token = body.remember_token.strip()
    if _is_malformed_token(token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Polarsteps token — token format not recognised",
        )
    client = PolarstepsClient(token)
    try:
        me = client.get_me()
    except PermissionError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Polarsteps token — please check and try again",
        )
    except Exception as exc:
        _log.exception("polarsteps connect failed user_id=%s", user_info_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not reach Polarsteps: {exc}",
        )

    ps_user_id: int = me.get("id") or 0
    ps_username: str = me.get("username") or me.get("email") or str(ps_user_id)

    with get_session() as sess:
        tok = sess.exec(
            select(PolarstepsToken).where(PolarstepsToken.user_info_id == user_info_id)
        ).first()
        if tok is None:
            tok = PolarstepsToken(user_info_id=user_info_id)
            sess.add(tok)
        tok.remember_token = body.remember_token.strip()
        tok.polarsteps_user_id = ps_user_id
        tok.polarsteps_username = ps_username
        sess.commit()

    return {"connected": True, "username": ps_username}


# ── Disconnect ────────────────────────────────────────────────────────────────

@router.delete("/disconnect", response_model=DisconnectedOut,
               summary="Disconnect Polarsteps account")
def polarsteps_disconnect(
    current_user: Annotated[dict, Depends(get_current_user)],
):
    """Remove the stored Polarsteps token. No-op if not connected."""
    user_info_id = int(current_user["sub"])
    with get_session() as sess:
        tok = sess.exec(
            select(PolarstepsToken).where(PolarstepsToken.user_info_id == user_info_id)
        ).first()
        if tok is not None:
            sess.delete(tok)
            sess.commit()
    return {"connected": False}


# ── Trips ─────────────────────────────────────────────────────────────────────

@router.get("/trips", summary="List Polarsteps trips")
def polarsteps_trips(
    current_user: Annotated[dict, Depends(get_current_user)],
) -> list[dict]:
    """Return all trips for the connected Polarsteps account."""
    user_info_id = int(current_user["sub"])
    tok = _get_token(user_info_id)
    if tok is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Polarsteps not connected",
        )
    client = PolarstepsClient(tok.remember_token)
    try:
        raw_trips = client.get_trips(tok.polarsteps_user_id)
    except PermissionError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=POLARSTEPS_TOKEN_EXPIRED_DETAIL)
    except Exception as exc:
        _log.exception("polarsteps trips fetch failed user_id=%s", user_info_id)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    _persist_rotated_token(user_info_id, client)
    return [format_trip(t) for t in raw_trips]


# ── Steps ─────────────────────────────────────────────────────────────────────

@router.get("/trips/{trip_id}/steps", summary="List steps for a Polarsteps trip")
def polarsteps_trip_steps(
    trip_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
    for_trip: Optional[str] = None,
) -> list[dict]:
    """Return all published steps for a trip.

    If `for_trip` (our trip's `trip_id`; the path `trip_id` is the Polarsteps
    trip) is provided, each step will include an `already_imported` flag
    indicating whether a memory with that Polarsteps step ID already exists in
    that trip. A step matched by its Polarsteps step ID also carries
    `memory_id`, the id of the memory that holds it; a step matched only by
    name+date (a memory imported before step IDs existed) carries none.
    """
    user_info_id = int(current_user["sub"])
    client = _require_client(user_info_id)
    try:
        raw_steps = client.get_trip_steps(trip_id)
    except PermissionError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=POLARSTEPS_TOKEN_EXPIRED_DETAIL)
    except Exception as exc:
        _log.exception("polarsteps trip steps fetch failed user_id=%s trip_id=%s", user_info_id, trip_id)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    _persist_rotated_token(user_info_id, client)

    imported_ids: dict[int, int] = {}
    existing_name_dates: set[tuple[str | None, str | None]] = set()
    if for_trip:
        with get_session() as sess:
            try:
                proj = resolve_trip(sess, user_info_id, for_trip)
            except HTTPException:
                # Every step then reads already_imported=false: say why (#681 R1-2).
                _log.warning("polarsteps steps: for_trip not resolved user_id=%s for_trip=%r",
                             user_info_id, for_trip)
                proj = None
            if proj:
                rows = sess.exec(
                    select(DBMemory.polarsteps_step_id, DBMemory.id).where(
                        DBMemory.project_id == proj.id,
                        DBMemory.polarsteps_step_id.is_not(None),
                    )
                ).all()
                imported_ids = {step_id: memory_id for step_id, memory_id in rows}

                # Fallback for memories imported before polarsteps_step_id existed:
                # match by normalized (name, date) so they're still recognised as
                # already imported. step_key is shared with the write path so the
                # two never disagree (the cause of duplicate imports).
                name_date_rows = sess.exec(
                    select(DBMemory.name, DBMemory.date).where(
                        DBMemory.project_id == proj.id,
                        DBMemory.polarsteps_step_id.is_(None),
                    )
                ).all()
                existing_name_dates = {step_key(r[0], r[1]) for r in name_date_rows}

    steps = [format_step(s) for s in raw_steps]
    for s in steps:
        by_id = s.get('id') in imported_ids
        by_name_date = step_key(s.get('name'), s.get('date')) in existing_name_dates
        s['already_imported'] = by_id or by_name_date
        if by_id:
            s['memory_id'] = imported_ids[s['id']]
    return steps
