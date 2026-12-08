"""SQLModel table models for project, activity, and Strava-cache storage.

These are the *database* representations.  The in-memory domain models live in
``src/models/activity.py`` and ``src/models/project.py``; this module only
handles persistence.

Table names are kept short and lowercase to match SQLite conventions:
  project, activity, projectitem, stravacache
"""
from __future__ import annotations

import time
import uuid
from typing import Optional

import sqlmodel
from sqlalchemy import BigInteger, Index, UniqueConstraint, delete, false, text


class DBProject(sqlmodel.SQLModel, table=True):
    """A named journey project owned by one user."""

    __tablename__ = "project"
    # Trips are addressed by (owner, name), so a name names one trip. Checking
    # a name is free before inserting cannot hold under concurrent requests;
    # this is what makes the loser fail instead of shadowing the winner
    # (issue #452). Mirrors migration 5e2b7c1d9a40.
    __table_args__ = (
        Index("uq_project_user_name", "user_info_id", "name", unique=True),
        # AUTOINCREMENT: SQLite would otherwise hand a deleted trip's id to the
        # next one created, and caches, job payloads and share links keyed by
        # project id would then name a stranger's trip (#681). Mirrors
        # migration f4c8a2e6d1b9. No effect on Postgres, whose sequences never
        # reuse.
        {"sqlite_autoincrement": True},
    )

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    # The trip's permanent id on the wire, where it is called ``trip_id``
    # (#681). Random rather than the primary key, which counts the trips;
    # never changes, so a rename cannot lose the trip.
    public_id: str = sqlmodel.Field(
        default_factory=lambda: uuid.uuid4().hex, index=True, unique=True)
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id", index=True)
    name: str = sqlmodel.Field(index=True)
    version: int = sqlmodel.Field(default=1)
    # Optimistic-lock counter, bumped on every save_project; distinct from the
    # user-facing `version` (project schema version). Detects concurrent writes.
    lock_version: int = sqlmodel.Field(default=0)
    # JSON-serialised ProjectFilterState: {"start_date": …, "end_date": …, "activity_types": …}
    filter_state_json: str = sqlmodel.Field(default="{}")
    created_at: float = sqlmodel.Field(default_factory=time.time)
    updated_at: float = sqlmodel.Field(default_factory=time.time)
    # UUID token granting read-only public access (with memories); None = not shared
    share_token: Optional[str] = sqlmodel.Field(default=None, index=True)
    # UUID token granting read-only public access WITHOUT memory items; None = not shared
    share_token_no_memories: Optional[str] = sqlmodel.Field(default=None, index=True)
    # User-defined trip start date override ("YYYY-MM-DD"); None = infer from activities
    trip_start: Optional[str] = sqlmodel.Field(default=None)
    # User-defined trip end date ("YYYY-MM-DD"); None = trip still ongoing
    trip_end: Optional[str] = sqlmodel.Field(default=None)
    # Pre-computed project stats JSON; recomputed after any mutation
    stats_json: Optional[str] = sqlmodel.Field(default=None)
    # Day metadata keyed by "YYYY-MM-DD": difficulty, sleeping, weather, journal
    day_meta_json: Optional[str] = sqlmodel.Field(default="{}")
    # Ordered list of sleeping option strings (project-configurable)
    sleeping_options_json: Optional[str] = sqlmodel.Field(default="[]")
    # Project-defined counters: [{name, start}]
    counters_json: Optional[str] = sqlmodel.Field(default="[]")
    # Track display style
    track_color: str = sqlmodel.Field(default="#F97316")
    track_secondary_color: Optional[str] = sqlmodel.Field(default=None)  # "#RRGGBB" or None = auto-derive
    track_width: float = sqlmodel.Field(default=2.5)
    alternating_track_colors: bool = sqlmodel.Field(default=False)
    # Elevation chart style
    elevation_chart_color: Optional[str] = sqlmodel.Field(default=None)  # "#RRGGBB" or None = use black
    elevation_chart_show_line: bool = sqlmodel.Field(default=True)
    # Per-activity/segment-type colour+style overrides (issue #95). Off by
    # default so existing projects keep today's flat track_color rendering.
    color_by_type: bool = sqlmodel.Field(default=False)
    # JSON dict: {"ride": {"color": "#RRGGBB", "style": "solid"|"dashed"|"dotted"}, ...}
    type_styles_json: str = sqlmodel.Field(default="{}")
    # JSON array of ISO 639-1 language codes for memory translations, e.g. '["fr","de"]'
    languages_json: Optional[str] = sqlmodel.Field(default=None)


# ---------------------------------------------------------------------------
# Schema contract registry for DBProject
# ---------------------------------------------------------------------------
# Every column on DBProject must appear in exactly one of the two sets below.
# _PROJECT_SERIALIZED_FIELDS  — columns that _row_to_project() reads into the
#                               domain Project; must be kept in sync with the
#                               serialiser in src/project/project_repo.py.
# _PROJECT_INFRA_FIELDS       — columns that are infrastructure / audit / cache
#                               and are NOT surfaced in the Project domain model.
#
# Adding a new column without updating these sets causes a RuntimeError at
# startup (via _check_schema_contract) and a failing schema contract test.

_PROJECT_SERIALIZED_FIELDS: frozenset[str] = frozenset({
    "name",
    "version",
    "filter_state_json",
    "trip_start",
    "trip_end",
    "day_meta_json",
    "sleeping_options_json",
    "counters_json",
    "track_color",
    "track_secondary_color",
    "track_width",
    "alternating_track_colors",
    "elevation_chart_color",
    "elevation_chart_show_line",
    "languages_json",
    "color_by_type",
    "type_styles_json",
})

_PROJECT_INFRA_FIELDS: frozenset[str] = frozenset({
    "id",
    "public_id",
    "user_info_id",
    "lock_version",
    "created_at",
    "updated_at",
    "share_token",
    "share_token_no_memories",
    "stats_json",
})


def _check_schema_contract() -> None:
    """Raise RuntimeError if DBProject columns diverge from the registry.

    Called from the FastAPI lifespan so drift is caught at startup, not silently
    at runtime.  Also exercised by tests/test_schema_contract.py.
    """
    actual = {col.name for col in DBProject.__table__.columns}
    known = _PROJECT_SERIALIZED_FIELDS | _PROJECT_INFRA_FIELDS

    unregistered = actual - known
    if unregistered:
        raise RuntimeError(
            f"DBProject column(s) not registered in the schema contract: "
            f"{sorted(unregistered)}. "
            "Add each column to _PROJECT_SERIALIZED_FIELDS or _PROJECT_INFRA_FIELDS "
            "in models/project_db.py and update _row_to_project() accordingly."
        )

    missing = _PROJECT_SERIALIZED_FIELDS - actual
    if missing:
        raise RuntimeError(
            f"_PROJECT_SERIALIZED_FIELDS references column(s) absent from DBProject: "
            f"{sorted(missing)}. "
            "Update the registry to match the current model."
        )


