"""Billing state for Stripe (M3).

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_STATEMENTS: tuple[str, ...] = (
    "alter table tenants add column stripe_subscription_id text unique",
    # When the first unpaid invoice was seen. The 7-day grace period runs from here.
    "alter table tenants add column past_due_since timestamptz",
    # Stripe delivers webhooks at least once. The primary key is the dedupe.
    """
    create table stripe_events (
      id          text primary key,
      type        text not null,
      created_at  timestamptz not null default now()
    )
    """,
    # Outbox for metered usage. A row is committed before Stripe is called and
    # stamped after, so a crash in between re-sends the same identifier (which
    # Stripe deduplicates) instead of losing or double-counting the usage.
    """
    create table usage_reports (
      id               bigserial primary key,
      tenant_id        uuid not null references tenants(id) on delete cascade,
      period           date not null,
      through_event_id bigint not null,
      quantity         int not null,
      event_timestamp  timestamptz not null,
      identifier       text not null unique,
      reported_at      timestamptz,
      created_at       timestamptz not null default now()
    )
    """,
    "create index usage_reports_tenant_id_idx on usage_reports (tenant_id, through_event_id)",
)


def upgrade() -> None:
    for statement in _STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    op.execute("drop table if exists usage_reports")
    op.execute("drop table if exists stripe_events")
    op.execute("alter table tenants drop column if exists past_due_since")
    op.execute("alter table tenants drop column if exists stripe_subscription_id")
