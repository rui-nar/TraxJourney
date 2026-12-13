"""Staged photos after an import's commit — #469, Decision 8 of its plan.

A ZIP import stages every photo before any row is written, and the ingest
(``src/project/repo_transfer.py``) touches no file: it returns a
:class:`~src.project.repo_transfer.Placement` for each staged photo the
committed rows name. :func:`place_photos` then moves them into place.

:func:`already_present` answers, before the ingest, which of the file's photos
a Replace would find already in place, so the storage quota does not count
them twice (Decision 3).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, List, Sequence, Set, Tuple, Union

from sqlmodel import Session, select

from api.photo_locks import photo_lock
from models.db import get_session
from models.project_db import DBJournalEntry, DBMemory, DBProject
from src.billing.usage import bytes_of, record_written
from src.models.project import Project
from src.project.repo_transfer import (
    Placement,
    _author,
    _on_disk,
    _wanted_journal_ids,
    _wanted_public_ids,
)
from src.utils.logging import get_logger
from src.utils.photo_paths import photo_file, photo_folder

_log = get_logger(__name__)


def place_photos(
    data_dir: Union[str, Path], importer: int, placements: Sequence[Placement],
) -> List[Tuple[str, int, str]]:
    """Move each staged photo into its row's folder; return those that failed.

    Each photo is two renames, the full file then its thumbnail, into
    ``photo_folder(data_dir, importer, kind, row id)``. The staging directory
    is on the same volume, so a rename is all a move costs.

    A row's photos are placed under its photo lock, and only while the row
    still lists them (#762). The rows are committed before this runs, so the
    trip can be deleted in between; its deletion removes each row's folder
    under the same lock after its commit. A photo whose row is gone, or no
    longer names it (SQLite can give a new row a deleted row's id), is left
    in staging, which the caller removes. The files a row gets are counted
    before its lock is released, so a deletion that follows gives them back.

    A rename that fails is logged at ERROR and its ``(kind, row id, uuid)``
    returned rather than raised: the rows are committed, and the caller
    removes those names from them.
    """
    by_row: Dict[Tuple[str, int], List[Placement]] = {}
    for p in placements:
        by_row.setdefault((p.kind, p.row_id), []).append(p)

    failed: List[Tuple[str, int, str]] = []
    for (kind, row_id), row_placements in by_row.items():
        with photo_lock(_LOCK_KEYS[kind], row_id):
            listed = _listed_photos(kind, row_id)
            placed: Dict[str, List[Path]] = {}
            for p in row_placements:
                if p.uuid not in listed:
                    _log.info(
                        "import: %s %s no longer lists photo %s; not placed",
                        kind, row_id, p.uuid)
                    continue
                files: List[Path] = []
                if not _place_one(data_dir, importer, p, files):
                    failed.append((p.kind, p.row_id, p.uuid))
                if files:
                    placed[p.uuid] = files
            # Again after the renames (review R1-1): an account deletion
            # removes the user's folder after its commit without this lock,
            # so it can land between the check above and the renames, which
            # then recreate the folder. As every upload does, take back the
            # files of a photo the row no longer lists, uncounted.
            if placed:
                still = _listed_photos(kind, row_id)
                for uuid in [u for u in placed if u not in still]:
                    _take_back(placed.pop(uuid))
            record_written(importer, *(f for files in placed.values() for f in files))
    return failed


#: photo_lock's key for each placement kind: the one that kind's writers take.
_LOCK_KEYS = {"memories": "memory", "journal": "journal"}
_MODELS = {"memories": DBMemory, "journal": DBJournalEntry}


def _listed_photos(kind: str, row_id: int) -> Set[str]:
    """The photo names row *row_id* lists now; empty when it is gone."""
    with get_session() as sess:
        row = sess.get(_MODELS[kind], row_id)
        return set(json.loads(row.photos_json or "[]")) if row is not None else set()


def _take_back(files: List[Path]) -> None:
    """Remove files just placed for a row that is gone, and the empty folders
    their placement created, up to the user's own folder."""
    for f in files:
        try:
            f.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            _log.error("import: could not remove %s after its row went", f, exc_info=True)
    folder = files[0].parent
    # <row id>, then <kind>, then the user's folder: whichever are left empty.
    for d in (folder, folder.parent, folder.parent.parent):
        try:
            d.rmdir()
        except OSError:
            break


def _place_one(data_dir: Union[str, Path], importer: int, p: Placement,
               placed: List[Path]) -> bool:
    """Rename *p*'s two files into place, appending each to *placed*."""
    folder = photo_folder(data_dir, importer, p.kind, p.row_id)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        full = photo_file(folder, p.uuid)
        thumb = photo_file(folder, p.uuid, "_thumb")
        if full is None or thumb is None:
            raise OSError(f"{p.uuid!r} names no photo file of {folder}")
        os.replace(p.staged.full, full)
    except OSError:
        _log.error(
            "import: placing %s %s photo %s failed; nothing of it was placed",
            p.kind, p.row_id, p.uuid, exc_info=True)
        return False
    placed.append(full)
    try:
        os.replace(p.staged.thumb, thumb)
    except OSError:
        # The full file stays, counted and unnamed once the caller drops
        # the name: left to storage reconciliation (review R3-4).
        _log.error(
            "import: placing %s %s photo %s failed at its thumbnail; its full "
            "file was already placed at %s (%d bytes)",
            p.kind, p.row_id, p.uuid, full, bytes_of(full), exc_info=True)
        return False
    placed.append(thumb)
    return True


def already_present(
    sess: Session, owner: int, name: str, project: Project,
    *, data_dir: Union[str, Path],
) -> Set[Tuple[str, int, str]]:
    """The file's photos a Replace of the owner's trip *name* finds in place.

    ``(kind, file item id, uuid)`` for each photo the file lists whose full
    file is already in the folder of the row Replace keeps for that item:
    matched as :meth:`replace_project` matches, memories by ``public_id`` and
    the owner's own journal entries by id, each row kept for the first item
    naming it. Empty when the trip does not exist.
    """
    trip = sess.exec(select(DBProject).where(
        DBProject.user_info_id == owner, DBProject.name == name)).first()
    if trip is None:
        return set()

    public_ids = _wanted_public_ids(project)
    memories = {
        m.public_id: m for m in sess.exec(
            select(DBMemory).where(DBMemory.project_id == trip.id)).all()
        if m.public_id in public_ids
    }
    journal_ids = _wanted_journal_ids(project)
    journals = {
        e.id: e for e in sess.exec(
            select(DBJournalEntry).where(DBJournalEntry.project_id == trip.id)).all()
        if _author(e, owner) == owner and e.id in journal_ids
    }

    present: Set[Tuple[str, int, str]] = set()
    for item in project.items:
        if item.item_type == "memory" and item.memory is not None:
            kind, content = "memories", item.memory
            row = (memories.pop(content.public_id, None)
                   if isinstance(content.public_id, str) else None)
        elif item.item_type == "journal" and item.journal is not None:
            kind, content = "journal", item.journal
            row = journals.pop(content.id, None) if type(content.id) is int else None
        else:
            continue
        if row is None or type(content.id) is not int:
            continue
        folder = photo_folder(data_dir, owner, kind, row.id)
        present.update((kind, content.id, u) for u in content.photos or []
                       if _on_disk(folder, u))
    return present
