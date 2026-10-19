"""one row per subscription, in every store: store_subscription (#482, #581)

The ``subscription`` table held one row per account, and that row tracked one
Stripe subscription: a second subscription of the same account took it over,
and the first one's state was lost (#482). From here:

* ``store_subscription`` holds one row per (store, subscription) — Stripe now,
  the App Store and Google Play later — with the state that used to sit on
  the account row: plan, status, period, pending change, and the ordering
  guard (``last_event_*``), now per subscription — plus
  ``pending_schedule_id``, the Stripe schedule behind a pending change, which
  starts empty (any schedule may then replace it) and goes with the table on
  downgrade.
* ``subscription`` keeps only what belongs to the account (customer, admin
  comp, the #441 contract and consent) and gains ``store_account_token``, a
  random UUID that ties an in-app purchase to the account (#581, D7).

Upgrade: every ``subscription`` row naming a Stripe subscription is copied
into a Stripe row, with the price lookup key the plan is sold under as its
product. A row naming none (a comp, a customer whose checkout was abandoned)
copies nothing; how many is logged. Every row gets its own token. The moved
columns are then dropped: a dead column that looks authoritative is how the
next bug starts.

Downgrade: the columns come back, filled from each account's governing Stripe
row — the rule of ``entitlements.governing_row`` applied to the Stripe rows
only. **App Store and Play rows are lost**, and so is every Stripe row but the
governing one; how many is logged. The tokens are dropped.

Revision ID: 9be3e89ea3b6
Revises: e5c3a7b91d24
Create Date: 2026-10-18 00:00:00.000000

"""
import logging
import time
import uuid
from typing import Sequence, Union

import sqlmodel
from alembic import op
import sqlalchemy as sa


revision: str = '9be3e89ea3b6'
down_revision: Union[str, Sequence[str], None] = 'e5c3a7b91d24'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_log = logging.getLogger("alembic.runtime.migration")

#: The columns that move from ``subscription`` to ``store_subscription``, with
#: the type and default each gets back on downgrade.
_MOVED = (
    ('plan', 'text', 'free'),
    ('status', 'text', 'none'),
    ('provider', 'text', 'stripe'),
    ('provider_subscription_id', 'text', ''),
    ('current_period_end', 'float', '0'),
    ('cancel_at_period_end', 'bool', None),
    ('pending_plan', 'text', ''),
    ('pending_plan_at', 'float', '0'),
    ('last_event_id', 'text', ''),
    ('last_event_at', 'float', '0'),
)

# Frozen copies of the rules they mirror, as they were when this shipped:
# plans.PLAN_ORDER and price_lookup_key, entitlements._LIVE_STATUSES.
_PLAN_ORDER = ('free', 'tier_1', 'tier_2', 'tier_3')
_LIVE = frozenset({'active', 'trialing', 'past_due'})


