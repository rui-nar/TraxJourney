"""Migration 9be3e89ea3b6: one row per subscription (issue #482).

The Stripe state moves off the account row into ``store_subscription``; every
account row gets its own store token; the moved columns are dropped. The
downgrade restores each account's governing Stripe row, and says what it
loses.
"""
from __future__ import annotations

import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_BEFORE = "e5c3a7b91d24"
_REVISION = "9be3e89ea3b6"
_MOVED = {"plan", "status", "provider", "provider_subscription_id",
          "current_period_end", "cancel_at_period_end", "pending_plan",
          "pending_plan_at", "last_event_id", "last_event_at"}

#: user id -> (plan, status, subscription id, period end, pending plan)
_ROWS = {
    1: ("tier_2", "active", "sub_a", 9e9, "tier_1"),
    2: ("free", "canceled", "sub_c", 100.0, ""),
    3: ("free", "none", "", 0.0, ""),           # a comp, or an abandoned checkout
}


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    db_path = tmp_path / "store_subscription.db"
    url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config(str(_PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    config.attributes["db_path"] = db_path
    return config


def _connect(cfg):
    return closing(sqlite3.connect(cfg.attributes["db_path"]))


def _columns(cfg, table="subscription") -> set[str]:
    with _connect(cfg) as conn:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _seed(cfg) -> None:
    with _connect(cfg) as conn:
        for uid, (plan, status, sub_id, period_end, pending) in _ROWS.items():
            conn.execute(
                "INSERT INTO userinfo (id, google_sub, display_name, email, "
                "avatar_url, auth_provider, is_admin, email_verified, created_at, "
                "encryption_enabled, apple_sub) "
                "VALUES (?, '', 'U', ?, '', 'local', 0, 0, 1.0, 0, '')",
                (uid, f"u{uid}@x.io"),
            )
            conn.execute(
                "INSERT INTO subscription (user_info_id, plan, status, provider, "
                "provider_customer_id, provider_subscription_id, current_period_end, "
                "cancel_at_period_end, pending_plan, pending_plan_at, "
                "admin_override_plan, last_event_id, last_event_at, updated_at, "
                "contract_started_at, contract_subscription_id, "
                "contract_checked_subscription_id, terms_accepted_at, terms_version) "
                "VALUES (?, ?, ?, 'stripe', ?, ?, ?, 1, ?, 50.0, '', ?, 40.0, 30.0, "
                "1.0, ?, '', 0, '')",
                (uid, plan, status, f"cus_{uid}", sub_id, period_end, pending,
                 f"evt_{uid}", sub_id),
            )
        conn.commit()


def _upgraded(cfg) -> None:
    command.upgrade(cfg, _BEFORE)
    _seed(cfg)
    command.upgrade(cfg, _REVISION)


def test_it_follows_sign_in_with_apple():
    script = ScriptDirectory.from_config(Config(str(_PROJECT_ROOT / "alembic.ini")))
    assert script.get_revision(_REVISION).down_revision == _BEFORE


def test_upgrade_copies_the_state_of_each_named_subscription(cfg):
    _upgraded(cfg)

    with _connect(cfg) as conn:
        rows = conn.execute(
            "SELECT user_info_id, store, external_id, customer_id, product_id, "
            "plan, status, current_period_end, cancel_at_period_end, pending_plan, "
            "pending_plan_at, schedule_checked_at, last_event_id, last_event_at, "
            "environment FROM store_subscription ORDER BY user_info_id").fetchall()
    assert rows == [
        (1, "stripe", "sub_a", "cus_1", "traxjourney_tier_2_monthly_eur", "tier_2",
         "active", 9e9, 1, "tier_1", 50.0, 0.0, "evt_1", 40.0, ""),
        (2, "stripe", "sub_c", "cus_2", "", "free", "canceled", 100.0, 1, "",
         50.0, 0.0, "evt_2", 40.0, ""),
    ]


def test_a_row_with_no_subscription_copies_nothing(cfg):
    _upgraded(cfg)
    with _connect(cfg) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM store_subscription WHERE user_info_id = 3"
        ).fetchone()[0] == 0
        # The account row itself stays, with what belongs to the account.
        assert conn.execute(
            "SELECT provider_customer_id FROM subscription WHERE user_info_id = 3"
        ).fetchone()[0] == "cus_3"


def test_upgrade_gives_every_row_its_own_token(cfg):
    _upgraded(cfg)
    with _connect(cfg) as conn:
        tokens = [r[0] for r in conn.execute(
            "SELECT store_account_token FROM subscription")]
    assert len(tokens) == len(_ROWS) == len(set(tokens))
    assert all(str(uuid.UUID(t)) == t for t in tokens)


def test_upgrade_drops_the_moved_columns(cfg):
    _upgraded(cfg)
    columns = _columns(cfg)
    assert not (_MOVED & columns)
    assert {"provider_customer_id", "admin_override_plan", "contract_started_at",
            "store_account_token"} <= columns


def test_downgrade_restores_the_governing_stripe_row(cfg):
    _upgraded(cfg)
    with _connect(cfg) as conn:
        # A second Stripe subscription of account 1, a higher tier: it governs.
        # An App Store one, which the old schema cannot hold.
        conn.execute(
            "INSERT INTO store_subscription (user_info_id, store, external_id, "
            "customer_id, product_id, plan, status, current_period_end, "
            "cancel_at_period_end, pending_plan, pending_plan_at, last_event_id, "
            "last_event_at, environment, created_at, updated_at) VALUES "
            "(1, 'stripe', 'sub_b', 'cus_1', '', 'tier_3', 'active', 8e9, 0, '', "
            "0, 'evt_b', 60.0, '', 1.0, 1.0), "
            "(2, 'app_store', 'txn_1', '', '', 'tier_3', 'active', 8e9, 0, '', "
            "0, '', 0, 'production', 1.0, 1.0)")
        conn.commit()

    command.downgrade(cfg, _BEFORE)

    columns = _columns(cfg)
    assert _MOVED <= columns
    assert "store_account_token" not in columns
    with _connect(cfg) as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert "store_subscription" not in tables
        rows = {r[0]: r[1:] for r in conn.execute(
            "SELECT user_info_id, plan, status, provider_subscription_id, "
            "current_period_end, last_event_id, provider FROM subscription")}
    assert rows[1] == ("tier_3", "active", "sub_b", 8e9, "evt_b", "stripe")
    # The App Store row is lost: account 2 keeps its own Stripe row's state.
    assert rows[2] == ("free", "canceled", "sub_c", 100.0, "evt_2", "stripe")
    assert rows[3][:3] == ("free", "none", "")
