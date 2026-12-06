"""Where a video job's files live (docs/plans/TRIP_VIDEO_PLAN.md, Convention 1).

Everything a job writes sits in ``data/users/<uid>/videos/<job_id>/``: the
rendered ``video.mp4`` and, for an encrypted trip whose owner consented, the
transient ``geometry.json`` of decrypted activity lines (D2) and
``bounds.json``, the box of the encrypted activities a whole-trip framing
needs (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md D7). Keeping them all under
the user's directory means account deletion's single ``rmtree`` removes them
(D6); the billing storage reconcile skips ``videos/`` (D13).

The two consent files share one lifetime: every function here that deletes
or sweeps ``geometry.json`` covers ``bounds.json`` too.

No other module builds these paths by hand. ``_DATA_DIR`` is read on every
call so tests can point it at a temporary directory.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, Optional

from src.video.options import TripBounds

_DATA_DIR = Path(__file__).resolve().parents[2] / "data"

GEOMETRY_FILE = "geometry.json"
BOUNDS_FILE = "bounds.json"
RESULT_FILE = "video.mp4"
#: The files that hold consent data, deleted on every terminal path.
CONSENT_FILES = (GEOMETRY_FILE, BOUNDS_FILE)


def videos_root(user_info_id: int) -> Path:
    return _DATA_DIR / "users" / str(user_info_id) / "videos"


def video_dir(user_info_id: int, job_id: int) -> Path:
    return videos_root(user_info_id) / str(job_id)


def geometry_path(user_info_id: int, job_id: int) -> Path:
    return video_dir(user_info_id, job_id) / GEOMETRY_FILE


def bounds_path(user_info_id: int, job_id: int) -> Path:
    return video_dir(user_info_id, job_id) / BOUNDS_FILE


def result_path(user_info_id: int, job_id: int) -> Path:
    return video_dir(user_info_id, job_id) / RESULT_FILE


def _write_private(path: Path, data: Any) -> Path:
    """Write *data* as JSON to *path*, readable by the server user only.

    The file is created with mode 0600 from the start rather than chmod-ed
    after, so there is no moment at which it is readable by others.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return path


def write_job_geometry(user_info_id: int, job_id: int, geometry: Dict[int, str]) -> Path:
    """Write the consent geometry for one job, mode 0600."""
    return _write_private(geometry_path(user_info_id, job_id),
                          {str(k): v for k, v in geometry.items()})


def read_job_geometry(user_info_id: int, job_id: int) -> Optional[Dict[int, str]]:
    """The job's consent geometry, or None when it has none."""
    path = geometry_path(user_info_id, job_id)
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return None
    return {int(k): v for k, v in raw.items()}


def write_job_bounds(user_info_id: int, job_id: int, bounds: TripBounds) -> Path:
    """Write the job's trip bounds, mode 0600, like its geometry."""
    return _write_private(bounds_path(user_info_id, job_id), asdict(bounds))


def read_job_bounds(user_info_id: int, job_id: int) -> Optional[TripBounds]:
    """The job's trip bounds, checked again by :meth:`TripBounds.parse`, or
    None when it has none."""
    path = bounds_path(user_info_id, job_id)
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return None
    return TripBounds.parse(raw)


def delete_job_geometry(job_id: int) -> None:
    """Remove *job_id*'s consent files, ``geometry.json`` and ``bounds.json``,
    wherever they are. Idempotent.

    Found by job id alone, without the job row, so every terminal path can
    call it — including one where the row is gone or unreadable.
    """
    for name in CONSENT_FILES:
        for path in (_DATA_DIR / "users").glob(f"*/videos/{int(job_id)}/{name}"):
            path.unlink(missing_ok=True)


def delete_job_files(user_info_id: int, job_id: int) -> None:
    """Remove the job's whole directory: the MP4, a partial one, and the
    consent files. Idempotent."""
    shutil.rmtree(video_dir(user_info_id, job_id), ignore_errors=True)


def stray_geometry_files():
    """``(job_id, path)`` for every consent file on disk, ``geometry.json``
    and ``bounds.json``, for the sweep."""
    for name in CONSENT_FILES:
        for path in (_DATA_DIR / "users").glob(f"*/videos/*/{name}"):
            try:
                yield int(path.parent.name), path
            except ValueError:
                continue
