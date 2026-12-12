"""Delete one user's journal in a trip, rows and photo files (#726, plan
docs/plans/JOURNAL_OWNER_STORAGE_PLAN.md, Decisions 2, 3 and 5).

A companion's journal goes when they leave the trip, are removed from it, or
delete their account, and the owner may delete it without reading it. Its
photos are in the trip owner's folder, counted against the owner (#726), so
the bytes go back to the owner.

Two steps, because rows and files have different rules:

* :func:`delete_member_journal` runs inside the caller's transaction. It
  advances the trip's ``lock_version`` first, which takes the database's
  write lock, and only then reads the entries: a photo writer that committed
  a new name before that is seen, and one that commits after it finds the
  row gone and removes its own file (``api/journal._write_journal_photo``,
  ``api/photo_replace.replace_photo_bytes``).
* :func:`remove_journal_folders` runs after the commit. It removes each
  entry's folder as found on disk, not a photo list read earlier, under the
  entry's ``photo_lock``. That lock is never taken while the transaction is
  open: every photo writer takes ``photo_lock`` first and the write lock
  second, and the reverse order here would stall both until the busy timeout.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Tuple

from sqlalchemy import delete
from sqlmodel import select

from api.photo_locks import photo_lock
from models.project_db import DBJournalEntry, DBProject, DBProjectItem
from src.billing.usage import unlink_and_record
from src.project.repo_core import bump_lock_version
from src.utils.logging import get_logger
from src.utils.photo_paths import photo_folder

_log = get_logger(__name__)


@dataclass(frozen=True)
class DeletedJournal:
    """What :func:`delete_member_journal` deleted, for the step after commit."""

    #: The trip owner, whose folder holds the photos and whose count they are.
    owner_id: int
    journal_ids: Tuple[int, ...]


def delete_member_journal(sess, project_id: int, author_id: int) -> DeletedJournal:
    """Delete *author_id*'s journal entries in trip *project_id* and their
    item rows, in *sess*'s transaction. Does not commit.

    Raises ``ValueError`` when *author_id* is the trip's owner: the owner's
    journal, legacy NULL-author rows included, is never deleted here.
    """
    owner_id = sess.execute(
        select(DBProject.user_info_id).where(DBProject.id == project_id)
    ).scalar_one()
    if owner_id == author_id:
        raise ValueError("the trip owner's journal is not deleted this way")
    # First write of the transaction: takes the write lock before the read.
    bump_lock_version(sess, project_id)
    journal_ids = tuple(sess.execute(
        select(DBJournalEntry.id).where(
            DBJournalEntry.project_id == project_id,
            DBJournalEntry.user_info_id == author_id,
        ).order_by(DBJournalEntry.id)
    ).scalars().all())
    if journal_ids:
        sess.execute(delete(DBProjectItem).where(DBProjectItem.journal_id.in_(journal_ids)))
        sess.execute(delete(DBJournalEntry).where(DBJournalEntry.id.in_(journal_ids)))
    return DeletedJournal(owner_id=owner_id, journal_ids=journal_ids)


def _data_dir() -> str:
    # api/journal.py owns the journal data directory (tests point it at a
    # temporary one there); read lazily, as api/photo_replace.py does.
    import api.journal as journal_mod
    return journal_mod._DATA_DIR


def remove_journal_folders(deleted: DeletedJournal) -> None:
    """Remove every file in each deleted entry's folder under the owner and
    give the bytes back to the owner. Call after the commit, holding no
    transaction.

    A failure is logged by its type and does not stop the other folders: the
    rows are already gone, and the nightly reconcile settles the counter.
    """
    data_dir = _data_dir()
    for journal_id in deleted.journal_ids:
        folder = photo_folder(data_dir, deleted.owner_id, "journal", journal_id)
        try:
            with photo_lock("journal", journal_id):
                if not folder.is_dir():
                    continue
                files = [p for p in folder.iterdir() if p.is_file() and not p.is_symlink()]
                unlink_and_record(deleted.owner_id, files)
                _remove_empty(folder)
        except Exception as exc:
            _log.warning("Journal entry %s: photo folder not removed (%s)",
                         journal_id, type(exc).__name__)


def _remove_empty(folder: Path) -> None:
    try:
        folder.rmdir()
    except OSError:
        pass
