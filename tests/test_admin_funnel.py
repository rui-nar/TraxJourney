"""The admin funnel: cohorts, the frozen table, the route (#715, unit U1).

docs/plans/ADMIN_FUNNEL_PLAN.md, Decisions 1-6. Most tests drive
``src.admin.funnel`` with a fixed clock; the route tests check the gate, the
validation and the shape U2 reads.
"""
from __future__ import annotations

import datetime
import itertools
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlmodel import Session, SQLModel, create_engine, select

import models.db as db_module
import src.admin.funnel as funnel
from api.admin import router as admin_router
from api.deps import get_current_user
from models.admin_db import FunnelCohort
from models.billing import PlanGrant, StoreSubscription, Subscription
from models.project_db import DBPosterJob, DBProject, DBVideoJob
from models.user import UserInfo

_DAY = 24 * 3600
_WINDOW = funnel.FUNNEL_WINDOW_DAYS * _DAY

#: A Monday, and the week it starts.
W0 = datetime.date(2026, 10, 5)
W0_AT = datetime.datetime(2026, 10, 5, tzinfo=datetime.timezone.utc).timestamp()
_GRACE = funnel.FUNNEL_GRACE_DAYS * _DAY
#: When W0 closes: a day of grace after its last possible account's window.
W0_CLOSES = W0_AT + 7 * _DAY + _WINDOW + _GRACE
#: A clock at which W0 is closed and not yet late.
NOW = W0_CLOSES + 3600
#: The sign-up time of the accounts seeded in W0 (a Tuesday).
T = W0_AT + _DAY

_n = itertools.count(1)


@pytest.fixture
def engine(monkeypatch, tmp_path):
    test_engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}",
                                connect_args={"check_same_thread": False})
    monkeypatch.setattr(db_module, "engine", test_engine)
    SQLModel.metadata.create_all(test_engine)
    yield test_engine
    test_engine.dispose()


def _user(engine, created_at, *, is_admin=False) -> int:
    with Session(engine) as sess:
        n = next(_n)
        ui = UserInfo(display_name=f"u{n}", email=f"u{n}@x.io",
                      created_at=created_at, is_admin=is_admin)
        sess.add(ui)
        sess.commit()
        return ui.id


def _project(engine, uid, created_at) -> int:
    with Session(engine) as sess:
        p = DBProject(user_info_id=uid, name=f"trip-{next(_n)}", created_at=created_at)
        sess.add(p)
        sess.commit()
        return p.id


def _poster(engine, uid, created_at, status="done") -> int:
    pid = _project(engine, uid, 0.0)
    with Session(engine) as sess:
        j = DBPosterJob(project_id=pid, user_info_id=uid, status=status,
                        created_at=created_at)
        sess.add(j)
        sess.commit()
        return j.id


def _video(engine, uid, created_at, *, kind="video", status="done"):
    pid = _project(engine, uid, 0.0)
    with Session(engine) as sess:
        sess.add(DBVideoJob(project_id=pid, user_info_id=uid, kind=kind,
                            status=status, created_at=created_at))
        sess.commit()


def _sub(engine, uid, created_at, *, status="active", environment=""):
    with Session(engine) as sess:
        sess.add(StoreSubscription(
            user_info_id=uid, store="stripe", external_id=f"sub_{next(_n)}",
            plan="tier_1", status=status, environment=environment,
            created_at=created_at))
        sess.commit()


def _compute(engine, week=W0, now=NOW) -> dict:
    with Session(engine) as sess:
        return funnel.compute(sess, week, now)


def _freeze(engine, now=NOW) -> int:
    with Session(engine) as sess:
        return funnel.freeze_closed(sess, now)


def _report(engine, weeks, now=NOW) -> dict[str, dict]:
    with Session(engine) as sess:
        return {c["week_start"]: c for c in funnel.report(sess, weeks, now)}


def _weeks_back(now, week) -> int:
    """How many weeks the report must cover to include ``week``."""
    return (funnel.week_start(now) - week).days // 7 + 1


# ── Weeks ─────────────────────────────────────────────────────────────────────