def upgrade() -> None:
    text = sqlmodel.sql.sqltypes.AutoString()
    op.create_table(
        'store_subscription',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_info_id', sa.Integer(), nullable=False),
        sa.Column('store', text, nullable=False),
        sa.Column('external_id', text, nullable=False),
        sa.Column('customer_id', text, nullable=False),
        sa.Column('product_id', text, nullable=False),
        sa.Column('plan', text, nullable=False),
        sa.Column('status', text, nullable=False),
        sa.Column('current_period_end', sa.Float(), nullable=False),
        sa.Column('cancel_at_period_end', sa.Boolean(), nullable=False),
        sa.Column('pending_plan', text, nullable=False),
        sa.Column('pending_plan_at', sa.Float(), nullable=False),
        sa.Column('pending_schedule_id', text, nullable=False, server_default=''),
        sa.Column('last_event_id', text, nullable=False),
        sa.Column('last_event_at', sa.Float(), nullable=False),
        sa.Column('environment', text, nullable=False),
        sa.Column('created_at', sa.Float(), nullable=False),
        sa.Column('updated_at', sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(['user_info_id'], ['userinfo.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('store', 'external_id',
                            name='uq_store_subscription_store_external_id'),
    )
    op.create_index(op.f('ix_store_subscription_user_info_id'), 'store_subscription',
                    ['user_info_id'], unique=False)
    # Webhooks identify the account by customer, not by our id.
    op.create_index(op.f('ix_store_subscription_customer_id'), 'store_subscription',
                    ['customer_id'], unique=False)

    conn = op.get_bind()
    copied = conn.execute(sa.text(
        "INSERT INTO store_subscription (user_info_id, store, external_id, "
        "customer_id, product_id, plan, status, current_period_end, "
        "cancel_at_period_end, pending_plan, pending_plan_at, last_event_id, "
        "last_event_at, environment, created_at, updated_at) "
        "SELECT user_info_id, 'stripe', provider_subscription_id, "
        "COALESCE(provider_customer_id, ''), "
        "CASE WHEN plan IN ('tier_1', 'tier_2', 'tier_3') "
        "THEN 'traxjourney_' || plan || '_monthly_eur' ELSE '' END, "
        "plan, status, current_period_end, cancel_at_period_end, pending_plan, "
        "pending_plan_at, last_event_id, last_event_at, '', updated_at, updated_at "
        "FROM subscription WHERE COALESCE(provider_subscription_id, '') != ''"
    )).rowcount
    skipped = conn.execute(sa.text(
        "SELECT COUNT(*) FROM subscription "
        "WHERE COALESCE(provider_subscription_id, '') = ''"
    )).scalar()
    _log.info("store_subscription: copied %s Stripe subscriptions; %s account "
              "rows named none and copied nothing", copied, skipped)

    with op.batch_alter_table('subscription') as batch_op:
        batch_op.add_column(sa.Column(
            'store_account_token', text, nullable=False, server_default=''))
    ids = conn.execute(sa.text("SELECT id FROM subscription")).scalars().all()
    for row_id in ids:
        conn.execute(
            sa.text("UPDATE subscription SET store_account_token = :token "
                    "WHERE id = :id"),
            {"token": str(uuid.uuid4()), "id": row_id},
        )
    with op.batch_alter_table('subscription') as batch_op:
        # The model makes a new token for every new row; a default of "" would
        # only let a second row without one break the unique index.
        batch_op.alter_column('store_account_token', server_default=None,
                              existing_type=text, existing_nullable=False)
        batch_op.create_index(op.f('ix_subscription_store_account_token'),
                              ['store_account_token'], unique=True)
        for name, _kind, _default in _MOVED:
            batch_op.drop_column(name)


def _column(name: str, kind: str, default) -> sa.Column:
    if kind == 'bool':
        return sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false())
    type_ = sa.Float() if kind == 'float' else sqlmodel.sql.sqltypes.AutoString()
    return sa.Column(name, type_, nullable=False, server_default=default)


def _granted(row, now: float) -> str:
    """The plan a row grants now, "free" when none (plan_from_subscription)."""
    if not row.plan or row.plan == 'free':
        return 'free'
    if row.status in _LIVE or (row.current_period_end and now < row.current_period_end):
        return row.plan
    return 'free'


def _governing(rows, now: float):
    """entitlements.governing_row, as it was when this shipped."""
    granting = [r for r in rows if _granted(r, now) != 'free']
    if granting:
        return max(granting, key=lambda r: (
            _PLAN_ORDER.index(r.plan) if r.plan in _PLAN_ORDER else 0,
            r.current_period_end or 0.0, r.updated_at or 0.0))
    return max(rows, key=lambda r: r.updated_at or 0.0)


def downgrade() -> None:
    with op.batch_alter_table('subscription') as batch_op:
        for name, kind, default in _MOVED:
            batch_op.add_column(_column(name, kind, default))
        batch_op.drop_index(op.f('ix_subscription_store_account_token'))
        batch_op.drop_column('store_account_token')

    conn = op.get_bind()
    now = time.time()
    rows = conn.execute(sa.text(
        "SELECT user_info_id, store, external_id, customer_id, plan, status, "
        "current_period_end, cancel_at_period_end, pending_plan, "
        "pending_plan_at, last_event_id, last_event_at, updated_at "
        "FROM store_subscription"
    )).all()
    by_account: dict[int, list] = {}
    for row in rows:
        if row.store == 'stripe':
            by_account.setdefault(row.user_info_id, []).append(row)
    for user_info_id, stripe_rows in by_account.items():
        row = _governing(stripe_rows, now)
        conn.execute(sa.text(
            "UPDATE subscription SET plan = :plan, status = :status, "
            "provider = 'stripe', provider_subscription_id = :sub, "
            "provider_customer_id = CASE WHEN COALESCE(provider_customer_id, '') = '' "
            "THEN :customer ELSE provider_customer_id END, "
            "current_period_end = :period_end, cancel_at_period_end = :cancel, "
            "pending_plan = :pending, pending_plan_at = :pending_at, "
            "last_event_id = :event_id, last_event_at = :event_at "
            "WHERE user_info_id = :uid"
        ), {
            "plan": row.plan, "status": row.status, "sub": row.external_id,
            "customer": row.customer_id, "period_end": row.current_period_end,
            "cancel": bool(row.cancel_at_period_end), "pending": row.pending_plan,
            "pending_at": row.pending_plan_at, "event_id": row.last_event_id,
            "event_at": row.last_event_at, "uid": user_info_id,
        })
    lost = len(rows) - len(by_account)
    _log.warning("store_subscription downgrade: restored %s accounts from their "
                 "governing Stripe subscription; %s other rows (every App Store "
                 "and Play one included) are lost", len(by_account), lost)

    op.drop_index(op.f('ix_store_subscription_customer_id'), table_name='store_subscription')
    op.drop_index(op.f('ix_store_subscription_user_info_id'), table_name='store_subscription')
    op.drop_table('store_subscription')
