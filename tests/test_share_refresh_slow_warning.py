"""Guard for review entry U2R1-1 (#735): a slow inline share-tile refresh warns.

Without a broker the refresh runs inside the job, ahead of the cache warm calls,
and can wait on the token's tile lock. When it takes more than 5 s one warning
names the trip and the seconds. Never a share token, which is the link itself.
"""
from __future__ import annotations

import logging

import pytest

import api.project_shared as ps

_TOKEN = "tok-secret-123"


class _Clock:
    """A monotonic clock that reads 0.0 then *elapsed* (no real sleeping)."""

    def __init__(self, elapsed: float):
        self._values = iter([0.0, elapsed])

    def monotonic(self) -> float:
        return next(self._values)


def _warnings(caplog):
    return [r for r in caplog.records
            if r.levelno == logging.WARNING and r.name == ps.__name__]


def test_slow_refresh_logs_one_warning(monkeypatch, caplog):
    monkeypatch.setattr(ps, "_refresh_share_tiles_once", lambda pid: None)
    monkeypatch.setattr(ps, "time", _Clock(6.0))

    with caplog.at_level(logging.WARNING, logger=ps.__name__):
        ps._refresh_share_tiles(42)

    warnings = _warnings(caplog)
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "42" in message
    assert "6.0" in message
    assert _TOKEN not in message


def test_fast_refresh_logs_nothing(monkeypatch, caplog):
    monkeypatch.setattr(ps, "_refresh_share_tiles_once", lambda pid: None)
    monkeypatch.setattr(ps, "time", _Clock(1.0))

    with caplog.at_level(logging.WARNING, logger=ps.__name__):
        ps._refresh_share_tiles(42)

    assert _warnings(caplog) == []


def test_slow_failing_refresh_warns_and_still_raises(monkeypatch, caplog):
    def boom(pid):
        raise RuntimeError("render failed")

    monkeypatch.setattr(ps, "_refresh_share_tiles_once", boom)
    monkeypatch.setattr(ps, "time", _Clock(6.0))

    with caplog.at_level(logging.WARNING, logger=ps.__name__):
        with pytest.raises(RuntimeError, match="render failed"):
            ps._refresh_share_tiles(42)

    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "42" in warnings[0].getMessage()