class DBProjectMember(sqlmodel.SQLModel, table=True):
    """A non-owner user with access to a project (issue #106; roles: #109).

    ``role`` is one of "viewer" (read-only), "editor" (content mutations —
    activities, segments, memories, people, counters, imports), or "co-owner"
    (editor + rename, share links, member management). Delete and transfer
    stay owner-only regardless of role — see api/project_access.py.
    """

    __tablename__ = "projectmember"
    __table_args__ = (UniqueConstraint("project_id", "user_info_id"),)

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id", index=True)
    role: str = sqlmodel.Field(default="editor")
    invited_by: int = sqlmodel.Field(foreign_key="userinfo.id")
    created_at: float = sqlmodel.Field(default_factory=time.time)


class DBProjectInvite(sqlmodel.SQLModel, table=True):
    """An invite-link token that grants membership on accept (issue #106).

    Multi-use: any logged-in user who opens the link joins with ``role`` until
    the owner (or a co-owner) revokes it (revoke deletes the row, mirroring
    share-token revocation). At most one active invite per project — creation
    is idempotent like share links. ``role`` defaults to "editor" (issue #109);
    only the trip owner may create a "co-owner" invite.
    """

    __tablename__ = "projectinvite"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    token: str = sqlmodel.Field(
        default_factory=lambda: uuid.uuid4().hex, index=True, unique=True)
    role: str = sqlmodel.Field(default="editor")
    created_by: int = sqlmodel.Field(foreign_key="userinfo.id")
    created_at: float = sqlmodel.Field(default_factory=time.time)


class DBProjectPendingInvite(sqlmodel.SQLModel, table=True):
    """An invite addressed to one email address (issue #110).

    Distinct from :class:`DBProjectInvite`, which is a single multi-use link
    per project that anyone signed in may accept. A pending invite is targeted:
    it carries its own token, only the named address may accept it, and it can
    be revoked individually — revoking the shared link cannot do that, since it
    would cut off everyone at once.

    ``email`` is stored normalised (``src/email/address.normalize_email``); the
    unique constraint with ``project_id`` is what makes re-inviting the same
    person a re-send rather than a second row.

    ``accepted_at`` stays NULL while pending. Accepted rows are kept rather
    than deleted so the owner's list can show that an invite was taken up, and
    so re-accepting the same token is idempotent instead of a 404.
    """

    __tablename__ = "projectpendinginvite"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    email: str = sqlmodel.Field(index=True)
    token: str = sqlmodel.Field(
        default_factory=lambda: uuid.uuid4().hex, index=True, unique=True)
    role: str = sqlmodel.Field(default="editor")
    invited_by: int = sqlmodel.Field(foreign_key="userinfo.id")
    created_at: float = sqlmodel.Field(default_factory=time.time)
    accepted_at: Optional[float] = sqlmodel.Field(default=None)

    __table_args__ = (UniqueConstraint("project_id", "email"),)


class DBProjectSyncMeta(sqlmodel.SQLModel, table=True):
    """Per-project auto-sync configuration and last-synced timestamps."""

    __tablename__ = "projectsyncmeta"

    project_id: int = sqlmodel.Field(primary_key=True, foreign_key="project.id")
    linked_ps_trip_id: Optional[int] = sqlmodel.Field(default=None)
    auto_sync_enabled: bool = sqlmodel.Field(default=True)
    last_strava_sync_at: Optional[float] = sqlmodel.Field(default=None)
    last_ps_sync_at: Optional[float] = sqlmodel.Field(default=None)


