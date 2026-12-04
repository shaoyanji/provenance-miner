"""Billing state: Stripe ids on the tenant, webhook dedupe, the usage outbox."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..models import StripeEvent, Tenant, UsageEvent, UsageReport

# -- unscoped: these run before a tenant is known (see UNSCOPED) -------------


def find_tenant_by_customer(session: Session, customer_id: str) -> Tenant | None:
    """The tenant a Stripe customer belongs to. Webhooks identify nothing else."""
    return session.scalars(
        select(Tenant).where(Tenant.stripe_customer_id == customer_id)
    ).one_or_none()


def claim_event(session: Session, event_id: str, event_type: str) -> bool:
    """Record a webhook event. False if it was already processed.

    The insert takes part in the caller's transaction: if handling the event
    fails, the claim rolls back with it and Stripe's retry is processed.
    """
    result = session.execute(
        insert(StripeEvent)
        .values(id=event_id, type=event_type)
        .on_conflict_do_nothing(index_elements=["id"])
        .returning(StripeEvent.id)
    )
    return result.first() is not None


def billable_tenant_ids(session: Session) -> list[uuid.UUID]:
    """Tenants with a Stripe subscription, i.e. the ones usage is reported for."""
    return list(
        session.scalars(
            select(Tenant.id)
            .where(Tenant.stripe_customer_id.is_not(None))
            .where(Tenant.stripe_subscription_id.is_not(None))
            .order_by(Tenant.created_at)
        )
    )


# -- tenant-scoped -----------------------------------------------------------


def _update_tenant(session: Session, tenant_id: uuid.UUID, **values: object) -> None:
    session.execute(update(Tenant).where(Tenant.id == tenant_id).values(**values))


def set_customer(session: Session, tenant_id: uuid.UUID, customer_id: str) -> None:
    _update_tenant(session, tenant_id, stripe_customer_id=customer_id)


def apply_subscription(
    session: Session, tenant_id: uuid.UUID, *, plan: str, subscription_id: str
) -> None:
    """Put the tenant on a paid plan backed by a Stripe subscription."""
    _update_tenant(session, tenant_id, plan=plan, stripe_subscription_id=subscription_id)


def mark_past_due(session: Session, tenant_id: uuid.UUID, since: datetime) -> None:
    """Start the grace period. A second failed invoice does not restart it."""
    session.execute(
        update(Tenant)
        .where(Tenant.id == tenant_id, Tenant.status != "cancelled")
        .values(status="past_due", past_due_since=func.coalesce(Tenant.past_due_since, since))
    )


def mark_paid(session: Session, tenant_id: uuid.UUID) -> None:
    session.execute(
        update(Tenant)
        .where(Tenant.id == tenant_id, Tenant.status == "past_due")
        .values(status="active", past_due_since=None)
    )


def downgrade_to_free(session: Session, tenant_id: uuid.UUID) -> None:
    """The subscription is gone. Runs, reports and usage are kept."""
    _update_tenant(session, tenant_id, plan="free", stripe_subscription_id=None)
    mark_paid(session, tenant_id)


@dataclass(frozen=True)
class PendingReport:
    id: int
    customer_id: str
    period: date
    quantity: int
    event_timestamp: datetime
    identifier: str


def stage_reports(session: Session, tenant_id: uuid.UUID, *, since: datetime) -> list[UsageReport]:
    """Turn claim usage not yet covered by a report into new outbox rows.

    One row per billing period, so usage lands on the invoice for the month it
    happened in. The caller must hold the tenant row lock; that is what makes
    "everything after the last reported event" safe to compute.
    """
    high_water = session.scalar(
        select(func.coalesce(func.max(UsageReport.through_event_id), 0)).where(
            UsageReport.tenant_id == tenant_id
        )
    )
    rows = session.execute(
        select(
            UsageEvent.period,
            func.sum(UsageEvent.quantity),
            func.max(UsageEvent.id),
            func.max(UsageEvent.created_at),
        )
        .where(
            UsageEvent.tenant_id == tenant_id,
            UsageEvent.kind == "claim",
            UsageEvent.id > high_water,
            UsageEvent.created_at >= since,
        )
        .group_by(UsageEvent.period)
        .order_by(UsageEvent.period)
    ).all()
    staged = []
    for period, quantity, through_id, last_at in rows:
        if not quantity:
            continue
        report = UsageReport(
            tenant_id=tenant_id,
            period=period,
            through_event_id=int(through_id),
            quantity=int(quantity),
            event_timestamp=last_at,
            identifier=f"pm-{tenant_id}-{int(through_id)}",
        )
        session.add(report)
        staged.append(report)
    session.flush()
    return staged


def pending_reports(session: Session, tenant_id: uuid.UUID) -> list[PendingReport]:
    """Outbox rows not yet acknowledged by Stripe, oldest first."""
    rows = session.execute(
        select(UsageReport, Tenant.stripe_customer_id)
        .join(Tenant, Tenant.id == UsageReport.tenant_id)
        .where(UsageReport.tenant_id == tenant_id, UsageReport.reported_at.is_(None))
        .where(Tenant.stripe_customer_id.is_not(None))
        .order_by(UsageReport.id)
    ).all()
    return [
        PendingReport(r.id, customer, r.period, r.quantity, r.event_timestamp, r.identifier)
        for r, customer in rows
        if customer is not None
    ]


def mark_reported(session: Session, tenant_id: uuid.UUID, report_id: int) -> None:
    session.execute(
        update(UsageReport)
        .where(UsageReport.tenant_id == tenant_id, UsageReport.id == report_id)
        .values(reported_at=func.now())
    )


def reported_claims(session: Session, tenant_id: uuid.UUID, period: date) -> int:
    """Claims Stripe has acknowledged for one billing period."""
    return int(
        session.scalar(
            select(func.coalesce(func.sum(UsageReport.quantity), 0)).where(
                UsageReport.tenant_id == tenant_id,
                UsageReport.period == period,
                UsageReport.reported_at.is_not(None),
            )
        )
        or 0
    )
