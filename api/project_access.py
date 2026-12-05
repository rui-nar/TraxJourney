"""Central project-access resolver (issue #106 — travel companion; issue #109
— companion roles).

Single place that turns ``(caller, name, ?owner)`` into a ``DBProject`` row.
Every router that used to inline a ``(user_info_id, name)`` ownership lookup
now calls :func:`resolve_project` instead, then threads ``row.user_info_id``
(the project *owner*) into the repo / cache / background-task calls that
follow.

Access model — four tiers, ranked low to high:

- **viewer**   — read-only. Sees the trip but can't mutate anything.
- **editor**   — viewer + content mutations (day-meta, activities, segments,
  memories, people/groups/encounters, imports). No owner-tier operations.
- **co-owner** — editor + rename, share links, member management (invite
  create/revoke, removing editors/viewers). Cannot remove/demote another
  co-owner, delete the trip, or transfer ownership — those stay owner-only.
- **owner**    — full access. Not a ``projectmember`` row; implicit from
  ``DBProject.user_info_id``.

Every access-checking function takes ``min_role``: the caller passes iff
their tier is >= ``min_role`` in the ranking above.
"""
from __future__ import annotations

from typing import Annotated, List, Optional, Sequence

from fastapi import HTTPException, Query, status
from sqlmodel import select

from models.project_db import DBJournalEntry, DBProject, DBProjectItem, DBProjectMember

# Shared ``?owner=`` query-param dependency for project-scoped routes. Absent
# (None) means "my own project"; a companion passes the owner's user id.
OwnerParam = Annotated[
    Optional[int],
    Query(
        alias="owner",
        description="Project owner's user id for shared-access routing; "
                    "omit to access your own project.",
    ),
]

# Rank order for the four access tiers — higher satisfies a lower min_role.
_ROLE_RANK = {"viewer": 0, "editor": 1, "co-owner": 2, "owner": 3}

_MIN_ROLE_DETAIL = {
    "editor": "You need editor access to do this",
    "co-owner": "Only the trip owner or a co-owner can do this",
    "owner": "Only the trip owner can do this",
}


def _caller_role(sess, project_id: int, user_info_id: int) -> Optional[str]:
    """The caller's ``projectmember.role`` on *project_id*, or None if they
    hold no membership row (not a member — the owner is checked separately)."""
    m = sess.exec(
        select(DBProjectMember).where(
            DBProjectMember.project_id == project_id,
            DBProjectMember.user_info_id == user_info_id,
        )
    ).first()
    return m.role if m else None


def _is_member(sess, project_id: int, user_info_id: int) -> bool:
    return _caller_role(sess, project_id, user_info_id) is not None


def _role_satisfies(role: Optional[str], min_role: str) -> bool:
    return _ROLE_RANK.get(role, -1) >= _ROLE_RANK[min_role]


def effective_role(sess, row: DBProject, caller_id: int) -> Optional[str]:
    """The caller's tier on *row*: "owner", a ``projectmember.role`` string,
    or None if they have no access at all."""
    if row.user_info_id == caller_id:
        return "owner"
    return _caller_role(sess, row.id, caller_id)


def require_role(sess, row: DBProject, caller_id: int, min_role: str) -> None:
    """Raise 403 unless the caller's tier on *row* is >= *min_role*.

    For in-route branching where a single endpoint mixes tiers (e.g.
    ``PUT /{name}`` allows editor+ for trip dates but co-owner+ for rename) —
    call after :func:`resolve_project` has already granted at least the
    endpoint's baseline tier.
    """
    role = effective_role(sess, row, caller_id)
    if not _role_satisfies(role, min_role):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_MIN_ROLE_DETAIL.get(min_role, "Forbidden"),
        )


