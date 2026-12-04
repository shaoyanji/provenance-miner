"""Plan limits from docs/SAAS-SPEC.md section 5. ``None`` means unlimited."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime


@dataclass(frozen=True)
class PlanLimits:
    runs_per_month: int | None
    claims_per_month: int | None
    # Fetching customer-supplied URLs ("source.urls") is the paid-tier feature.
    url_sources: bool
    # Monthly base price and the price of 1,000 claims beyond the included
    # amount, in US cents. ``None`` overage means a hard stop at the cap.
    price_cents: int | None = 0
    overage_cents_per_1k: int | None = None

    @property
    def self_serve(self) -> bool:
        """Whether the plan can be bought through checkout."""
        return bool(self.price_cents) and self.overage_cents_per_1k is not None


# How long a tenant with a failed payment keeps full access (spec section 6).
PAST_DUE_GRACE_DAYS = 7


PLANS: dict[str, PlanLimits] = {
    "free": PlanLimits(runs_per_month=100, claims_per_month=5_000, url_sources=False),
    "starter": PlanLimits(
        runs_per_month=1_000,
        claims_per_month=100_000,
        url_sources=True,
        price_cents=4_900,
        overage_cents_per_1k=40,
    ),
    "pro": PlanLimits(
        runs_per_month=10_000,
        claims_per_month=1_000_000,
        url_sources=True,
        price_cents=29_900,
        overage_cents_per_1k=25,
    ),
    "enterprise": PlanLimits(
        runs_per_month=None, claims_per_month=None, url_sources=True, price_cents=None
    ),
}


def limits_for(plan: str) -> PlanLimits:
    """Limits for a plan. An unknown plan is treated as free, never as unlimited."""
    return PLANS.get(plan, PLANS["free"])


def billing_period(now: datetime | None = None) -> date:
    """The billing period a moment falls in: the UTC first of its month."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    return date(moment.year, moment.month, 1)


def next_period(period: date) -> date:
    """The day the quota resets."""
    return date(period.year + (period.month == 12), period.month % 12 + 1, 1)