class DBActivity(sqlmodel.SQLModel, table=True):
    """Activity row — held by exactly one project (#592).

    The same Strava activity in two trips is two rows, one per trip, tied
    together by nothing but ``strava_id``. Rows created before #592 keep their
    Strava id as primary key; the id carries no meaning beyond identifying
    the row.  Datetime fields are stored as ISO-8601 UTC
    strings so they sort lexicographically and require no conversion layer.
    """

    __tablename__ = "activity"

    id: int = sqlmodel.Field(primary_key=True)  # Strava activity ID
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id", index=True)

    # Core fields — always populated
    name: str = sqlmodel.Field(default="")
    type: str = sqlmodel.Field(default="", index=True)
    distance: float = sqlmodel.Field(default=0.0)           # metres
    moving_time: int = sqlmodel.Field(default=0)            # seconds
    elapsed_time: int = sqlmodel.Field(default=0)           # seconds
    total_elevation_gain: float = sqlmodel.Field(default=0.0)
    start_date: str = sqlmodel.Field(default="", index=True)  # ISO-8601 UTC
    start_date_local: str = sqlmodel.Field(default="")
    timezone: str = sqlmodel.Field(default="UTC")

    # Social counts
    achievement_count: int = sqlmodel.Field(default=0)
    kudos_count: int = sqlmodel.Field(default=0)
    comment_count: int = sqlmodel.Field(default=0)
    athlete_count: int = sqlmodel.Field(default=0)
    photo_count: int = sqlmodel.Field(default=0)
    pr_count: int = sqlmodel.Field(default=0)
    total_photo_count: int = sqlmodel.Field(default=0)

    # Boolean flags
    trainer: bool = sqlmodel.Field(default=False)
    commute: bool = sqlmodel.Field(default=False)
    manual: bool = sqlmodel.Field(default=False)
    private: bool = sqlmodel.Field(default=False)
    flagged: bool = sqlmodel.Field(default=False)
    has_kudoed: bool = sqlmodel.Field(default=False)
    # No heart-rate columns (issue #442): health data under GDPR, unused by
    # any feature. Dropped by migration a442d0e1f2b3; see src/models/activity.py.

    # Speed
    average_speed: float = sqlmodel.Field(default=0.0)
    max_speed: float = sqlmodel.Field(default=0.0)

    # Optional inline fields
    gear_id: Optional[str] = sqlmodel.Field(default=None)
    elev_high: Optional[float] = sqlmodel.Field(default=None)
    elev_low: Optional[float] = sqlmodel.Field(default=None)

    # Coordinates stored as JSON strings: "[lat, lon]"
    start_latlng_json: Optional[str] = sqlmodel.Field(default=None)
    end_latlng_json: Optional[str] = sqlmodel.Field(default=None)

    # GPS and elevation data — may be None until enrichment completes
    summary_polyline: Optional[str] = sqlmodel.Field(default=None)
    # {"distances_km": [...], "elevations_m": [...]}
    elevation_profile_json: Optional[str] = sqlmodel.Field(default=None)
    # Downsampled copy of elevation_profile_json (~300 pts) for the low-res-first
    # chart. Lightweight (never deferred) so meta/low-res loads stay fast without
    # reading the multi-MB full profile. Derived; see elevation_downsample.py.
    elevation_profile_low_res_json: Optional[str] = sqlmodel.Field(default=None)

    # Geometry-edit state (issue #31). When True the track was edited locally
    # (trim/add/remove/split) and Strava sync/enrichment must SKIP this row so
    # the edit is not overwritten. The original_* columns snapshot the pre-edit
    # geometry once, enabling a reversible "Reset to Strava". DB-only — the
    # snapshots are never surfaced in the domain model or the .traxj file.
    is_edited: bool = sqlmodel.Field(default=False)
    original_polyline: Optional[str] = sqlmodel.Field(default=None)
    original_elevation_profile_json: Optional[str] = sqlmodel.Field(default=None)
    #: The gain this activity had before its first edit — Strava's own figure on
    #: a synced activity, ours on a GPX import. Snapshotted beside the geometry
    #: above and restored by a reset, because an edit no longer recomputes the
    #: number from scratch: it scales whatever was there (issue #386).
    original_total_elevation_gain: Optional[float] = sqlmodel.Field(default=None)
    #: The scalars the activity had before its first edit, snapshotted beside
    #: the geometry so a reset can restore them verbatim instead of recomputing
    #: them from the original track — which it cannot do once that track is a
    #: client-side E2EE envelope (docs/plans/E2EE_REMNANTS_PLAN.md decision 7). NULL
    #: on an unedited row, and on an edited row snapshotted before these columns
    #: existed whose original geometry is encrypted or missing (migration
    #: c4e2a9f1b7d3 backfilled the rest).
    original_distance: Optional[float] = sqlmodel.Field(default=None)
    original_moving_time: Optional[int] = sqlmodel.Field(default=None)
    original_elapsed_time: Optional[int] = sqlmodel.Field(default=None)
    original_average_speed: Optional[float] = sqlmodel.Field(default=None)
    original_elev_high: Optional[float] = sqlmodel.Field(default=None)
    original_elev_low: Optional[float] = sqlmodel.Field(default=None)
    original_start_latlng_json: Optional[str] = sqlmodel.Field(default=None)
    original_end_latlng_json: Optional[str] = sqlmodel.Field(default=None)

    # Split-family tracking (issue #45 follow-up). NULL on a row that has never
    # been split (or is the root of a family — the very first piece, which by
    # definition has no parent of its own). A tail row created by split_activity
    # always has this set to the id of the ORIGINAL first piece, so the whole
    # family can be found in one query regardless of how deep the split chain
    # goes (splitting an already-split tail sets its own tail's split_root_id to
    # the SAME root, not to the immediate parent). split_base_name is the clean
    # pre-split name, captured once on the root the first time it's split, so
    # renumbering ("<name> (i/N)") never accumulates on top of a previous
    # renumbering. DB-only — not surfaced in the domain model, same as the
    # original_* snapshot columns above.
    split_root_id: Optional[int] = sqlmodel.Field(default=None, index=True)
    split_base_name: Optional[str] = sqlmodel.Field(default=None)
    # The piece this one was cut directly OUT of — the immediate parent, where
    # split_root_id is the family's first piece however deep the chain (issue
    # #143). Both are needed: the root answers "which family is this", the parent
    # answers "what does resetting this piece grow back over", which is exactly
    # its transitive descendants. NULL on a row that was never cut out of another.
    split_parent_id: Optional[int] = sqlmodel.Field(default=None, index=True)

    # Async Strava re-fetch state (issue #148). A re-fetch makes two Strava calls
    # and can take minutes (rate-limiter waits, 429 backoff), so it runs as a
    # background job and the client polls /meta for these. NULL means "never
    # re-fetched"; otherwise "pending" | "resolved" | "failed", mirroring the
    # segment route_* columns. Written ONLY by the job's own bookkeeping —
    # force_update_activity deliberately does not touch them, so the job cannot
    # clobber its own status while writing the freshly fetched activity.
    refresh_status: Optional[str] = sqlmodel.Field(default=None)
    refresh_started_at: Optional[str] = sqlmodel.Field(default=None)  # ISO-8601 UTC
    refresh_error: Optional[str] = sqlmodel.Field(default=None)

    # Import origin. NULL = from Strava (today's implicit default), "gpx" = imported
    # from a GPX file.
    source: Optional[str] = sqlmodel.Field(default=None)
    #: Fingerprint of what was imported, so re-importing the same file is
    #: recognised instead of silently becoming a second overlapping activity.
    #: Indexed because it is looked up on every import (issue #260, unit 2).
    source_id: Optional[str] = sqlmodel.Field(default=None, index=True)

    #: The Strava activity this row came from, or NULL for a local row (GPX
    #: import, split piece). The row id is not a Strava id: each trip holds its
    #: own row, so one Strava activity can be several rows, one per trip. Hence
    #: indexed but not unique (#592; backfilled by migration b3e9d71c4a58).
    strava_id: Optional[int] = sqlmodel.Field(
        default=None, index=True, sa_type=BigInteger)
    #: The account whose Strava connection the activity came from, kept apart
    #: from ``user_info_id`` (the owner of the trip holding the row): refresh
    #: and enrichment use this account's token. NULL once that account is
    #: deleted, and on local rows (#592, plan Decision 5).
    strava_user_id: Optional[int] = sqlmodel.Field(default=None)

    # Safety valve: unmapped Strava fields that may arrive in the future
    extra_json: str = sqlmodel.Field(default="{}")


class DBActivityGeoPrepared(sqlmodel.SQLModel, table=True):
    """An activity's track prepared for zoom-level-of-detail serving (issue #369).

    A side table rather than a column on ``activity``: that table is read by
    ``sess.get()`` and by ``include_heavy=False`` loads which already defer two
    overflow columns, and a third big one would have to be deferred everywhere
    or it slows ``/meta``. Written by every path that writes
    ``summary_polyline`` (see ``store_prepared_geometry``), read by the
    simplified geo endpoints, and absent for an activity the server cannot
    prepare — one whose polyline is a client-side E2EE envelope, or too short
    to draw.

    ``version`` is ``PREPARED_GEO_VERSION`` at write time; a row at any other
    version is treated as missing and rebuilt. ``blob`` is the format described
    in ``src/models/prepared_geo.py``.

    SQLite does not enforce the foreign key here (``models/db.py`` sets no
    ``PRAGMA foreign_keys``), so whoever deletes an activity row deletes this
    one explicitly.
    """

    __tablename__ = "activity_geo_prepared"

    activity_id: int = sqlmodel.Field(primary_key=True, foreign_key="activity.id")
    version: int
    blob: bytes