def test_week_start_is_monday_utc():
    assert W0.weekday() == 0
    assert funnel.week_start(W0_AT) == W0
    assert funnel.week_start(W0_AT + 7 * _DAY - 1) == W0
    assert funnel.week_start(W0_AT - 1) == W0 - datetime.timedelta(days=7)


def test_is_closed_a_day_after_the_last_window_has_ended():
    week_end = W0_AT + 7 * _DAY
    assert funnel.FUNNEL_GRACE_DAYS == 1
    assert not funnel.is_closed(W0, week_end + 21 * _DAY)
    assert not funnel.is_closed(W0, week_end + 22 * _DAY - 1)
    assert funnel.is_closed(W0, week_end + 22 * _DAY)


def test_a_week_exactly_21_days_after_its_end_is_pending_and_not_frozen(engine):
    now = W0_AT + 7 * _DAY + 21 * _DAY
    _user(engine, T)
    row = _report(engine, _weeks_back(now, W0), now)[W0.isoformat()]
    assert row["pending"] is True and row["late"] is False
    assert row["first_trip_rate"] is None
    assert _freeze(engine, now) == 0
    later = now + _DAY
    assert _report(engine, _weeks_back(later, W0), later)[W0.isoformat()]["pending"] is False
    assert _freeze(engine, later) == 1


# ── Each step, and its window ─────────────────────────────────────────────────

def _seed_step(engine, uid, step, at):
    if step == "first_trip":
        _project(engine, uid, at)
    elif step == "exported_poster":
        _poster(engine, uid, at)
    elif step == "exported_video":
        _video(engine, uid, at)
    elif step == "paid":
        _sub(engine, uid, at)


_STEPS = ["first_trip", "exported_poster", "exported_video", "paid"]


@pytest.mark.parametrize("step", _STEPS)
@pytest.mark.parametrize("at,counted", [
    (T, True),                 # the first second of the window
    (T + _WINDOW - 1, True),   # the last second of the window
    (T - 1, False),            # one second before
    (T + _WINDOW, False),      # one second after
])
def test_a_step_counts_only_inside_the_accounts_window(engine, step, at, counted):
    uid = _user(engine, T)
    _seed_step(engine, uid, step, at)
    counts = _compute(engine)
    key = step.split("_")[0] if step.startswith("exported") else step
    assert counts["signed_up"] == 1
    assert counts[key] == (1 if counted else 0)
    assert sum(counts.values()) == 1 + (1 if counted else 0)


def test_each_account_is_counted_once_per_step(engine):
    uid = _user(engine, T)
    _project(engine, uid, T + 1)
    _project(engine, uid, T + 2)
    _poster(engine, uid, T + 3)
    _video(engine, uid, T + 4)
    _sub(engine, uid, T + 5)
    _sub(engine, uid, T + 6, status="canceled")
    assert _compute(engine) == {"signed_up": 1, "first_trip": 1, "exported": 1, "paid": 1}


def test_what_does_not_count(engine):
    other = _user(engine, T - 30 * _DAY)  # in another week
    # A trip owned by someone else, inside this account's window.
    _user(engine, T)
    _project(engine, other, T + _DAY)
    # A preview, a failed poster, a failed video.
    _video(engine, _user(engine, T), T + _DAY, kind="preview", status="done")
    _poster(engine, _user(engine, T), T + _DAY, status="failed")
    _video(engine, _user(engine, T), T + _DAY, status="failed")
    # A sandbox subscription, an incomplete one, a trialing one.
    _sub(engine, _user(engine, T), T + _DAY, environment="sandbox")
    _sub(engine, _user(engine, T), T + _DAY, status="incomplete")
    _sub(engine, _user(engine, T), T + _DAY, status="incomplete_expired")
    _sub(engine, _user(engine, T), T + _DAY, status="trialing")
    _sub(engine, _user(engine, T), T + _DAY, status="none")
    # An operator-granted plan, and the trial.
    comped = _user(engine, T)
    trial = _user(engine, T)
    with Session(engine) as sess:
        sess.add(Subscription(user_info_id=comped, admin_override_plan="tier_2"))
        sess.add(PlanGrant(user_info_id=trial, plan="tier_2", source="trial",
                           starts_at=T, ends_at=T + 14 * _DAY))
        sess.commit()
    assert _compute(engine) == {"signed_up": 11, "first_trip": 0, "exported": 0, "paid": 0}


