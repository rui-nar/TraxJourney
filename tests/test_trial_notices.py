"""The trial e-mails: three days before the end and at the end (#718, U5).

Each notice is stamped before it is sent and goes out at most once; skipped
notices are stamped too; stale news is never mailed; billing off or trials off
mail nothing. No test reaches a real relay: the mailer is a recorder.
"""
from __future__ import annotations

import calendar
import itertools
import logging

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import models.db as db_module
import src.billing.trial_notices as notices_mod
from models.billing import PlanGrant, StoreSubscription, Subscription, UserUsage
from models.project_db import DBProject
from models.user import UserInfo
from src.billing.grants import TRIAL
from src.billing.plans import TIER_1, TIER_2, TIER_3
from src.billing.trial_notices import (
    REMINDER_BEFORE_S,
    STALE_AFTER_S,
    sweep_trial_notices,
)

_DAY = 86400
#: 21 December 2026, 12:00 UTC.
_END = float(calendar.timegm((2026, 12, 21, 12, 0, 0)))
_START = _END - 14 * _DAY
_REMIND_FROM = _END - REMINDER_BEFORE_S
_MB = 1024 * 1024


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ("BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS", "STRIPE_SECRET_KEY",
                "TRIAL_PLAN", "TRIAL_DAYS", "FRONTEND_ORIGIN",
                "FREE_MAX_PROJECTS", "FREE_MAX_STORAGE_MB", "FREE_MAX_TRIP_DAYS",
                "TIER_1_MAX_PROJECTS", "TIER_2_MAX_PROJECTS",
                "FREE_NAME", "TIER_1_NAME", "TIER_2_NAME", "TIER_3_NAME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("BILLING_ENABLED", "1")
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://app.example.com")


@pytest.fixture
def engine(monkeypatch):
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(db_module, "engine", test_engine)
    SQLModel.metadata.create_all(test_engine)
    return test_engine


class _FakeMailer:
    """Records instead of sending. No test may reach a real relay."""

    def __init__(self) -> None:
        self.sent = []
        self.fail_for: set[str] = set()

    async def send(self, message):
        if message.to in self.fail_for:
            raise RuntimeError("relay down")
        self.sent.append(message)


@pytest.fixture
def mailer(monkeypatch):
    fake = _FakeMailer()
    monkeypatch.setattr(notices_mod, "get_email_service", lambda: fake)
    return fake


_ids = itertools.count(1)


def _account(engine, email="owner@example.com", plan=TIER_2,
             start=_START, end=_END, reminder=0.0, ended=0.0) -> int:
    """An account with a trial; returns its id."""
    uid = next(_ids)
    with Session(engine) as sess:
        sess.add(UserInfo(id=uid, email=email, display_name=f"User {uid}"))
        sess.add(PlanGrant(user_info_id=uid, plan=plan, source=TRIAL,
                           starts_at=start, ends_at=end,
                           reminder_sent_at=reminder, ended_notice_sent_at=ended))
        sess.commit()
    return uid


def _grant(engine, uid) -> PlanGrant:
    with Session(engine) as sess:
        return sess.exec(
            select(PlanGrant).where(PlanGrant.user_info_id == uid)).one()


def _subscribe(engine, uid, plan):
    with Session(engine) as sess:
        sess.add(StoreSubscription(user_info_id=uid, store="stripe",
                                   external_id=f"sub_{uid}", plan=plan,
                                   status="active", current_period_end=9e9))
        sess.commit()


def _trips(engine, uid, n, first=None, last=None):
    with Session(engine) as sess:
        for i in range(n):
            sess.add(DBProject(user_info_id=uid, name=f"Trip {uid}-{i}",
                               trip_start=first, trip_end=last))
        sess.commit()


# ── The reminder window ──────────────────────────────────────────────────────

class TestReminderWindow:
    def test_before_the_window_nothing(self, engine, mailer):
        uid = _account(engine)
        assert sweep_trial_notices(now=_REMIND_FROM - 1) == 0
        assert mailer.sent == []
        assert _grant(engine, uid).reminder_sent_at == 0

    def test_window_opens_three_days_before(self, engine, mailer):
        uid = _account(engine)
        assert sweep_trial_notices(now=_REMIND_FROM) == 1
        assert mailer.sent[0].to == "owner@example.com"
        assert "ends on 21 December 2026" in mailer.sent[0].subject
        assert _grant(engine, uid).reminder_sent_at == _REMIND_FROM

    def test_last_instant_before_the_end(self, engine, mailer):
        _account(engine)
        assert sweep_trial_notices(now=_END - 1) == 1
        assert "ends on" in mailer.sent[0].subject

    @pytest.mark.parametrize("days", [1, 3])
    def test_a_trial_no_longer_than_the_window_gets_no_reminder(
            self, engine, mailer, days):
        uid = _account(engine, start=_END - days * _DAY)
        assert sweep_trial_notices(now=_END - days * _DAY + 3600) == 0
        assert mailer.sent == []
        assert _grant(engine, uid).reminder_sent_at == _END - days * _DAY + 3600

    def test_a_four_day_trial_is_reminded_one_day_in(self, engine, mailer):
        uid = _account(engine, start=_END - 4 * _DAY)
        assert sweep_trial_notices(now=_END - 3 * _DAY) == 1
        assert "ends on" in mailer.sent[0].subject
        assert _grant(engine, uid).reminder_sent_at == _END - 3 * _DAY

    def test_a_one_day_trial_still_gets_the_ended_notice(self, engine, mailer):
        uid = _account(engine, start=_END - _DAY)
        assert sweep_trial_notices(now=_END - _DAY + 3600) == 0
        assert sweep_trial_notices(now=_END) == 1
        assert "has ended" in mailer.sent[0].subject
        assert _grant(engine, uid).ended_notice_sent_at == _END

    def test_at_the_end_it_is_the_ended_notice(self, engine, mailer):
        uid = _account(engine)
        assert sweep_trial_notices(now=_END) == 1
        assert "has ended" in mailer.sent[0].subject
        grant = _grant(engine, uid)
        assert grant.reminder_sent_at == 0
        assert grant.ended_notice_sent_at == _END


# ── Once each ────────────────────────────────────────────────────────────────

class TestOnceEach:
    def test_each_notice_sent_once_across_sweeps(self, engine, mailer):
        _account(engine)
        for now in (_REMIND_FROM, _REMIND_FROM + 3600, _END - 1):
            sweep_trial_notices(now=now)
        assert len(mailer.sent) == 1
        for now in (_END, _END + 3600, _END + 2 * _DAY):
            sweep_trial_notices(now=now)
        assert [("ends on" in m.subject, "has ended" in m.subject)
                for m in mailer.sent] == [(True, False), (False, True)]

    def test_stamped_before_sending(self, engine, mailer, monkeypatch):
        """A mailer that fails leaves the notice stamped: never sent twice."""
        uid = _account(engine)
        mailer.fail_for.add("owner@example.com")
        assert sweep_trial_notices(now=_REMIND_FROM) == 0
        assert _grant(engine, uid).reminder_sent_at == _REMIND_FROM
        mailer.fail_for.clear()
        assert sweep_trial_notices(now=_REMIND_FROM + 3600) == 0
        assert mailer.sent == []


# ── Skipped, but stamped ─────────────────────────────────────────────────────

class TestSkipButStamp:
    def test_no_email_address(self, engine, mailer):
        uid = _account(engine, email="")
        assert sweep_trial_notices(now=_REMIND_FROM) == 0
        assert sweep_trial_notices(now=_END) == 0
        grant = _grant(engine, uid)
        assert (grant.reminder_sent_at, grant.ended_notice_sent_at) == (
            _REMIND_FROM, _END)

    @pytest.mark.parametrize("plan", [TIER_2, TIER_3])
    def test_pays_for_at_least_the_trial_plan(self, engine, mailer, plan):
        uid = _account(engine)
        _subscribe(engine, uid, plan)
        assert sweep_trial_notices(now=_REMIND_FROM) == 0
        assert sweep_trial_notices(now=_END) == 0
        assert mailer.sent == []
        grant = _grant(engine, uid)
        assert (grant.reminder_sent_at, grant.ended_notice_sent_at) == (
            _REMIND_FROM, _END)

    def test_admin_override_at_least_the_trial_plan(self, engine, mailer):
        uid = _account(engine)
        with Session(engine) as sess:
            sess.add(Subscription(user_info_id=uid, admin_override_plan=TIER_3))
            sess.commit()
        assert sweep_trial_notices(now=_REMIND_FROM) == 0
        assert mailer.sent == []
        assert _grant(engine, uid).reminder_sent_at == _REMIND_FROM

    def test_weaker_subscription_is_still_told(self, engine, mailer):
        uid = _account(engine)
        _subscribe(engine, uid, TIER_1)
        assert sweep_trial_notices(now=_REMIND_FROM) == 1


# ── Stale news ───────────────────────────────────────────────────────────────

class TestStale:
    def test_ended_more_than_seven_days_ago_is_stamped_not_sent(self, engine, mailer):
        uid = _account(engine)
        now = _END + STALE_AFTER_S + 1
        assert sweep_trial_notices(now=now) == 0
        assert mailer.sent == []
        assert _grant(engine, uid).ended_notice_sent_at == now

    def test_exactly_seven_days_is_still_sent(self, engine, mailer):
        _account(engine)
        assert sweep_trial_notices(now=_END + STALE_AFTER_S) == 1


# ── Switched off ─────────────────────────────────────────────────────────────

class TestOff:
    def test_billing_off(self, engine, mailer, monkeypatch):
        monkeypatch.setenv("BILLING_ENABLED", "0")
        uid = _account(engine)
        assert sweep_trial_notices(now=_REMIND_FROM) == 0
        assert sweep_trial_notices(now=_END) == 0
        assert mailer.sent == []
        grant = _grant(engine, uid)
        assert (grant.reminder_sent_at, grant.ended_notice_sent_at) == (0, 0)

    def test_trials_off_with_a_running_trial_warns(self, engine, mailer,
                                                   monkeypatch, caplog):
        monkeypatch.setenv("TRIAL_DAYS", "0")
        uid = _account(engine)
        with caplog.at_level(logging.WARNING, logger=notices_mod.__name__):
            assert sweep_trial_notices(now=_REMIND_FROM) == 0
        assert mailer.sent == []
        assert _grant(engine, uid).reminder_sent_at == 0
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "trials disabled; 1 running or recently ended trials" in (
            warnings[0].getMessage())

    def test_trials_off_with_nothing_owed_is_quiet(self, engine, mailer,
                                                   monkeypatch, caplog):
        monkeypatch.setenv("TRIAL_DAYS", "0")
        _account(engine, end=_START, start=_START - 14 * _DAY)  # long over
        _account(engine, reminder=1.0, ended=1.0)                # both stamped
        with caplog.at_level(logging.WARNING, logger=notices_mod.__name__):
            assert sweep_trial_notices(now=_END + STALE_AFTER_S - 1) == 0
        assert not [r for r in caplog.records if r.levelno == logging.WARNING]


# ── The "ended" text ─────────────────────────────────────────────────────────

_PAUSE = "Adding is paused"
_TRIP_PAUSE = "Adding to a trip longer than Free covers is paused."


def _ended_text(engine, mailer):
    assert sweep_trial_notices(now=_END) == 1
    message = mailer.sent[-1]
    return message.text_body, message.html_body


class TestEndedText:
    def test_enforcement_off_never_mentions_a_pause(self, engine, mailer):
        uid = _account(engine)
        _trips(engine, uid, 3)  # over Free
        text, html = _ended_text(engine, mailer)
        assert _PAUSE not in text and _PAUSE not in html
        assert "now on Free" in text

    def test_tier_1_subscriber_with_two_trips_no_pause(self, engine, mailer,
                                                       monkeypatch):
        monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
        uid = _account(engine)
        _subscribe(engine, uid, TIER_1)
        _trips(engine, uid, 2)
        text, html = _ended_text(engine, mailer)
        assert _PAUSE not in text and _PAUSE not in html
        assert "now on Tier 1" in text

    def test_free_account_with_a_60_day_trip_names_its_length(
            self, engine, mailer, monkeypatch):
        monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
        uid = _account(engine)
        _trips(engine, uid, 1, first="2026-01-01", last="2026-03-01")  # 60 days
        text, html = _ended_text(engine, mailer)
        assert _TRIP_PAUSE in text and _TRIP_PAUSE in " ".join(html.split())
        assert "a trip longer than Free covers (60 days long; it covers 10 days)" in text
        assert "more trips" not in text and "photo storage" not in text
        assert "60 days long" in html

    def test_a_too_long_trip_alone_is_not_an_account_wide_pause(
            self, engine, mailer, monkeypatch):
        # Inside the trip count and the storage, with one too-long trip among two.
        monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
        monkeypatch.setenv("FREE_MAX_PROJECTS", "2")
        uid = _account(engine)
        with Session(engine) as sess:
            sess.add(DBProject(user_info_id=uid, name="Short"))
            sess.add(DBProject(user_info_id=uid, name="Long",
                               trip_start="2026-01-01", trip_end="2026-03-01"))  # 60 days
            sess.commit()
        text, html = _ended_text(engine, mailer)
        assert _TRIP_PAUSE in text and _TRIP_PAUSE in " ".join(html.split())
        assert _PAUSE not in text and _PAUSE not in " ".join(html.split())
        assert "- a trip longer than Free covers (60 days long; it covers 10 days)" in text

    def test_trips_or_storage_keep_the_account_wide_sentence(
            self, engine, mailer, monkeypatch):
        monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
        uid = _account(engine)
        _trips(engine, uid, 3, first="2026-01-01", last="2026-03-01")
        with Session(engine) as sess:
            sess.add(UserUsage(user_info_id=uid, storage_bytes=600 * _MB))
            sess.commit()
        text, html = _ended_text(engine, mailer)
        assert f"{_PAUSE} because this account holds more than Free covers" in text
        assert _PAUSE in " ".join(html.split())
        assert _TRIP_PAUSE not in text and _TRIP_PAUSE not in " ".join(html.split())

    def test_every_reason_is_named(self, engine, mailer, monkeypatch):
        monkeypatch.setenv("BILLING_ENFORCE_QUOTAS", "1")
        uid = _account(engine)
        _trips(engine, uid, 3, first="2026-01-01", last="2026-03-01")
        with Session(engine) as sess:
            sess.add(UserUsage(user_info_id=uid, storage_bytes=600 * _MB))
            sess.commit()
        text, _ = _ended_text(engine, mailer)
        lines = [line for line in text.splitlines() if line.startswith("- ")]
        assert lines == [
            "- more trips than Free includes (3; it includes 1)",
            "- more photo storage than Free includes (600 MB; it includes 500 MB)",
            "- a trip longer than Free covers (60 days long; it covers 10 days)",
        ]


# ── A failing account does not stop the next ────────────────────────────────

def test_a_mailer_failure_for_one_account_does_not_stop_the_next(engine, mailer):
    first = _account(engine, email="first@example.com")
    _account(engine, email="second@example.com")
    mailer.fail_for.add("first@example.com")
    assert sweep_trial_notices(now=_REMIND_FROM) == 1
    assert [m.to for m in mailer.sent] == ["second@example.com"]
    assert _grant(engine, first).reminder_sent_at == _REMIND_FROM


def test_a_broken_account_does_not_stop_the_next(engine, mailer, monkeypatch):
    _account(engine, email="first@example.com")
    _account(engine, email="second@example.com")
    real = notices_mod.render_trial_ending_email
    calls = []

    def flaky(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return real(**kwargs)

    monkeypatch.setattr(notices_mod, "render_trial_ending_email", flaky)
    assert sweep_trial_notices(now=_REMIND_FROM) == 1
    assert len(mailer.sent) == 1


# ── Rendering ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("now", [_REMIND_FROM, _END])
def test_rendered_text_has_plan_date_link_and_no_placeholder(engine, mailer, now):
    _account(engine)
    assert sweep_trial_notices(now=now) == 1
    message = mailer.sent[0]
    for body in (message.text_body, message.html_body):
        assert "Tier 2" in body
        assert "21 December 2026" in body
        assert "https://app.example.com/settings/plan" in body
        assert "stays available" in body
        assert "{{" not in body and "{%" not in body
    assert "charged" in message.text_body
    assert "free trial" not in message.text_body.lower()