def resolve_project(
    sess,
    caller_id: int,
    name: str,
    owner_id: Optional[int] = None,
    *,
    min_role: str = "viewer",
) -> DBProject:
    """Resolve a project by name for *caller_id*, honoring an optional *owner_id*.

    ``owner_id`` absent (``None``) or equal to ``caller_id`` resolves the
    caller's own project by ``(caller_id, name)``; 404s with "Project not
    found" if absent. The caller is the owner, which always satisfies any
    ``min_role``.

    ``owner_id`` set to someone other than the caller is the shared-access
    path: the project is looked up by ``(owner_id, name)`` and the caller must
    hold a ``projectmember`` row. A missing project or no membership at all
    404s ("Project not found") so a stranger can't probe whether a project
    exists; holding a membership whose role doesn't satisfy ``min_role``
    (default "viewer" — any member) 403s instead, since existence is already
    established at that point.
    """
    if owner_id is not None and owner_id != caller_id:
        row = sess.exec(
            select(DBProject).where(
                DBProject.user_info_id == owner_id,
                DBProject.name == name,
            )
        ).first()
        role = _caller_role(sess, row.id, caller_id) if row is not None else None
        if row is None or role is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
        if not _role_satisfies(role, min_role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=_MIN_ROLE_DETAIL.get(min_role, "Forbidden"),
            )
        return row

    row = sess.exec(
        select(DBProject).where(
            DBProject.user_info_id == caller_id,
            DBProject.name == name,
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return row


def resolve_trip(
    sess,
    caller_id: int,
    trip_id: str,
    *,
    min_role: str = "viewer",
) -> DBProject:
    """Resolve a trip by its ``trip_id`` (``DBProject.public_id``) for *caller_id* (#681).

    The id names one trip across all owners, so there is no owner to pass.
    The caller passes if they own the trip or hold a ``projectmember`` row.
    An unknown id, a malformed one and no access at all 404 ("Project not
    found") alike, so a stranger can't probe whether a trip exists; a member
    whose role doesn't satisfy ``min_role`` gets 403, as in
    :func:`resolve_project`.
    """
    row = sess.exec(select(DBProject).where(DBProject.public_id == trip_id)).first()
    role = effective_role(sess, row, caller_id) if row is not None else None
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    if not _role_satisfies(role, min_role):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_MIN_ROLE_DETAIL.get(min_role, "Forbidden"),
        )
    return row


def assert_project_access(
    sess,
    caller_id: int,
    project_id: int,
    *,
    min_role: str = "editor",
) -> DBProject:
    """Access check for routes keyed on a sub-resource's ``project_id``.

    Counterpart of :func:`resolve_project` for the ``_get_owned_*`` helpers
    (memories, journal, people, groups, encounters) that already know the
    project id from the row being edited. Preserves their historical contract:
    403 "Forbidden" when the project is missing or the caller's tier doesn't
    satisfy ``min_role`` — never 404, since the sub-resource id was already
    validated by the caller. Defaults to "editor" since most of these helpers
    back mutation routes; read routes (serving a photo, listing comments)
    pass ``min_role="viewer"`` explicitly.
    """
    row = sess.get(DBProject, project_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    role = effective_role(sess, row, caller_id)
    if not _role_satisfies(role, min_role):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    return row


# ── Per-user journal visibility (issue #106) ─────────────────────────────────
#
# Journal entries are private to their author, so the item list a client sees
# is a *projection* of the full timeline: everything except other users'
# journal items. Index-based operations (delete-at-index, reorder,
# insert_after_index) therefore arrive as indices into the caller's visible
# list and must be translated to positions in the full list before mutating —
# otherwise one user's edit lands on the wrong item whenever another user has
# journal entries in the project. When nobody else has journal entries the
# mapping is the identity, preserving historical behavior exactly.

def journal_visible_positions(items, caller_id: int, owner_id: int) -> List[int]:
    """Positions (into a domain ``project.items`` list) visible to *caller_id*.

    Keeps every non-journal item plus the caller's own journal entries; a
    journal entry with ``user_info_id`` None is a legacy row owned by the
    project owner.
    """
    positions: List[int] = []
    for pos, item in enumerate(items):
        if item.item_type == "journal" and item.journal is not None:
            author = item.journal.user_info_id
            if (author if author is not None else owner_id) != caller_id:
                continue
        positions.append(pos)
    return positions


def journal_visible_row_positions(
    sess, item_rows: Sequence[DBProjectItem], caller_id: int, owner_id: int
) -> List[int]:
    """Like :func:`journal_visible_positions` but for raw ``DBProjectItem`` rows
    (routes that insert into the item table without loading the domain Project).
    """
    journal_ids = [
        r.journal_id for r in item_rows
        if r.item_type == "journal" and r.journal_id is not None
    ]
    authors = {}
    if journal_ids:
        for jr in sess.exec(
            select(DBJournalEntry).where(DBJournalEntry.id.in_(journal_ids))
        ).all():
            authors[jr.id] = jr.user_info_id if jr.user_info_id is not None else owner_id
    positions: List[int] = []
    for pos, r in enumerate(item_rows):
        if r.item_type == "journal" and r.journal_id is not None:
            if authors.get(r.journal_id, owner_id) != caller_id:
                continue
        positions.append(pos)
    return positions


def translate_insert_after(
    visible_positions: List[int], insert_after_index: Optional[int], total: int
) -> int:
    """Turn a caller-visible ``insert_after_index`` into a full-list position.

    Mirrors the historical clamping (``max(0, min(total, idx + 1))``): None or
    past-the-end append at the very end; negative inserts at the front.
    """
    if insert_after_index is None or insert_after_index >= len(visible_positions):
        return total
    if insert_after_index < 0:
        return 0
    return visible_positions[insert_after_index] + 1


def row_position_for_index(item_rows: Sequence[DBProjectItem], index: int) -> int:
    """The ``position`` value a new row needs to land at list *index*.

    ``translate_insert_after`` returns an index into the position-ordered row
    list, which is only the same number as a ``position`` while positions are
    dense. They are not: ``ProjectRepo.delete_segment_row`` removes one row
    without renumbering, leaving a gap (0,1,3,4) until the next structural save
    renumbers. Reading the target row's own position instead keeps the two
    apart — appending past the end takes one above the last row's position.

    Callers shift every row at or after the returned value up by one to open
    the slot, exactly as before.
    """
    if index >= len(item_rows):
        return item_rows[-1].position + 1 if item_rows else 0
    return item_rows[index].position