def test_an_expired_video_and_a_canceled_subscription_count(engine):
    _video(engine, _user(engine, T), T + _DAY, status="expired")
    _sub(engine, _user(engine, T), T + _DAY, status="canceled")
    _sub(engine, _user(engine, T), T + _DAY, status="past_due",
         environment="production")
    assert _compute(engine) == {"signed_up": 3, "first_trip": 0, "exported": 1, "paid": 2}


def test_admins_and_accounts_with_no_sign_up_time_are_in_no_cohort(engine):
    admin = _user(engine, T, is_admin=True)
    _project(engine, admin, T + 1)
    for created_at in (0.0, -3600.0):
        uid = _user(engine, created_at)
        _project(engine, uid, created_at + 1)
    assert _compute(engine) == {"signed_up": 0, "first_trip": 0, "exported": 0, "paid": 0}

    assert _freeze(engine) == 0
    with Session(engine) as sess:
        frozen = sess.exec(select(FunnelCohort)).all()
    assert [r for r in frozen if r.week_start.year <= 1970] == []
    assert frozen == []


def test_a_trip_deleted_before_the_freeze_is_not_counted(engine):
    uid = _user(engine, T)
    pid = _project(engine, uid, T + _DAY)
    with Session(engine) as sess:
        sess.execute(delete(DBProject).where(DBProject.id == pid))
        sess.commit()
    assert _freeze(engine) == 1
    assert _report(engine, _weeks_back(NOW, W0))[W0.isoformat()]["first_trip"] == 0


# ── The report ────────────────────────────────────────────────────────────────

def test_weeks_returns_exactly_the_last_calendar_weeks_empty_included(engine):
    report = list(_report(engine, 3).values())
    current = funnel.week_start(NOW)
    assert [c["week_start"] for c in report] == [
        (current - datetime.timedelta(weeks=i)).isoformat() for i in range(3)]
    assert all(c["signed_up"] == 0 for c in report)


def test_a_week_inside_its_window_is_pending_with_no_rates(engine):
    now = T + 10 * _DAY
    uid = _user(engine, T)
    _project(engine, uid, T + _DAY)
    row = _report(engine, _weeks_back(now, W0), now)[W0.isoformat()]
    assert row["pending"] is True and row["late"] is False
    assert (row["signed_up"], row["first_trip"]) == (1, 1)
    assert row["first_trip_rate"] is None
    assert row["exported_rate"] is None and row["paid_rate"] is None


def test_a_closed_week_has_rates(engine):
    a = _user(engine, T)
    _user(engine, T)
    _project(engine, a, T + _DAY)
    _sub(engine, a, T + 2 * _DAY)
    row = _report(engine, _weeks_back(NOW, W0))[W0.isoformat()]
    assert row["pending"] is False and row["late"] is False
    assert row["first_trip_rate"] == 0.5
    assert row["exported_rate"] == 0.0
    assert row["paid_rate"] == 0.5


def test_a_closed_week_with_no_sign_ups_has_no_rates_and_is_not_frozen(engine):
    assert _freeze(engine) == 0
    row = _report(engine, _weeks_back(NOW, W0))[W0.isoformat()]
    assert row["pending"] is False and row["late"] is False
    assert row["signed_up"] == 0
    assert row["first_trip_rate"] is None
    assert row["exported_rate"] is None and row["paid_rate"] is None


def test_a_closed_week_left_unfrozen_for_more_than_a_day_is_late(engine):
    _user(engine, T)
    empty = W0 - datetime.timedelta(weeks=1)
    on_time = W0_CLOSES + _DAY
    assert _report(engine, _weeks_back(on_time, W0), on_time)[W0.isoformat()]["late"] is False
    now = W0_CLOSES + _DAY + 1
    report = _report(engine, _weeks_back(now, empty), now)
    assert report[W0.isoformat()]["late"] is True
    assert report[empty.isoformat()]["late"] is False


# ── Freezing ──────────────────────────────────────────────────────────────────

