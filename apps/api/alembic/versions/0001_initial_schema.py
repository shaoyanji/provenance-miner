"""Initial schema: tenants, users, api_keys, runs, usage_events, outcomes.

The DDL is the schema from docs/SAAS-SPEC.md section 3, verbatim, plus the one
unique index section 8 requires for idempotent billing.

Revision ID: 0001
Revises:
Create Date: 2026-12-02
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATEMENTS = (
    "create extension if not exists citext",
    """
    create table tenants (
      id              uuid primary key default gen_random_uuid(),
      name            text not null,
      slug            text not null unique,
      stripe_customer_id text unique,
      plan            text not null default 'free',
      status          text not null default 'active',
      created_at      timestamptz not null default now()
    )
    """,
    """
    create table users (
      id          uuid primary key default gen_random_uuid(),
      tenant_id   uuid not null references tenants(id) on delete cascade,
      email       citext not null unique,
      password_hash text,
      role        text not null default 'member',
      created_at  timestamptz not null default now()
    )
    """,
    """
    create table api_keys (
      id          uuid primary key default gen_random_uuid(),
      tenant_id   uuid not null references tenants(id) on delete cascade,
      name        text not null,
      prefix      text not null,
      key_hash    text not null unique,
      scopes      text[] not null default '{mine,read}',
      last_used_at timestamptz,
      revoked_at  timestamptz,
      created_at  timestamptz not null default now()
    )
    """,
    """
    create table runs (
      id           uuid primary key default gen_random_uuid(),
      tenant_id    uuid not null references tenants(id) on delete cascade,
      api_key_id   uuid references api_keys(id) on delete set null,
      query        text not null,
      status       text not null default 'queued',
      config       jsonb not null default '{}',
      input_count  int not null default 0,
      accepted     int not null default 0,
      rejected     int not null default 0,
      error        text,
      report_key   text,
      started_at   timestamptz,
      finished_at  timestamptz,
      created_at   timestamptz not null default now()
    )
    """,
    "create index runs_tenant_id_created_at_idx on runs (tenant_id, created_at desc)",
    """
    create table usage_events (
      id          bigserial primary key,
      tenant_id   uuid not null references tenants(id) on delete cascade,
      run_id      uuid references runs(id) on delete set null,
      kind        text not null,
      quantity    int not null default 1,
      period      date not null,
      created_at  timestamptz not null default now()
    )
    """,
    "create index usage_events_tenant_id_period_idx on usage_events (tenant_id, period)",
    # Idempotent billing (spec section 8): a retried job cannot double-bill.
    "create unique index usage_events_run_id_kind_key on usage_events (run_id, kind)",
    """
    create table outcomes (
      id          bigserial primary key,
      tenant_id   uuid not null references tenants(id) on delete cascade,
      run_id      uuid references runs(id) on delete cascade,
      fingerprint text not null,
      confidence  real not null,
      held        boolean not null,
      created_at  timestamptz not null default now()
    )
    """,
)


def upgrade() -> None:
    for statement in _STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    for table in ("outcomes", "usage_events", "runs", "api_keys", "users", "tenants"):
        op.execute(f"drop table if exists {table} cascade")