class DBMemory(sqlmodel.SQLModel, table=True):
    """A user-authored memory attached to a project and a specific date."""

    __tablename__ = "memory"
    # A Polarsteps step may be imported at most once per project. Partial so the
    # many NULL ids (non-Polarsteps memories) stay exempt. Mirrors migration
    # c9d0e1f2a3b4. Kept here so the constraint travels with the model metadata.
    __table_args__ = (
        Index(
            "uq_memory_project_polarsteps_step_id",
            "project_id",
            "polarsteps_step_id",
            unique=True,
            sqlite_where=text("polarsteps_step_id IS NOT NULL"),
            postgresql_where=text("polarsteps_step_id IS NOT NULL"),
        ),
        # AUTOINCREMENT: SQLite would otherwise hand a deleted memory's id to
        # the next one created, and a photo write still in flight for the
        # deleted one would land in it (#237/#511 plan D4c). No effect on
        # Postgres, whose sequences never reuse.
        {"sqlite_autoincrement": True},
    )

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    # Stable public identifier used in durable share URLs. Generated once at
    # creation and never changed — decoupled from the reassignable primary key
    # so a delete+recreate or full re-import never breaks an existing link.
    public_id: str = sqlmodel.Field(
        default_factory=lambda: uuid.uuid4().hex, index=True, unique=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    name: Optional[str] = sqlmodel.Field(default=None)
    date: str = sqlmodel.Field(index=True)      # "YYYY-MM-DD"
    time: Optional[str] = sqlmodel.Field(default=None)   # "HH:MM"
    description: Optional[str] = sqlmodel.Field(default=None)
    photos_json: str = sqlmodel.Field(default="[]")  # JSON array of base UUID strings
    # Photo placement state {"epoch": int, "ranks": {uuid: int}}; NULL reads as
    # epoch 0, no ranks. See api/photo_order.py.
    photo_order_json: Optional[str] = sqlmodel.Field(default=None)
    geo_mode: str = sqlmodel.Field(default="start_of_day")
    lat: Optional[float] = sqlmodel.Field(default=None)
    lon: Optional[float] = sqlmodel.Field(default=None)
    polarsteps_step_id: Optional[int] = sqlmodel.Field(default=None, index=True)
    # E2EE marker (issue #26): 0 = plaintext; >=1 = `name`/`description` hold
    # self-describing ciphertext blobs encrypted client-side under the user's CMK.
    enc_version: int = sqlmodel.Field(default=0)


class DBJournalEntry(sqlmodel.SQLModel, table=True):
    """A private, per-user journal entry attached to a project and a specific date.

    ``user_info_id`` is the entry's author (issue #106): with travel companions
    a shared project can hold journal entries from several users, and each user
    only ever sees their own. NULL = legacy row created before the column
    existed, owned by the project owner.
    """

    __tablename__ = "journalentry"
    # A client-supplied idempotency token may be used at most once per project:
    # a client-perceived timeout followed by a manual retry must dedupe rather
    # than create a second entry. Partial so the many rows with no token
    # (older clients, or none supplied) stay exempt. Mirrors migration
    # c9d0e1f2a3b4 / uq_memory_project_polarsteps_step_id. Kept here so the
    # constraint travels with the model metadata.
    __table_args__ = (
        Index(
            "uq_journalentry_project_client_token",
            "project_id",
            "client_token",
            unique=True,
            sqlite_where=text("client_token IS NOT NULL"),
            postgresql_where=text("client_token IS NOT NULL"),
        ),
        # AUTOINCREMENT: as for DBMemory, a deleted entry's id must never be
        # handed to the next one (#237/#511 plan D4c).
        {"sqlite_autoincrement": True},
    )

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    user_info_id: Optional[int] = sqlmodel.Field(default=None, foreign_key="userinfo.id", index=True)
    date: str = sqlmodel.Field(index=True)      # "YYYY-MM-DD"
    time: Optional[str] = sqlmodel.Field(default=None)
    description: Optional[str] = sqlmodel.Field(default=None)
    photos_json: str = sqlmodel.Field(default="[]")
    # Photo placement state {"epoch": int, "ranks": {uuid: int}}; NULL reads as
    # epoch 0, no ranks. See api/photo_order.py.
    photo_order_json: Optional[str] = sqlmodel.Field(default=None)
    geo_mode: str = sqlmodel.Field(default="start_of_day")
    lat: Optional[float] = sqlmodel.Field(default=None)
    lon: Optional[float] = sqlmodel.Field(default=None)
    # E2EE marker (issue #26): 0 = plaintext `description`; >=1 = ciphertext blob.
    enc_version: int = sqlmodel.Field(default=0)
    # Client-generated idempotency token: a save action's retries all resend
    # the same value, while a genuinely new entry gets a fresh one (issue:
    # journal entries had no duplicate guard, found during a mutation-
    # propagation audit). None for older clients that don't send it. No plain
    # index: every lookup is scoped by project_id too, already covered by the
    # partial unique index above.
    client_token: Optional[str] = sqlmodel.Field(default=None)


class DBPerson(sqlmodel.SQLModel, table=True):
    """A person met on a trip (issue #40) — owner-only, per-project.

    All identity fields are optional: a person may be just a first name or even
    "Unknown". Referenced by DBEncounter rows; never exposed in shared views.
    """

    __tablename__ = "person"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    name: Optional[str] = sqlmodel.Field(default=None)
    email: Optional[str] = sqlmodel.Field(default=None)
    phone: Optional[str] = sqlmodel.Field(default=None)
    polarsteps: Optional[str] = sqlmodel.Field(default=None)  # username or profile URL
    notes: Optional[str] = sqlmodel.Field(default=None)
    avatar_photo: Optional[str] = sqlmodel.Field(default=None)  # base UUID filename
    # JSON list of {"network", "handle"} social links; the polarsteps column above
    # is kept and mirrored from the "polarsteps" entry so the shared-trip view works.
    socials_json: Optional[str] = sqlmodel.Field(default=None)
    nationalities_json: Optional[str] = sqlmodel.Field(default=None)  # JSON list of ISO 3166-1 alpha-2 codes
    residence: Optional[str] = sqlmodel.Field(default=None)  # "city, country" where they live
    # Membership in at most one group (issue #50); null = ungrouped.
    group_id: Optional[int] = sqlmodel.Field(default=None, foreign_key="person_group.id", index=True)
    created_at: float = sqlmodel.Field(default_factory=time.time)


class DBPersonGroup(sqlmodel.SQLModel, table=True):
    """A named group of people met on a trip (issue #50) — owner-only, per-project.

    Members are DBPerson rows whose group_id points here. Own fields: name,
    nationalities, socials. Never exposed in shared views.
    """

    __tablename__ = "person_group"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    name: Optional[str] = sqlmodel.Field(default=None)
    nationalities_json: Optional[str] = sqlmodel.Field(default=None)  # JSON list of ISO alpha-2 codes
    socials_json: Optional[str] = sqlmodel.Field(default=None)        # JSON list of {"network","handle"}
    created_at: float = sqlmodel.Field(default_factory=time.time)


class DBEncounter(sqlmodel.SQLModel, table=True):
    """Meeting a person or group on a given day/place (issue #40, #56) — owner-only, per-project.

    Exactly one of person_id/group_id is set (enforced at the API layer).
    """

    __tablename__ = "encounter"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    person_id: Optional[int] = sqlmodel.Field(default=None, foreign_key="person.id", index=True)
    group_id: Optional[int] = sqlmodel.Field(default=None, foreign_key="person_group.id", index=True)
    date: str = sqlmodel.Field(index=True)      # "YYYY-MM-DD"
    time: Optional[str] = sqlmodel.Field(default=None)   # "HH:MM"
    description: Optional[str] = sqlmodel.Field(default=None)
    geo_mode: str = sqlmodel.Field(default="start_of_day")
    lat: Optional[float] = sqlmodel.Field(default=None)
    lon: Optional[float] = sqlmodel.Field(default=None)


class DBProjectItem(sqlmodel.SQLModel, table=True):
    """One ordered entry in a project — an activity ref, segment, memory, journal, or encounter."""

    __tablename__ = "projectitem"
    __table_args__ = (
        # Both lookups are always scoped to a project, so the composite is what
        # gets used — a bare index on uid/segment_id would never be chosen.
        # The uid index is partial: rows predating the column (issue #173) may
        # still carry NULL, and several NULLs must not collide under UNIQUE.
        Index("ix_projectitem_project_uid", "project_id", "uid",
              unique=True, sqlite_where=text("uid IS NOT NULL")),
        Index("ix_projectitem_project_segment", "project_id", "segment_id"),
    )

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    position: int   # 0-based display order; renumbered on every reorder

    # Durable per-item identity, unique within a project (issue #173). The
    # primary key is not usable for this: item rows used to be deleted and
    # bulk-reinserted on every save, so `id` churned. Persistence diffs on uid.
    # Indexed with project_id — see __table_args__; never on its own, since
    # every lookup is scoped to a project.
    uid: Optional[str] = sqlmodel.Field(default=None)

    item_type: str  # "activity" | "segment" | "memory" | "journal" | "encounter"

    # Populated when item_type == "activity"
    activity_id: Optional[int] = sqlmodel.Field(
        default=None, foreign_key="activity.id"
    )

    # Populated when item_type == "segment"; stores the full ConnectingSegment as JSON
    # (avoids a separate table for a simple object with no independent FK needs)
    segment_json: Optional[str] = sqlmodel.Field(default=None)
    # The segment's logical id, mirrored out of segment_json so it can be
    # indexed — lets the route resolver update one segment's geometry with a
    # targeted UPDATE instead of a whole-project save (issue #173).
    segment_id: Optional[str] = sqlmodel.Field(default=None)

    # Populated when item_type == "memory"
    memory_id: Optional[int] = sqlmodel.Field(
        default=None, foreign_key="memory.id"
    )

    # Populated when item_type == "journal"
    journal_id: Optional[int] = sqlmodel.Field(
        default=None, foreign_key="journalentry.id"
    )

    # Populated when item_type == "encounter"
    encounter_id: Optional[int] = sqlmodel.Field(
        default=None, foreign_key="encounter.id"
    )


class DBPosterJob(sqlmodel.SQLModel, table=True):
    """An async server-side A0 poster-generation job for a project (issue #14).

    Created with status="pending" by POST /api/projects/{name}/poster and
    advanced by the background runner (src/poster/poster_job_runner.py) through
    "running" to a terminal "done"/"failed" state. ``request_json`` is the
    original request body (bounds/orientation/config/memories) so the runner —
    and later units that replace what it renders — can read the parameters back
    out from the job id alone.
    """

    __tablename__ = "posterjob"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id", index=True)
    status: str = sqlmodel.Field(default="pending")  # pending | running | done | failed
    stage: Optional[str] = sqlmodel.Field(default=None)  # human-readable progress label
    error_message: Optional[str] = sqlmodel.Field(default=None)
    request_json: str = sqlmodel.Field(default="{}")  # bounds/orientation/config/memories
    created_at: float = sqlmodel.Field(default_factory=time.time)
    completed_at: Optional[float] = sqlmodel.Field(default=None)
    result_png_path: Optional[str] = sqlmodel.Field(default=None)
    result_pdf_path: Optional[str] = sqlmodel.Field(default=None)
    # Unguessable token for the unauthenticated email download link (issue #14
    # notification email): the poster's files are otherwise owner-only behind a
    # JWT, but the email opening this link may be read on a device with no
    # active session. Same pattern as DBProject.share_token.
    download_token: Optional[str] = sqlmodel.Field(default=None, index=True)


class DBVideoJob(sqlmodel.SQLModel, table=True):
    """An async server-side trip-video render job (docs/plans/TRIP_VIDEO_PLAN.md).

    Mirrors :class:`DBPosterJob`. ``user_info_id`` is the *requester*, not
    necessarily the trip's owner: on a shared trip the companion who asked for
    the render owns the job, its download and its quota charge (D12).

    The rows are also the monthly quota (D3): every ``kind='video'`` job created
    in the current UTC calendar month counts unless it ``failed``, so the
    (user, created_at) index is what the quota check reads. ``kind='preview'``
    rows are short free previews (docs/plans/VIDEO_PREVIEW_PLAN.md D2): they never
    count toward that quota, only toward the hourly preview rate limit (D6).
    ``request_json`` never holds decrypted geometry — that lives only in the
    job's ``geometry.json`` (D2).
    """

    __tablename__ = "videojob"
    __table_args__ = (
        Index("ix_videojob_user_created", "user_info_id", "created_at"),
    )

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id")
    kind: str = sqlmodel.Field(default="video")  # video | preview
    status: str = sqlmodel.Field(default="pending")  # pending | running | done | failed | expired
    stage: Optional[str] = sqlmodel.Field(default=None)  # human-readable progress label
    # Why a failed job failed, shown to the user. Fixed reason strings only,
    # never exception text: an exception message could carry consent-filtered
    # geometry out of the job directory.
    error_message: Optional[str] = sqlmodel.Field(default=None)
    progress: float = sqlmodel.Field(default=0.0)  # 0.0 – 1.0
    request_json: str = sqlmodel.Field(default="{}")  # length/resolution/options, no geometry
    created_at: float = sqlmodel.Field(default_factory=time.time)
    started_at: Optional[float] = sqlmodel.Field(default=None)
    completed_at: Optional[float] = sqlmodel.Field(default=None)
    result_path: Optional[str] = sqlmodel.Field(default=None)
    size_bytes: Optional[int] = sqlmodel.Field(default=None)
    # Unguessable token for the unauthenticated email download link, as on
    # DBPosterJob.
    download_token: Optional[str] = sqlmodel.Field(default=None, index=True)
    expires_at: Optional[float] = sqlmodel.Field(default=None)  # retention end (D8)


class DBRouteJob(sqlmodel.SQLModel, table=True):
    """A queued segment route-resolution job (issue #173, phase D).

    Mirrors :class:`DBPosterJob`. The row is the durable record of intent: the
    queue can lose a job (broker restart, worker killed mid-run, an enqueue that
    fell back in-process and then died with the API) but the row survives, so a
    startup sweep can re-queue anything left non-terminal.

    Before this, the only record that a resolve was owed was
    ``route_status="pending"`` on the segment itself, and the only thing that
    ever noticed a job had been lost was the *Flutter client* — five minutes
    after the fact, and only if someone happened to reopen the project. Recovery
    from a server-side crash now belongs to the server.

    ``started_at`` is the same token written to the segment's
    ``route_started_at``: it is what lets a superseded job's verdict be
    discarded rather than overwriting a newer attempt.

    The job runs by ``project_id`` (#681, D7): a rename does not lose it.
    """

    __tablename__ = "routejob"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id", index=True)
    segment_id: str = sqlmodel.Field(index=True)
    status: str = sqlmodel.Field(default="pending", index=True)  # pending|running|done|failed
    # ISO-8601 UTC; matches the segment's route_started_at for this attempt.
    started_at: Optional[str] = sqlmodel.Field(default=None)
    params_json: str = sqlmodel.Field(default="{}")   # hafas_provider/train_number/date
    error_message: Optional[str] = sqlmodel.Field(default=None)
    created_at: float = sqlmodel.Field(default_factory=time.time)
    completed_at: Optional[float] = sqlmodel.Field(default=None)
    # Bumped each time the startup sweep re-queues this job. A job that keeps
    # dying takes the whole worker with it on every boot, so the sweep gives up
    # after a few attempts and fails it loudly instead of looping forever.
    attempts: int = sqlmodel.Field(default=0)


class DBPhotoUpgradeScan(sqlmodel.SQLModel, table=True):
    """One scan of an Immich album against a trip's photos (issue #33, D8).

    ``user_info_id`` is the person who ran the scan: on a shared trip each
    person has their own scans. A person may keep several scans of a trip but
    only one active (``pending`` or ``scanning``), which the partial unique
    index enforces; "latest" is decided by ``created_at``. The apply columns
    track the batches that replace the selected photos. Rows hold ids, dates,
    sizes and progress only, never image data.
    """

    __tablename__ = "photoupgradescan"
    __table_args__ = (
        Index("ix_photoupgradescan_project_user_created",
              "project_id", "user_info_id", "created_at"),
        # One active scan per (trip, person). Mirrors migration
        # f4a8c2d61e37, so the constraint travels with the model metadata.
        Index(
            "uq_photoupgradescan_active",
            "project_id",
            "user_info_id",
            unique=True,
            sqlite_where=text("status IN ('pending', 'scanning')"),
            postgresql_where=text("status IN ('pending', 'scanning')"),
        ),
    )

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id", index=True)
    album_id: str
    album_name: Optional[str] = sqlmodel.Field(default=None)
    include_memories: bool = sqlmodel.Field(default=True)
    include_journal: bool = sqlmodel.Field(default=True)
    status: str = sqlmodel.Field(default="pending")  # pending | scanning | ready | failed
    stage: Optional[str] = sqlmodel.Field(default=None)  # human-readable progress label
    progress_done: int = sqlmodel.Field(default=0)
    progress_total: int = sqlmodel.Field(default=0)
    error_message: Optional[str] = sqlmodel.Field(default=None)
    heartbeat_at: Optional[float] = sqlmodel.Field(default=None)
    apply_status: str = sqlmodel.Field(default="idle")  # idle | pending | running | done | stopped
    apply_stopped_reason: Optional[str] = sqlmodel.Field(default=None)  # storage_full | interrupted
    apply_heartbeat_at: Optional[float] = sqlmodel.Field(default=None)
    created_at: float = sqlmodel.Field(default_factory=time.time)
    completed_at: Optional[float] = sqlmodel.Field(default=None)
    # Every (photo key, asset id) pair the person rejected on this trip so far,
    # as a JSON list of 2-lists: carried from scan to scan, so a rejection
    # outlives the scan it was made in (U9-R1-1).
    rejected_pairs_json: str = sqlmodel.Field(
        default="[]", sa_column_kwargs={"server_default": "[]"})


class DBPhotoUpgradeAsset(sqlmodel.SQLModel, table=True):
    """One photo of a scan's album, with its fingerprints (issue #33, D8).

    The scan's fingerprint jobs keep their progress here (``fingerprinted``),
    and the "Choose another" chooser reads the fingerprinted rows.
    ``width``/``height`` are the fingerprinted thumbnail's upright size (the
    aspect gate); ``original_width``/``original_height`` the original's, from
    EXIF, as stored.
    ``ahash``/``dhash`` are 64-bit hashes as 16 hex characters, since SQLite
    integers are signed.
    """

    __tablename__ = "photoupgradeasset"
    __table_args__ = (
        Index("ix_photoupgradeasset_scan_local_date", "scan_id", "local_date"),
        Index("ix_photoupgradeasset_scan_fingerprinted", "scan_id", "fingerprinted"),
    )

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    scan_id: int = sqlmodel.Field(foreign_key="photoupgradescan.id", index=True)
    asset_id: str                                # Immich asset id
    local_date: str                              # "YYYY-MM-DD", local capture day
    lat: Optional[float] = sqlmodel.Field(default=None)
    lon: Optional[float] = sqlmodel.Field(default=None)
    mime: Optional[str] = sqlmodel.Field(default=None)
    file_bytes: Optional[int] = sqlmodel.Field(default=None)
    width: Optional[int] = sqlmodel.Field(default=None)
    height: Optional[int] = sqlmodel.Field(default=None)
    ahash: Optional[str] = sqlmodel.Field(default=None)
    dhash: Optional[str] = sqlmodel.Field(default=None)
    fingerprinted: bool = sqlmodel.Field(default=False)
    fetch_failed: bool = sqlmodel.Field(default=False)
    # The original's size from Immich's EXIF, as stored (not turned upright),
    # or None. ``width``/``height`` above are the fingerprinted thumbnail's.
    original_width: Optional[int] = sqlmodel.Field(default=None)
    original_height: Optional[int] = sqlmodel.Field(default=None)


class DBPhotoUpgradeSuggestion(sqlmodel.SQLModel, table=True):
    """One trip photo of a scan and the album photo proposed for it (issue #33, D8).

    ``artifact_kind``/``artifact_id`` name the memory or journal entry holding
    ``photo_uuid``, and ``position`` is its place in that photo list, so the
    review lists photos in trip order. ``state`` is one of ``proposed |
    no_match | already_original | rejected | applying | applied | failed |
    stale``; ``error_code`` says why a ``failed`` row failed.
    """

    __tablename__ = "photoupgradesuggestion"
    __table_args__ = (
        Index("ix_photoupgradesuggestion_scan_state", "scan_id", "state"),
        Index("ix_photoupgradesuggestion_scan_order",
              "scan_id", "date", "artifact_kind", "artifact_id", "position"),
    )

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    scan_id: int = sqlmodel.Field(foreign_key="photoupgradescan.id", index=True)
    artifact_kind: str                           # memory | journal
    artifact_id: int
    photo_uuid: str
    position: int
    date: str                                    # "YYYY-MM-DD"
    state: str = sqlmodel.Field(default="proposed")
    confidence: Optional[str] = sqlmodel.Field(default=None)  # high | low
    selected: bool = sqlmodel.Field(default=False)
    asset_id: Optional[str] = sqlmodel.Field(default=None)
    score: Optional[int] = sqlmodel.Field(default=None)
    # The person chose ``asset_id`` ("Choose another") rather than the matcher
    # proposing it; never set back (#657, D2).
    chosen: bool = sqlmodel.Field(
        default=False, sa_column_kwargs={"server_default": false()})
    # ``selected`` is the person's own call, not the matcher's default (#657, D2).
    selected_by_person: bool = sqlmodel.Field(
        default=False, sa_column_kwargs={"server_default": false()})
    alternatives_json: str = sqlmodel.Field(default="[]")
    asset_bytes: Optional[int] = sqlmodel.Field(default=None)
    asset_width: Optional[int] = sqlmodel.Field(default=None)
    asset_height: Optional[int] = sqlmodel.Field(default=None)
    asset_mime: Optional[str] = sqlmodel.Field(default=None)
    current_bytes: Optional[int] = sqlmodel.Field(default=None)
    current_width: Optional[int] = sqlmodel.Field(default=None)
    current_height: Optional[int] = sqlmodel.Field(default=None)
    error_code: Optional[str] = sqlmodel.Field(default=None)
    applied_uuid: Optional[str] = sqlmodel.Field(default=None)


def delete_photo_upgrade_scans(sess: sqlmodel.Session, *where) -> int:
    """Delete the photo-upgrade scans matching *where*, with their album
    photos and suggestions (issue #33, D8). Returns how many scans went.

    The only way to delete scans: foreign keys are not enforced on SQLite, so
    a delete of the scan rows alone would leave their rows behind unseen.
    *where* are SQL conditions on :class:`DBPhotoUpgradeScan`, evaluated in
    each DELETE itself, never read beforehand. Does not commit.
    """
    if not where:
        raise ValueError("delete_photo_upgrade_scans needs at least one condition")
    # Children first, each by a subquery on the conditions: the first DELETE
    # takes SQLite's write lock, so all three see the same scans until commit.
    scan_ids = sqlmodel.select(DBPhotoUpgradeScan.id).where(*where)
    sess.execute(delete(DBPhotoUpgradeAsset)
                 .where(DBPhotoUpgradeAsset.scan_id.in_(scan_ids)))
    sess.execute(delete(DBPhotoUpgradeSuggestion)
                 .where(DBPhotoUpgradeSuggestion.scan_id.in_(scan_ids)))
    return sess.execute(delete(DBPhotoUpgradeScan).where(*where)).rowcount


class DBShareVisit(sqlmodel.SQLModel, table=True):
    """One visitor record for a shared-project link.

    Keyed on (project_id, token_type, anonymous_id) for anonymous visitors and
    (project_id, token_type, user_info_id) for registered ones.  Re-visiting
    updates last_seen_at rather than creating a new row.
    """

    __tablename__ = "sharevisit"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    token_type: str                          # "full" | "no_memories"
    visitor_type: str                        # "anonymous" | "registered"
    # Set for anonymous visitors (localStorage UUID from the client)
    anonymous_id: Optional[str] = sqlmodel.Field(default=None, index=True)
    # Set for registered visitors
    user_info_id: Optional[int] = sqlmodel.Field(
        default=None, foreign_key="userinfo.id"
    )
    first_seen_at: float = sqlmodel.Field(default_factory=time.time)
    last_seen_at: float = sqlmodel.Field(default_factory=time.time)


class DBMemoryComment(sqlmodel.SQLModel, table=True):
    """A comment on a memory — posted by an authenticated user."""

    __tablename__ = "memory_comment"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    memory_id: int = sqlmodel.Field(foreign_key="memory.id", index=True)
    parent_comment_id: Optional[int] = sqlmodel.Field(
        default=None, foreign_key="memory_comment.id"
    )
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id")
    commenter_name: str = sqlmodel.Field(default="")  # snapshot of display_name at post time
    text: str = sqlmodel.Field(default="")
    created_at: str = sqlmodel.Field(default="")  # ISO-8601 UTC


class DBMemoryLike(sqlmodel.SQLModel, table=True):
    """A like on a memory — posted by an authenticated user."""

    __tablename__ = "memory_like"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    memory_id: int = sqlmodel.Field(foreign_key="memory.id", index=True)
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id")
    liker_name: str = sqlmodel.Field(default="")  # snapshot of display_name at like time
    created_at: str = sqlmodel.Field(default="")  # ISO-8601 UTC


class DBMemoryTranslation(sqlmodel.SQLModel, table=True):
    """A cached translation of a memory's name and description."""

    __tablename__ = "memory_translation"
    __table_args__ = (UniqueConstraint("memory_id", "lang_code"),)

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    memory_id: int = sqlmodel.Field(foreign_key="memory.id", index=True)
    lang_code: str  # ISO 639-1, e.g. "fr", "de", "pt"
    name: Optional[str] = sqlmodel.Field(default=None)
    description: Optional[str] = sqlmodel.Field(default=None)
    created_at: str = sqlmodel.Field(default="")  # ISO-8601 UTC


class DBShareMemoryContent(sqlmodel.SQLModel, table=True):
    """A memory's name/description re-encrypted under a per-share content key
    (issue #28), so an anonymous share-link holder can decrypt it client-side
    without the owner's CMK. The share key itself is never sent to or stored
    by the server — it lives only in the share URL fragment (`#key=...`).

    1:1 lifecycle with the project's "full" share token: rows are upserted by
    the owner-triggered share-content generation flow and deleted wholesale
    when that token is revoked (see revoke_share_link in api/project_shares.py).
    """

    __tablename__ = "share_memory_content"
    __table_args__ = (UniqueConstraint("memory_id", "token_type"),)

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    memory_id: int = sqlmodel.Field(foreign_key="memory.id", index=True)
    # "full" — the no-memories share variant never carries memory content by
    # definition, so it has no use for this table.
    token_type: str = sqlmodel.Field(default="full")
    name_ciphertext: Optional[str] = sqlmodel.Field(default=None)
    description_ciphertext: Optional[str] = sqlmodel.Field(default=None)
    created_at: str = sqlmodel.Field(default="")  # ISO-8601 UTC


class DBPhotoFetch(sqlmodel.SQLModel, table=True):
    """A memory photo fetched from a URL in the background that is still
    running (``queued``), that a plan left out (``left_out``), or that was
    left out and is being fetched again (``retrying``) (#716, Decision 3,
    review U2R1-1). Nothing else: a first fetch that stores its photo, finds
    it a duplicate or fails for any other reason deletes its row; a retry
    that fails is left out again. The statuses are described in
    ``src/utils/photo_fetches.py``.

    One row per (memory, URL without its query string and fragment): posting
    the URL again replaces the row (delete + insert). ``account_id`` is whose
    storage the photo would use, the trip owner's. ``bytes`` is the size of a
    photo left out for storage; NULL when only the route itself refused it.
    ``created_at`` is when the row took its status.
    """

    __tablename__ = "photo_fetch"
    __table_args__ = (
        UniqueConstraint("memory_id", "url_hash",
                         name="uq_photo_fetch_memory_id_url_hash"),
        # AUTOINCREMENT: a replaced row's id must never be handed to the next
        # one, or the task that was given it would finish the new row (#716
        # R3-1). Mirrors migration d2a7c4e9b815. No effect on Postgres.
        {"sqlite_autoincrement": True},
    )

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    project_id: int = sqlmodel.Field(foreign_key="project.id", index=True)
    memory_id: int = sqlmodel.Field(foreign_key="memory.id")
    account_id: int = sqlmodel.Field(foreign_key="userinfo.id")
    # SHA-256 hex of the URL without its query string and fragment.
    url_hash: str
    status: str  # queued | left_out | retrying
    bytes: Optional[int] = sqlmodel.Field(default=None)
    created_at: float = sqlmodel.Field(default_factory=time.time)


class DBStravaCache(sqlmodel.SQLModel, table=True):
    """Per-user cache of the raw Strava activity list.

    One row per user; the entire list is replaced on every refresh.
    """

    __tablename__ = "stravacache"

    user_info_id: int = sqlmodel.Field(
        primary_key=True, foreign_key="userinfo.id"
    )
    fetched_at: float = sqlmodel.Field(default=0.0)   # Unix timestamp
    activities_json: str = sqlmodel.Field(default="[]")  # raw Strava JSON array


# ---------------------------------------------------------------------------
# E2EE key material (issue #26)
# ---------------------------------------------------------------------------
# The server stores only opaque ciphertext and wrapped keys; it never holds the
# Content Master Key (CMK) in the clear and performs no crypto. See spike/.


class DBDeviceKey(sqlmodel.SQLModel, table=True):
    """A user's per-device X25519 public key and the CMK wrapped to it.

    A new device registers its public key with approved=False; an already-trusted
    device "approves" it by wrapping the CMK to this public key (filling
    wrapped_cmk + ephemeral_public_key and setting approved=True). Basis for the
    passwordless cross-device approval flow.
    """

    __tablename__ = "device_key"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id", index=True)
    public_key: str = sqlmodel.Field()           # base64 X25519 device public key
    label: str = sqlmodel.Field(default="")      # e.g. "Chrome on Windows"
    approved: bool = sqlmodel.Field(default=False)
    # CMK wrapped to this device's public key; NULL until approved.
    wrapped_cmk: Optional[str] = sqlmodel.Field(default=None)      # base64 AEAD blob
    ephemeral_public_key: Optional[str] = sqlmodel.Field(default=None)  # base64 X25519
    created_at: float = sqlmodel.Field(default_factory=time.time)


class DBRecoveryWrap(sqlmodel.SQLModel, table=True):
    """The CMK wrapped under a user-chosen recovery method (issue #26).

    method="recovery_key" → wrapped under a high-entropy CSPRNG key (Option A).
    method="qna"          → wrapped under an Argon2id key derived from normalized
                            security-question answers (Option B, weaker).
    """

    __tablename__ = "recovery_wrap"

    id: Optional[int] = sqlmodel.Field(default=None, primary_key=True)
    user_info_id: int = sqlmodel.Field(foreign_key="userinfo.id", index=True)
    method: str = sqlmodel.Field()               # "recovery_key" | "qna"
    wrapped_cmk: str = sqlmodel.Field()          # base64 AEAD blob
    salt: str = sqlmodel.Field()                 # base64 KDF/HKDF salt
    # Argon2id params (memory/iterations/parallelism) for method="qna"; NULL otherwise.
    kdf_params_json: Optional[str] = sqlmodel.Field(default=None)
    version: int = sqlmodel.Field(default=1)
    created_at: float = sqlmodel.Field(default_factory=time.time)
    # False while a method="recovery_key" wrap's one-time key has not been
    # confirmed as saved; the user can then replace it (Decision 16). Every
    # other method is typed by the user and stored confirmed.
    confirmed: bool = sqlmodel.Field(default=True)