def test_a_frozen_week_does_not_move(engine):
    gone = _user(engine, T)
    stays = _user(engine, T)
    _project(engine, gone, T + _DAY)
    poster = _poster(engine, stays, T + _DAY)
    _sub(engine, gone, T + _DAY)
    weeks = _weeks_back(NOW, W0)
    before = _report(engine, weeks)[W0.isoformat()]
    assert (before["signed_up"], before["first_trip"], before["exported"],
            before["paid"]) == (2, 1, 1, 1)

    assert _freeze(engine) == 1
    with Session(engine) as sess:
        sess.execute(delete(DBPosterJob).where(DBPosterJob.id == poster))
        sess.execute(delete(StoreSubscription).where(StoreSubscription.user_info_id == gone))
        sess.execute(delete(DBProject).where(DBProject.user_info_id == gone))
        sess.execute(delete(UserInfo).where(UserInfo.id == gone))
        sess.commit()

    assert _report(engine, weeks)[W0.isoformat()] == before


def test_a_week_frozen_more_than_a_day_after_closing_is_late(engine):
    _user(engine, T)
    now = W0_CLOSES + _DAY + 1
    assert _freeze(engine, now) == 1
    with Session(engine) as sess:
        assert sess.exec(select(FunnelCohort)).one().late is True
    assert _report(engine, _weeks_back(now, W0), now)[W0.isoformat()]["late"] is True


def test_a_week_frozen_within_a_day_of_closing_is_not_late(engine):
    _user(engine, T)
    assert _freeze(engine, W0_CLOSES + _DAY) == 1
    with Session(engine) as sess:
        row = sess.exec(select(FunnelCohort)).one()
    assert (row.week_start, row.late, row.window_days, row.signed_up) == \
        (W0, False, funnel.FUNNEL_WINDOW_DAYS, 1)


def test_only_closed_weeks_are_frozen(engine):
    _user(engine, T)
    assert _freeze(engine, W0_CLOSES - 1) == 0
    assert _freeze(engine, W0_CLOSES) == 1


#: The last account the week can hold, and when its window ends.
_T_LAST = W0_AT + 7 * _DAY - 60
_T_LAST_WINDOW_END = _T_LAST + _WINDOW
#: Week end + the window: without the grace the week would close here.
_NO_GRACE_CLOSE = W0_AT + 7 * _DAY + _WINDOW


def test_a_video_finished_during_the_grace_is_counted(engine):
    """Requested in the last hour of the window, still running when it ends,
    done before the freeze: counted in the frozen row."""
    uid = _user(engine, _T_LAST)
    pid = _project(engine, uid, 0.0)
    with Session(engine) as sess:
        job = DBVideoJob(project_id=pid, user_info_id=uid, kind="video",
                         status="running", created_at=_T_LAST_WINDOW_END - 1800)
        sess.add(job)
        sess.commit()
        job_id = job.id
    at_window_end = _report(engine, _weeks_back(_T_LAST_WINDOW_END, W0),
                            _T_LAST_WINDOW_END)[W0.isoformat()]
    assert at_window_end["pending"] is True and at_window_end["exported"] == 0
    assert _freeze(engine, _NO_GRACE_CLOSE) == 0

    with Session(engine) as sess:
        sess.get(DBVideoJob, job_id).status = "done"
        sess.commit()
    assert _freeze(engine, W0_CLOSES) == 1
    with Session(engine) as sess:
        assert sess.exec(select(FunnelCohort)).one().exported == 1


def test_a_subscription_paid_during_the_grace_is_counted(engine):
    """First seen inside the window as incomplete, active at the freeze."""
    uid = _user(engine, _T_LAST)
    _sub(engine, uid, _T_LAST_WINDOW_END - 1800, status="incomplete")
    assert _freeze(engine, _NO_GRACE_CLOSE) == 0

    with Session(engine) as sess:
        row = sess.exec(select(StoreSubscription)).one()
        row.status = "active"
        sess.add(row)
        sess.commit()
    assert _freeze(engine, W0_CLOSES) == 1
    with Session(engine) as sess:
        assert sess.exec(select(FunnelCohort)).one().paid == 1


