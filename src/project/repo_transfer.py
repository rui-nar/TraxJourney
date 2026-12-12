"""Project file (``.traxj``) ingestion into the DB — the import endpoint's back end.

Part of the ``ProjectRepo`` mixin split — see ``src/project/project_repo.py``
for the composed class and module docstring.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from models.project_db import (
    DBActivity,
    DBEncounter,
    DBJournalEntry,
    DBMemory,
    DBMemoryComment,
    DBMemoryLike,
    DBMemoryTranslation,
    DBPerson,
    DBPersonGroup,
    DBPhotoFetch,
    DBPhotoUpgradeScan,
    DBProject,
    DBProjectItem,
    DBShareMemoryContent,
)
from src.billing.entitlements import trip_days_used
from src.models.activity import Activity, is_activity_id
from src.models.person import polarsteps_from_socials
from src.models.project import DEFAULT_SLEEPING_GROUPS, Project, day_counters_to_json
from src.project.local_ids import allocate_activity_id
from src.project.project_io import ProjectIO
from src.project.repo_activities import (
    _carries_envelope,
    store_prepared_geometry,
    strava_identity,
    trip_rows,
)
from src.project.repo_core import bump_lock_version
from src.project.staged_photos import StagedPhoto, StagedPhotos
from src.utils.photo_paths import is_photo_name, photo_file, photo_folder


class ProjectNameTaken(Exception):
    """The owner already has a trip called ``name`` (issue #452)."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class WrittenTrip(NamedTuple):
    """The trip an import wrote, as of its commit.

    Taken from the row the import wrote, so the response names that trip
    even when a rename or delete commits right after (#681, U1R1-1).
    """

    project_id: int
    #: ``public_id``, called ``trip_id`` on the wire.
    trip_id: str
    name: str


class ReplacedTrip(NamedTuple):
    """What :meth:`ImportExportMixin.replace_project` wrote and dropped."""

    trip: WrittenTrip
    #: The photo files to delete once the replace has committed.
    removals: List["PhotoRemoval"]


class PhotoUpgradeRunning(Exception):
    """A Replace import met an "Upgrade photos from Immich" apply on the trip
    that is ``pending`` or ``running`` (issue #33, D13)."""


def photo_upgrade_running(sess: Session, project_id: int) -> bool:
    """Whether anyone's apply on the trip *project_id* is pending or running.

    Every person's scans count: a companion's apply on their own journal
    entries blocks the owner's Replace too. Selects a column, not rows, so
    a scan the session loaded earlier cannot hide a newer status.
    """
    return sess.exec(
        select(DBPhotoUpgradeScan.id).where(
            DBPhotoUpgradeScan.project_id == project_id,
            DBPhotoUpgradeScan.apply_status.in_(("pending", "running")),
        ).limit(1)
    ).first() is not None


#: A trailing " (n)" counter, as "Keep both" appends it. Only a positive
#: integer after a space counts, so "X(2)" or "Day (one)" are plain names.
_COUNTER = re.compile(r"^(?P<base>.+) \((?P<n>[1-9][0-9]*)\)$")

#: How many times an import picks again after losing a race for a name or a
#: memory public_id to a concurrent request. Each loss means another request
#: committed in between; five in a row is not a race, it is a bug.
_ATTEMPTS = 5

#: Checks a trip's length just before an import commits (#492): called with
#: the session, the trip's span in days before the import (0 for a new trip)
#: and its span on the written rows. Raises to refuse.
SpanCheck = Callable[[Session, int, int], None]


def copy_name(name: str, taken: Set[str]) -> str:
    """*name* if it is free, else the first free "<base> (n)", n >= 2.

    A name that already ends in a counter counts on from its base, so a copy
    of "Alps (2)" is "Alps (3)", not "Alps (2) (2)".
    """
    if name not in taken:
        return name
    match = _COUNTER.match(name)
    base = match.group("base") if match else name
    n = 2
    while f"{base} ({n})" in taken:
        n += 1
    return f"{base} ({n})"


def _violates(exc: IntegrityError, *markers: str) -> bool:
    # SQLite names the columns ("project.user_info_id, project.name"),
    # PostgreSQL the index; accept either.
    message = str(exc.orig)
    return any(marker in message for marker in markers)


def _is_name_clash(exc: IntegrityError) -> bool:
    return _violates(exc, "project.user_info_id, project.name", "uq_project_user_name")


def _is_public_id_clash(exc: IntegrityError) -> bool:
    return _violates(exc, "memory.public_id", "ix_memory_public_id")


class ImportExportMixin:
    """Project file ingestion into the DB."""

    def _import_activities(
        self, sess: Session, user_info_id: int, project: Project,
        previous: Optional[Dict[int, Any]] = None,
    ) -> Project:
        """Give every activity the file carries a new row of the trip being
        written, and return *project* with its items naming those rows (#592,
        plan Decision 8). No commit; the project given is not changed.

        A row belongs to one trip, so an import never reuses one, whatever id
        the file names: the trip's own, another trip's or another account's.
        Each row takes a fresh id under the sign convention (plan Decision 3)
        and the file's content, its Strava id included (``strava_identity``
        reads an old file's positive id as one). The file's split families and
        edit snapshots come back with it, their links remapped to the new
        rows (see :func:`_restore_split`).

        A row is the importer's, who owns the trip, and its Strava data comes
        through the importer's connection. *previous* are the rows the trip
        held before a Replace, by id: a file activity naming one of them is
        that same activity, so its new row keeps the account whose Strava
        connection it came from, and its owner while it carries an envelope
        only that owner's key opens (plan Decisions 4 and 5).

        An item naming an activity the file does not carry is left out: it
        names no row of this trip.
        """
        previous = previous or {}
        new_ids: Dict[int, int] = {}
        carried: Dict[int, Activity] = {}
        for act in project.activities:
            if is_activity_id(act.id) and act.id not in new_ids:
                new_ids[act.id] = allocate_activity_id(
                    sess, strava=strava_identity(act) is not None)
                carried[act.id] = act

        activities: List[Activity] = []
        settled: Set[int] = set()
        for act in carried.values():
            sid = strava_identity(act)
            before = previous.get(act.id)
            owner = (before.user_info_id
                     if before is not None and _carries_envelope(act) else user_info_id)
            row = self._new_activity_row(act, new_ids[act.id], owner)
            row.strava_id = sid
            if sid is not None:
                row.strava_user_id = (
                    before.strava_user_id if before is not None and before.strava_id == sid
                    else user_info_id)
            _restore_split(row, act, new_ids, carried, settled)
            _restore_snapshot(row, act)
            sess.add(row)
            store_prepared_geometry(sess, row)
            activities.append(dataclasses.replace(
                act, id=row.id, strava_id=sid, split_root_id=row.split_root_id,
                split_parent_id=row.split_parent_id))

        items = []
        for item in project.items:
            if item.item_type == "activity":
                if not is_activity_id(item.activity_id) or item.activity_id not in new_ids:
                    continue
                item = dataclasses.replace(item, activity_id=new_ids[item.activity_id])
            items.append(item)

        mine = copy.copy(project)
        mine.activities = activities
        mine.items = items
        mine.rebuild_map()
        return mine

    def _taken_names(self, sess: Session, user_info_id: int) -> Set[str]:
        """Every trip name the owner has."""
        return set(sess.exec(
            select(DBProject.name).where(DBProject.user_info_id == user_info_id)
        ).all())

    def import_project(
        self, sess: Session, user_info_id: int, name: str, project: Project,
        *, copy: bool = False, staged: Optional[StagedPhotos] = None,
        placements: Optional[List["Placement"]] = None,
        span_check: Optional[SpanCheck] = None,
    ) -> WrittenTrip:
        """Write a parsed ``.traxj`` project as a new trip; return it.

        ``copy=False``: under *name* or not at all. ``copy=True`` ("Keep
        both", issue #452): under *name* if free, else under
        :func:`copy_name`. Raises :class:`ProjectNameTaken` when *name* is
        taken and no copy was asked for, including when a concurrent request
        took it first.

        The unique index on (owner, name) and the unique memory public_id are
        what settle a race: the loser's insert fails, everything it wrote is
        rolled back, and it picks again from what is committed now.

        *staged* are the photos a ZIP import staged (#469): a row stores only
        the photo names staged for it. *placements*, when given, receives the
        staged files to move into place once this has returned, from the
        attempt that committed only, since each attempt names its own rows.
        No file is moved here, so a retry finds every staged file where it was.

        *span_check*, when given, is passed to :meth:`ingest_project`. Every
        attempt writes the same content to a new trip, so it gets the same
        answer; a refusal is not retried.
        """
        for attempt in range(_ATTEMPTS):
            taken = self._taken_names(sess, user_info_id)
            target = copy_name(name, taken) if copy else name
            if target in taken:
                raise ProjectNameTaken(name)
            try:
                written, found = self.ingest_project(
                    sess, user_info_id, target, project, staged=staged,
                    span_check=span_check)
                if placements is not None:
                    placements.extend(found)
                return written
            except IntegrityError as exc:
                sess.rollback()
                retry = _is_name_clash(exc) or _is_public_id_clash(exc)
                if not retry or attempt == _ATTEMPTS - 1:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    def ingest_project(
        self, sess: Session, user_info_id: int, db_name: str, project: Project,
        *, staged: Optional[StagedPhotos] = None,
        span_check: Optional[SpanCheck] = None,
    ) -> Tuple[WrittenTrip, List["Placement"]]:
        """Write a parsed ``.traxj`` project into the DB under ``db_name``.

        The caller derives ``db_name`` from the uploaded **filename** (minus
        extension), not from the name inside the file, so it stays consistent
        with the URL slug the API has always used.

        Takes the parsed project rather than a path so an import never has to
        land the upload on disk (issue #434).

        Always creates a trip: if ``db_name`` is taken, the insert fails with
        an ``IntegrityError`` and the session must be rolled back. Callers go
        through :meth:`import_project`, which decides the name. Every activity
        the file carries gets a new row of the trip (#592, plan Decision 8).

        Every row is new, so its folder holds nothing yet: a memory or journal
        entry stores only the photo names *staged* for it. Returns the trip
        written and the staged files to move into place after the commit.

        *span_check*, when given, runs just before the commit, with a span
        before of 0: the trip is new. If it raises, nothing is committed.
        """
        # 1. Create the project row first (name = filename slug, version from
        # JSON), so a taken name fails before anything else is written.
        row = DBProject(user_info_id=user_info_id, name=db_name)
        _set_content_columns(row, project)
        sess.add(row)
        sess.flush()  # populate row.id

        _removals, placements = self._write_content(
            sess, user_info_id, row.id, project, staged=staged)
        if span_check is not None:
            _check_span(sess, row.id, 0, span_check)
        # Read before the commit, which expires the row.
        written = WrittenTrip(row.id, row.public_id, db_name)
        sess.commit()
        return written, placements

    def replace_project(
        self, sess: Session, user_info_id: int, name: str, project: Project,
        *, data_dir: Optional[str] = None, staged: Optional[StagedPhotos] = None,
        placements: Optional[List["Placement"]] = None,
        span_check: Optional[SpanCheck] = None,
    ) -> Optional[ReplacedTrip]:
        """Overwrite the content of the owner's trip *name* with *project*.

        "Replace" on import (issue #452). The trip itself is kept: its row
        (id, name, creation time, share links), companions, invites, sync
        settings, and the settings a .traxj import does not read. What the
        file carries is rewritten from it:

        * the timeline, people, groups and encounters;
        * the activities: the trip's rows are deleted, and every activity the
          file carries gets a new one (#592, plan Decisions 8 and 9);
        * memories, matched to the trip's own by ``public_id`` and updated in
          place, so their photos on disk, comments, likes and deep links
          survive (translations and shared content go if the text changed);
          the others are deleted with everything hanging off them;
        * the owner's journal entries, matched by the exported id in the same
          way. Companions' private entries are not in the owner's export and
          are kept, placed back by date.

        ``lock_version`` is advanced in SQL before any item row is touched, so
        an editor still open on the old content gets a conflict (issue #397).

        A kept person takes the file's avatar only if that file is already in
        their folder (*data_dir* is the data root): a .traxj carries no image
        files, so an export usually names an avatar long replaced.

        A memory or journal entry stores the file's photo names that have a
        file (#469): those already in a kept row's folder under *data_dir*,
        and those *staged* for it. *placements*, when given, receives the
        staged files to move into place once this has committed, less those
        already in place.

        The trip is looked up by name: Replace is import's answer to a name
        that is taken (#681, D8).

        Returns the trip replaced, with the photo files the caller must
        delete once this has committed, or None if the trip does not exist
        (any more). The caller
        deletes them *before* it moves *placements* into place: SQLite can
        give a new row the id of a row this deleted, so a removal and a
        placement can name the same folder and photo, and the other order
        would delete the photo just placed.

        Raises ValueError when *data_dir* is None: without it no kept row's
        photo is found on disk, and every kept row would lose its names
        while their files stay, counted.

        *span_check*, when given, runs just before the commit, with the
        trip's span as it was before this wrote anything. If it raises,
        nothing is committed.

        Raises :class:`PhotoUpgradeRunning`, having written nothing, while an
        apply of "Upgrade photos from Immich" on the trip is pending or
        running (issue #33).
        """
        if data_dir is None:
            raise ValueError("replace_project needs data_dir to keep the photos already on disk")
        row = self.trip_to_replace(sess, user_info_id, name)
        if row is None:
            return None
        project_id = row.id
        # The trip as it is replaced: its id never changes, and the name is
        # the one it was found by, held under the write lock taken below.
        replaced = WrittenTrip(project_id, row.public_id, name)
        used = trip_days_used(sess, project_id) if span_check is not None else 0
        bump_lock_version(sess, project_id)
        # Rows the session read before the write lock may be stale, and nothing
        # guarantees they are freed: read every row afresh from here.
        sess.expire_all()
        # After the bump, which holds SQLite's write lock until this commits:
        # no apply can become pending, and no apply batch commit, meanwhile.
        # An apply that has swapped a photo deletes the old one's files only
        # afterwards, so a Replace in that window would list the old photo
        # again and delete the new one (D13). The caller's session closes
        # without a commit, so the bump goes too.
        if photo_upgrade_running(sess, project_id):
            raise PhotoUpgradeRunning()
        removals: List[PhotoRemoval] = []

        # The trip's activity rows, read under its lock: deleted below with
        # their items, and what the file's activities naming them carry over.
        previous = {r.id: r for r in sess.exec(select(
            DBActivity.id, DBActivity.user_info_id, DBActivity.strava_id,
            DBActivity.strava_user_id,
        ).where(DBActivity.id.in_(trip_rows(project_id)))).all()}

        # Memories: the trip's own, by public_id. Those the file still has are
        # kept for _write_content to update; the rest go.
        wanted = _wanted_public_ids(project)
        kept_memories: Dict[str, DBMemory] = {}
        for mem in sess.exec(select(DBMemory).where(DBMemory.project_id == project_id)).all():
            if mem.public_id in wanted:
                kept_memories[mem.public_id] = mem
                continue
            removals.append(PhotoRemoval(
                user_info_id, "memories", mem.id, _photos(mem.photos_json), True))
            # DBPhotoFetch: the memory's left-out and queued photo records
            # (#716) mean nothing once it is gone (#733).
            for model in (DBMemoryComment, DBMemoryLike, DBMemoryTranslation,
                          DBShareMemoryContent, DBPhotoFetch):
                sess.execute(delete(model).where(model.memory_id == mem.id))
            sess.delete(mem)

        # Journal: the owner's own entries (NULL author = the owner, #106), by
        # the id the export carries. Companions' entries stay as they are.
        wanted_journal_ids = _wanted_journal_ids(project)
        kept_journals: Dict[int, DBJournalEntry] = {}
        companion_journals: List[DBJournalEntry] = []
        for entry in sess.exec(
            select(DBJournalEntry).where(DBJournalEntry.project_id == project_id)
        ).all():
            if _author(entry, user_info_id) != user_info_id:
                companion_journals.append(entry)
            elif entry.id in wanted_journal_ids:
                kept_journals[entry.id] = entry
            else:
                removals.append(PhotoRemoval(
                    user_info_id, "journal", entry.id, _photos(entry.photos_json), True))
                sess.delete(entry)

        for model in (DBProjectItem, DBEncounter):
            sess.execute(delete(model).where(model.project_id == project_id))
        # A row belongs to the one trip holding it (#592), so with its items
        # gone nothing references it: the file's activities get new rows.
        self.delete_unreferenced_activities(sess, list(previous))

        # People and groups: by the id the export carries, like journal
        # entries. A person's avatar lives in a folder named by their id, so a
        # person kept is a person updated in place, not recreated.
        wanted_people = {p.id for p in project.people if type(p.id) is int}
        kept_people: Dict[int, DBPerson] = {}
        for person in sess.exec(select(DBPerson).where(DBPerson.project_id == project_id)).all():
            if person.id in wanted_people:
                kept_people[person.id] = person
                continue
            if person.avatar_photo:
                removals.append(PhotoRemoval(
                    user_info_id, "people", person.id, [person.avatar_photo], True))
            sess.delete(person)
        wanted_groups = {g.id for g in project.groups if type(g.id) is int}
        kept_groups: Dict[int, DBPersonGroup] = {}
        for group in sess.exec(
            select(DBPersonGroup).where(DBPersonGroup.project_id == project_id)
        ).all():
            if group.id in wanted_groups:
                kept_groups[group.id] = group
            else:
                sess.delete(group)

        _set_content_columns(row, project, replacing=True)
        row.stats_json = None  # recomputed on the next read
        row.updated_at = time.time()
        sess.add(row)
        sess.flush()

        written, found = self._write_content(
            sess, user_info_id, project_id, project,
            kept_memories=kept_memories, kept_journals=kept_journals,
            kept_people=kept_people, kept_groups=kept_groups,
            companion_journals=companion_journals, data_dir=data_dir, staged=staged,
            previous=previous,
        )
        removals += written
        if span_check is not None:
            _check_span(sess, project_id, used, span_check)
        sess.commit()
        if placements is not None:
            placements.extend(found)
        return ReplacedTrip(replaced, removals)

    def _write_content(
        self, sess: Session, user_info_id: int, project_id: int, project: Project,
        *,
        kept_memories: Optional[Dict[str, DBMemory]] = None,
        kept_journals: Optional[Dict[int, DBJournalEntry]] = None,
        kept_people: Optional[Dict[int, DBPerson]] = None,
        kept_groups: Optional[Dict[int, DBPersonGroup]] = None,
        companion_journals: Sequence[DBJournalEntry] = (),
        data_dir: Optional[str] = None,
        staged: Optional[StagedPhotos] = None,
        previous: Optional[Dict[int, Any]] = None,
    ) -> Tuple[List["PhotoRemoval"], List["Placement"]]:
        """Write *project*'s activities, people, groups and timeline into the
        trip *project_id*, whose item rows are empty.

        *kept_memories* (by public_id), *kept_journals*, *kept_people* and
        *kept_groups* (by id) are existing rows the file's entries update in
        place instead of creating new ones;
        *companion_journals* are other users' journal entries whose timeline
        items are placed back among the file's by date. *previous* are the
        trip's activity rows before a Replace (see :meth:`_import_activities`).

        A memory's or journal entry's photos are the file's list, keeping only
        the names that have a file (#469): already in a kept row's folder
        under *data_dir*, or *staged* for the file's item. No file is moved.

        Returns the photos the in-place updates dropped, and the staged files
        the rows now name that are not in place yet.
        """
        kept_memories = dict(kept_memories or {})
        kept_journals = dict(kept_journals or {})
        kept_people = dict(kept_people or {})
        kept_groups = dict(kept_groups or {})
        staged = staged or {}
        removals: List[PhotoRemoval] = []
        placements: List[Placement] = []

        def kept_folder(kind: str, row_id: int) -> Optional[Path]:
            # Where a kept row's photos already are, if the data root is known.
            return photo_folder(data_dir, user_info_id, kind, row_id) if data_dir else None

        # 1a. Every activity the file carries gets a new row, and the items
        # name those rows (#592, plan Decision 8).
        project = self._import_activities(sess, user_info_id, project, previous)

        # A memory keeps its exported public_id, which share deep links address
        # it by (#15), only while no other memory holds it: a copy of a trip
        # that still exists must not take its memories' ids (issue #463).
        wanted = {
            it.memory.public_id for it in project.items
            if it.item_type == "memory" and it.memory is not None
            and isinstance(it.memory.public_id, str) and it.memory.public_id
        }
        used_public_ids: Set[str] = set(sess.exec(
            select(DBMemory.public_id).where(DBMemory.public_id.in_(wanted))
        ).all()) if wanted else set()

        # 2a. Create groups first, mapping each file group id → new DB id so people
        # can be re-linked to their group below (issue #50).
        group_id_map: Dict[int, int] = {}
        for group in project.groups:
            g_row = kept_groups.pop(group.id, None) if type(group.id) is int else None
            if g_row is None:
                g_row = DBPersonGroup(project_id=project_id)
            g_row.name = group.name
            g_row.nationalities_json = json.dumps(group.nationalities) if group.nationalities else None
            g_row.socials_json = json.dumps(group.socials) if group.socials else None
            sess.add(g_row)
            sess.flush()
            if group.id is not None:
                group_id_map[group.id] = g_row.id

        # 2b. Create people rows, mapping each file person id → new DB id so
        # encounter items can be re-linked below (issue #40).
        person_id_map: Dict[int, int] = {}
        for person in project.people:
            p_row = kept_people.pop(person.id, None) if type(person.id) is int else None
            avatar = person.avatar_photo
            if p_row is None:
                # A new person has a new id, so an empty avatar folder: a
                # .traxj carries no image files, and the file's avatar name
                # would name nothing there (at best a deleted person's
                # leftover under a reused id). Create, copy and replace alike.
                p_row = DBPerson(project_id=project_id)
                avatar = None
            elif p_row.avatar_photo != avatar:
                # A .traxj carries no image files: switch only to an avatar
                # already in this person's folder, and only then let the
                # current one's files go. Otherwise keep the current avatar.
                found = photo_file(
                    photo_folder(data_dir, user_info_id, "people", p_row.id), avatar
                ) if data_dir is not None else None
                if found is not None and found.exists():
                    if p_row.avatar_photo:
                        removals.append(PhotoRemoval(
                            user_info_id, "people", p_row.id, [p_row.avatar_photo]))
                else:
                    avatar = p_row.avatar_photo
            p_row.name = person.name
            p_row.email = person.email
            p_row.phone = person.phone
            # Mirror the polarsteps handle out of socials so the shared-trip
            # view keeps working; fall back to any legacy standalone value.
            p_row.polarsteps = polarsteps_from_socials(person.socials) or person.polarsteps
            p_row.notes = person.notes
            p_row.avatar_photo = avatar
            p_row.socials_json = json.dumps(person.socials) if person.socials else None
            p_row.nationalities_json = (
                json.dumps(person.nationalities) if person.nationalities else None)
            p_row.residence = person.residence
            p_row.group_id = (
                group_id_map.get(person.group_id) if person.group_id is not None else None)
            sess.add(p_row)
            sess.flush()
            if person.id is not None:
                person_id_map[person.id] = p_row.id

        # 3. Create project_item rows
        db_items: List[Tuple[Optional[str], DBProjectItem]] = []
        for item in project.items:
            memory_id: Optional[int] = None
            journal_id: Optional[int] = None
            encounter_id: Optional[int] = None
            if item.item_type == "encounter" and item.encounter is not None:
                enc = item.encounter
                mapped_person = person_id_map.get(enc.person_id) if enc.person_id is not None else None
                mapped_group = group_id_map.get(enc.group_id) if enc.group_id is not None else None
                if mapped_person is None and mapped_group is None:
                    continue  # orphan encounter (person/group missing) — skip
                enc_row = DBEncounter(
                    project_id=project_id,
                    person_id=mapped_person,
                    group_id=mapped_group,
                    date=enc.date,
                    time=enc.time,
                    description=enc.description,
                    geo_mode=enc.geo_mode,
                    lat=enc.lat,
                    lon=enc.lon,
                )
                sess.add(enc_row)
                sess.flush()
                encounter_id = enc_row.id
            elif item.item_type == "memory" and item.memory is not None:
                mem = item.memory
                mem_row = kept_memories.pop(mem.public_id, None) if isinstance(
                    mem.public_id, str) else None
                mine = _staged_for(staged, "memories", mem.id)
                if mem_row is not None:
                    # Same memory: update in place, keeping its id — and with
                    # it its photos on disk, comments, likes and deep links.
                    photos, to_place = _stored_photos(
                        mem.photos, mine, kept_folder("memories", mem_row.id))
                    removals += _update_memory(sess, user_info_id, mem_row, mem, photos)
                    used_public_ids.add(mem_row.public_id)
                else:
                    photos, to_place = _stored_photos(mem.photos, mine, None)
                    public_id = mem.public_id
                    if (not isinstance(public_id, str) or not public_id
                            or public_id in used_public_ids):
                        public_id = uuid.uuid4().hex
                    used_public_ids.add(public_id)
                    mem_row = DBMemory(
                        project_id=project_id,
                        public_id=public_id,
                        name=mem.name,
                        date=mem.date,
                        time=mem.time,
                        description=mem.description,
                        photos_json=json.dumps(photos),
                        geo_mode=mem.geo_mode,
                        lat=mem.lat,
                        lon=mem.lon,
                    )
                    sess.add(mem_row)
                    sess.flush()
                memory_id = mem_row.id
                placements += [Placement("memories", mem_row.id, u, mine[u]) for u in to_place]
            elif item.item_type == "journal" and item.journal is not None:
                # An imported journal entry is the importer's, like one they
                # wrote. It used to get no row at all, and its item then read
                # back as a segment at (0, 0).
                entry = item.journal
                j_row = kept_journals.pop(entry.id, None) if type(entry.id) is int else None
                mine = _staged_for(staged, "journal", entry.id)
                if j_row is not None:
                    photos, to_place = _stored_photos(
                        entry.photos, mine, kept_folder("journal", j_row.id))
                    removals += _update_journal(sess, user_info_id, j_row, entry, photos)
                else:
                    photos, to_place = _stored_photos(entry.photos, mine, None)
                    j_row = DBJournalEntry(
                        project_id=project_id,
                        user_info_id=user_info_id,
                        date=entry.date,
                        time=entry.time,
                        description=entry.description,
                        photos_json=json.dumps(photos),
                        geo_mode=entry.geo_mode,
                        lat=entry.lat,
                        lon=entry.lon,
                    )
                    sess.add(j_row)
                    sess.flush()
                journal_id = j_row.id
                placements += [Placement("journal", j_row.id, u, mine[u]) for u in to_place]

            db_items.append((_item_day(item, project), DBProjectItem(
                project_id=project_id,
                uid=uuid.uuid4().hex,
                item_type=item.item_type,
                activity_id=item.activity_id if item.item_type == "activity" else None,
                segment_json=(
                    json.dumps(ProjectIO._serialise_item(item)["segment"])
                    if item.item_type == "segment" else None
                ),
                segment_id=(
                    item.segment.id or None
                    if item.item_type == "segment" and item.segment is not None else None
                ),
                memory_id=memory_id,
                journal_id=journal_id,
                encounter_id=encounter_id,
            )))

        # Other users' journal entries go back after the last item of their day
        # or earlier; before everything if the file has nothing that early.
        for entry in sorted(companion_journals, key=lambda e: (e.date or "", e.time or "")):
            at = 0
            for n, (day, _row) in enumerate(db_items):
                if day is not None and day <= (entry.date or ""):
                    at = n + 1
            db_items.insert(at, (entry.date, DBProjectItem(
                project_id=project_id, uid=uuid.uuid4().hex,
                item_type="journal", journal_id=entry.id,
            )))

        for pos, (_day, db_item) in enumerate(db_items):
            db_item.position = pos
            sess.add(db_item)
        return removals, placements


def _check_span(sess: Session, project_id: int, used: int, span_check: SpanCheck) -> None:
    """Run *span_check* on the written, uncommitted rows (#492).

    The span is measured from the rows as written, so what a Replace keeps
    (an activity's stored date, a setting the file lacks) counts as it will
    be. A refusal rolls back everything this import wrote.
    """
    sess.flush()
    try:
        span_check(sess, used, trip_days_used(sess, project_id))
    except Exception:
        sess.rollback()
        raise


def _restore_split(
    row: DBActivity, act: Activity, new_ids: Dict[int, int],
    carried: Dict[int, Activity], settled: Set[int],
) -> None:
    """Link *row* into its split family as the file has it, under the new ids.

    The file's links name ids of the same file (*carried*, by id). A piece
    whose first piece the file does not carry as a family's first piece has
    nothing left to belong to, and becomes a plain activity, as the migration
    treats a piece cut off from its family. A piece whose parent is not of its
    family, or which its own chain of parents loops back to (no split makes
    one), is re-rooted on the first piece. *settled* are the pieces already
    known to lead back to the first piece, shared across the file's pieces.
    """
    root_id = act.split_root_id
    if not is_activity_id(root_id) or root_id == act.id:
        # A family's first piece, or no family at all.
        row.split_base_name = act.split_base_name
        return
    head = carried.get(root_id)
    if head is None or head.split_root_id not in (None, root_id):
        return
    parent_id = act.split_parent_id
    keep = _keeps_parent(act.id, parent_id, root_id, carried, settled)
    row.split_root_id = new_ids[root_id]
    row.split_parent_id = new_ids[parent_id] if keep else new_ids[root_id]
    row.split_base_name = act.split_base_name


def _keeps_parent(
    piece_id: int, parent_id, root_id: int,
    carried: Dict[int, Activity], settled: Set[int],
) -> bool:
    """Whether piece *piece_id* of the family *root_id* keeps the file's
    parent *parent_id*: one of its family, and not a link in a loop through
    the piece itself.

    Following the parents from there ends at the first piece, at a piece whose
    own parent is not of the family (re-rooted in turn), or in a loop; only a
    loop back to *piece_id* is this piece's to break. The pieces of a walk
    that ended are added to *settled*, so no walk goes over them again.
    """
    def of_family(file_id) -> bool:
        if file_id == root_id:
            return True
        piece = carried.get(file_id) if is_activity_id(file_id) else None
        return piece is not None and piece.split_root_id == root_id

    if not of_family(parent_id) or parent_id == piece_id:
        return False
    path: List[int] = []
    seen: Set[int] = set()
    cur = parent_id
    while cur != root_id and of_family(cur) and cur not in settled:
        if cur == piece_id:
            return False
        if cur in seen:
            return True  # a loop elsewhere: those pieces break it themselves
        path.append(cur)
        seen.add(cur)
        cur = carried[cur].split_parent_id
    settled.update(path)
    return True


def _restore_snapshot(row: DBActivity, act: Activity) -> None:
    """Store the file's edit state on *row*: whether the track was edited, and
    the track and figures from before the first edit, which a reset restores.
    A snapshot field holding an envelope is stored as the envelope."""
    row.is_edited = bool(act.is_edited)
    row.original_polyline = act.original_polyline
    op = act.original_elevation_profile
    row.original_elevation_profile_json = (
        json.dumps({"distances_km": op[0], "elevations_m": op[1]}) if op
        else act.original_elevation_profile_enc or None)
    row.original_start_latlng_json = (
        json.dumps(act.original_start_latlng) if act.original_start_latlng
        else act.original_start_latlng_enc or None)
    row.original_end_latlng_json = (
        json.dumps(act.original_end_latlng) if act.original_end_latlng
        else act.original_end_latlng_enc or None)
    for name in ("total_elevation_gain", "distance", "moving_time", "elapsed_time",
                 "average_speed", "elev_high", "elev_low"):
        setattr(row, f"original_{name}", getattr(act, f"original_{name}"))


@dataclasses.dataclass
class PhotoRemoval:
    """Photo files to delete once a replace has committed.

    ``kind`` is the directory under the user's tree ("memories" or
    "journal"), ``content_id`` the memory or journal entry id naming the
    folder. ``remove_dir`` when the entry itself is gone.
    """
    user_info_id: int
    kind: str
    content_id: int
    uuids: List[str]
    remove_dir: bool = False


@dataclasses.dataclass(frozen=True)
class Placement:
    """A staged photo to move into place once an import has committed (#469).

    ``kind`` and ``row_id`` name the folder, as for :class:`PhotoRemoval`:
    the committed memory or journal entry whose ``photos_json`` holds
    ``uuid``.
    """
    kind: str
    row_id: int
    uuid: str
    staged: StagedPhoto


def _wanted_public_ids(project: Project) -> Set[str]:
    """The file's memory public_ids: what Replace keeps memories by."""
    return {
        it.memory.public_id for it in project.items
        if it.item_type == "memory" and it.memory is not None
        and isinstance(it.memory.public_id, str)
    }


def _wanted_journal_ids(project: Project) -> Set[int]:
    """The file's journal entry ids: what Replace keeps the owner's entries by."""
    return {
        it.journal.id for it in project.items
        if it.item_type == "journal" and it.journal is not None
        and type(it.journal.id) is int
    }


def _author(entry: DBJournalEntry, owner_id: int) -> int:
    """Who wrote *entry*: a NULL author is the trip owner (#106)."""
    return entry.user_info_id if entry.user_info_id is not None else owner_id


def _on_disk(folder: Optional[Path], name) -> bool:
    """True if the photo *name*'s full file is in *folder*."""
    path = photo_file(folder, name) if folder is not None else None
    return path is not None and path.is_file()


def _staged_for(staged: StagedPhotos, kind: str, file_id) -> Dict[str, StagedPhoto]:
    """The photos staged for the file's item *file_id*, by uuid."""
    return staged.get((kind, file_id), {}) if type(file_id) is int else {}


def _stored_photos(
    listed, mine: Dict[str, StagedPhoto], folder: Optional[Path],
) -> Tuple[List[str], List[str]]:
    """The photo names a row stores, and those among them to place.

    The file's own list *listed*, in order and once each, keeping a name only
    if it has a file: already in the kept row's *folder* (None for a new
    row), or staged in *mine*. Never a folder listing, so a name the file no
    longer lists stays dropped. A name already in place is not placed again.
    """
    names: List[str] = []
    to_place: List[str] = []
    for name in listed or []:
        if name in names:
            continue  # placed once, stored once
        if _on_disk(folder, name):
            names.append(name)
        elif is_photo_name(name) and name in mine:
            names.append(name)
            to_place.append(name)
    return names, to_place


def _photos(photos_json: Optional[str]) -> List[str]:
    try:
        photos = json.loads(photos_json or "[]")
    except ValueError:
        return []
    return [p for p in photos if isinstance(p, str)] if isinstance(photos, list) else []


def _update_memory(
    sess: Session, owner_id: int, row: DBMemory, mem, photos: List[str],
) -> List[PhotoRemoval]:
    """Update *row* from the file's *mem*, storing *photos* (the file's list,
    kept to the names that have a file). Returns the photos the file no
    longer lists, for deletion."""
    text_changed = (row.name, row.description) != (mem.name, mem.description)
    dropped = [p for p in _photos(row.photos_json) if p not in set(mem.photos or [])]
    row.name = mem.name
    row.date = mem.date
    row.time = mem.time
    row.description = mem.description
    row.photos_json = json.dumps(photos)
    row.geo_mode = mem.geo_mode
    row.lat = mem.lat
    row.lon = mem.lon
    sess.add(row)
    if text_changed:
        # Both are derived from the old text: a stale translation, or a share
        # link still showing what the owner just replaced.
        for model in (DBMemoryTranslation, DBShareMemoryContent):
            sess.execute(delete(model).where(model.memory_id == row.id))
    return [PhotoRemoval(owner_id, "memories", row.id, dropped)] if dropped else []


def _update_journal(
    sess: Session, owner_id: int, row: DBJournalEntry, entry, photos: List[str],
) -> List[PhotoRemoval]:
    """As :func:`_update_memory`, for a journal entry."""
    dropped = [p for p in _photos(row.photos_json) if p not in set(entry.photos or [])]
    row.date = entry.date
    row.time = entry.time
    row.description = entry.description
    row.photos_json = json.dumps(photos)
    row.geo_mode = entry.geo_mode
    row.lat = entry.lat
    row.lon = entry.lon
    sess.add(row)
    return [PhotoRemoval(owner_id, "journal", row.id, dropped)] if dropped else []


def _item_day(item, project: Project) -> Optional[str]:
    """The "YYYY-MM-DD" an item belongs to, when it has one."""
    if item.item_type == "activity":
        act = project.activity_by_id(item.activity_id) if item.activity_id is not None else None
        when = act.start_date_local if act is not None else None
        return when.isoformat()[:10] if when is not None else None
    content = getattr(item, item.item_type, None)
    day = getattr(content, "date", None)
    return day[:10] if isinstance(day, str) and day else None


def _set_content_columns(row: DBProject, project: Project, *, replacing: bool = False) -> None:
    """The trip columns a .traxj import writes, as save_project writes them.

    Its content always. Its settings (issue #465) too, except that on a
    Replace (*replacing*) a setting the file does not carry is kept as the
    trip has it: an older export, or the ZIP export's trip file, carries no
    style, and has no say over the trip's.
    """
    row.version = project.version
    row.filter_state_json = json.dumps({
        "start_date": project.filter_state.start_date,
        "end_date": project.filter_state.end_date,
        "activity_types": project.filter_state.activity_types,
    })
    row.day_meta_json = json.dumps({
        dk: {"difficulty": dm.difficulty, "sleeping": dm.sleeping,
             "weather": dm.weather, "journal": dm.journal,
             "tags": dm.tags, "counters": day_counters_to_json(dm.counters)}
        for dk, dm in project.day_meta.items()
    })
    def takes(key: str) -> bool:
        return not replacing or key in project.settings_carried

    groups = (project.sleeping_option_groups if takes("sleeping_option_groups")
              else _stored_sleeping_groups(row.sleeping_options_json))
    row.sleeping_options_json = json.dumps([
        {"name": n, "group": groups.get(n, DEFAULT_SLEEPING_GROUPS.get(n, "Other"))}
        for n in project.sleeping_options
    ])

    if takes("trip_start"):
        row.trip_start = project.trip_start
    if takes("trip_end"):
        row.trip_end = project.trip_end
    if takes("counters"):
        row.counters_json = json.dumps(
            [{"name": c.name, "start": c.start} for c in project.counters])
    for key in ("track_color", "track_secondary_color", "track_width",
                "alternating_track_colors", "elevation_chart_color",
                "elevation_chart_show_line", "color_by_type"):
        if takes(key):
            setattr(row, key, getattr(project, key))
    if takes("type_styles"):
        row.type_styles_json = json.dumps(project.type_styles)
    if takes("languages"):
        row.languages_json = json.dumps(project.languages)


def _stored_sleeping_groups(raw: Optional[str]) -> Dict[str, str]:
    """The trip's own sleeping-option groups, from its stored options."""
    try:
        options = json.loads(raw or "[]")
    except ValueError:
        return {}
    return {o["name"]: o["group"] for o in options if isinstance(o, dict)
            and isinstance(o.get("name"), str) and isinstance(o.get("group"), str)}
