"""Quota and account standing: what a tenant may still do this period."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from pmcloud import repositories as repo
from pmcloud.models import Tenant
from pmcloud.plans import PAST_DUE_GRACE_DAYS, billing_period, limits_for, next_period

from .errors import ApiError
from .schemas import ClaimMeter, Meter, UsageOut


def overage_billed(tenant: Tenant) -> bool:
    """Whether claims past the included amount are billed rather than refused.

    Only with a live subscription: a paid plan granted by hand has nobody to
    send the overage invoice to, so it keeps the hard stop.
    """
    limits = limits_for(tenant.plan)
    return limits.overage_cents_per_1k is not None and tenant.stripe_subscription_id is not None


def access_ends_at(tenant: Tenant) -> datetime | None:
    """When an overdue tenant stops being able to start runs. None if in good standing."""
    if tenant.status != "past_due":
        return None
    # past_due without a start date was set by hand; there is no grace to count.
    since = tenant.past_due_since or datetime.min.replace(tzinfo=UTC)
    try:
        return since + timedelta(days=PAST_DUE_GRACE_DAYS)
    except OverflowError:
        return since


def check_standing(tenant: Tenant) -> None:
    """Refuse new work once a failed payment has outlived the grace period."""
    ends = access_ends_at(tenant)
    if ends is not None and datetime.now(UTC) >= ends:
        raise ApiError(
            "plan_required",
            "payment for this account is overdue; update the payment method "
            "(POST /v1/billing/portal) to start new runs. Existing reports stay readable.",
        )


def usage_snapshot(session: Session, tenant: Tenant) -> UsageOut:
    limits = limits_for(tenant.plan)
    period = billing_period()
    used = repo.usage.totals(session, tenant.id, period)
    pending_runs, pending_claims = repo.runs.in_flight(session, tenant.id)
    billed = overage_billed(tenant)

    def remaining(limit: int | None, spent: int) -> int | None:
        return None if limit is None else max(0, limit - spent)

    claim_limit = limits.claims_per_month
    return UsageOut(
        plan=tenant.plan,
        status=tenant.status,
        period=period,
        resets_at=next_period(period),
        runs=Meter(
            used=used["run"],
            in_flight=pending_runs,
            limit=limits.runs_per_month,
            remaining=remaining(limits.runs_per_month, used["run"] + pending_runs),
        ),
        claims=ClaimMeter(
            used=used["claim"],
            in_flight=pending_claims,
            limit=claim_limit,
            remaining=None if billed else remaining(claim_limit, used["claim"] + pending_claims),
            overage=0 if claim_limit is None else max(0, used["claim"] - claim_limit),
            overage_billed=billed,
            overage_cents_per_1k=limits.overage_cents_per_1k if billed else None,
        ),
        fetches=used["fetch"],
        access_ends_at=access_ends_at(tenant),
    )


def check_quota(session: Session, tenant: Tenant, new_claims: int) -> None:
    """Refuse the run if this period's quota is spent.

    Runs that are queued or running count as already spent; otherwise a burst
    of submissions could all pass the check before any of them bills.
    """
    usage = usage_snapshot(session, tenant)
    resets = usage.resets_at.isoformat()
    plan = tenant.plan

    if usage.runs.limit is not None and usage.runs.remaining == 0:
        raise ApiError(
            "quota_exceeded",
            f"the {plan} plan allows {usage.runs.limit} runs per month; quota resets on {resets}",
        )
    if usage.claims.limit is not None and not usage.claims.overage_billed:
        claims = usage.claims.used + usage.claims.in_flight
        if claims + new_claims > usage.claims.limit or claims >= usage.claims.limit:
            raise ApiError(
                "quota_exceeded",
                f"the {plan} plan allows {usage.claims.limit} claims per month "
                f"({claims} used or in flight, {new_claims} requested); quota resets on {resets}",
            )