def test_freezing_twice_inserts_once(engine):
    _user(engine, T)
    assert _freeze(engine) == 1
    assert _freeze(engine) == 0
    with Session(engine) as sess:
        assert len(sess.exec(select(FunnelCohort)).all()) == 1


def test_a_week_another_worker_froze_first_is_left_alone(engine, monkeypatch):
    """The second insert of a week fails on the unique week_start; the job
    treats that as done."""
    _user(engine, T)
    assert _freeze(engine) == 1
    monkeypatch.setattr(funnel, "_frozen", lambda sess, weeks=None: {})
    assert _freeze(engine, NOW + 3600) == 0
    with Session(engine) as sess:
        rows = sess.exec(select(FunnelCohort)).all()
    assert [(r.week_start, r.frozen_at) for r in rows] == [(W0, NOW)]


def test_the_job_never_raises(monkeypatch):
    def _boom(*_a, **_kw):
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(funnel, "get_session", _boom)
    assert funnel.freeze_job() == 0


# ── The route ─────────────────────────────────────────────────────────────────

def _client(engine, *, is_admin=True) -> TestClient:
    uid = _user(engine, time.time(), is_admin=is_admin)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": str(uid), "email": "a@x.io", "auth_provider": "local"}
    app.include_router(admin_router)
    return TestClient(app)


def test_route_shape(engine):
    signed_up_at = time.time() - 60
    _user(engine, signed_up_at)
    body = _client(engine).get("/api/admin/funnel?weeks=3").json()
    assert body["window_days"] == funnel.FUNNEL_WINDOW_DAYS
    cohorts = body["cohorts"]
    assert len(cohorts) == 3
    assert set(cohorts[0]) == {
        "week_start", "signed_up", "first_trip", "exported", "paid", "pending",
        "late", "first_trip_rate", "exported_rate", "paid_rate"}
    assert cohorts[0]["week_start"] == funnel.week_start(time.time()).isoformat()
    # The admin calling is not counted; the account signed up a minute ago is.
    row = {c["week_start"]: c for c in cohorts}[
        funnel.week_start(signed_up_at).isoformat()]
    assert row["signed_up"] == 1
    assert row["pending"] is True and row["first_trip_rate"] is None
    assert sum(c["signed_up"] for c in cohorts) == 1


def test_route_defaults_to_twelve_weeks(engine):
    assert len(_client(engine).get("/api/admin/funnel").json()["cohorts"]) == 12


@pytest.mark.parametrize("weeks", [0, 53, -1])
def test_route_refuses_weeks_out_of_range(engine, weeks):
    assert _client(engine).get(f"/api/admin/funnel?weeks={weeks}").status_code == 422


def test_route_allows_one_to_fifty_two(engine):
    client = _client(engine)
    assert len(client.get("/api/admin/funnel?weeks=1").json()["cohorts"]) == 1
    assert len(client.get("/api/admin/funnel?weeks=52").json()["cohorts"]) == 52


def test_route_refuses_a_non_admin(engine):
    assert _client(engine, is_admin=False).get("/api/admin/funnel").status_code == 403


# ── Migration ─────────────────────────────────────────────────────────────────

def test_migration_upgrade_downgrade_upgrade(tmp_path, monkeypatch):
    db_path = tmp_path / "funnel.db"
    url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)

    def tables():
        with closing(sqlite3.connect(db_path)) as conn:
            return {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}

    command.upgrade(cfg, "d3f7b2a9c541")
    assert "funnel_cohort" in tables()
    command.downgrade(cfg, "c8e1a4d7f2b6")
    assert "funnel_cohort" not in tables()
    command.upgrade(cfg, "head")
    assert "funnel_cohort" in tables()
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("INSERT INTO funnel_cohort (week_start, window_days, signed_up, "
                     "first_trip, exported, paid, frozen_at, late) "
                     "VALUES ('2026-10-05', 21, 1, 0, 0, 0, 1.0, 0)")
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO funnel_cohort (week_start, window_days, signed_up, "
                         "first_trip, exported, paid, frozen_at, late) "
                         "VALUES ('2026-10-05', 21, 2, 0, 0, 0, 2.0, 0)")
