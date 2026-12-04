"""Stripe: checkout, the customer portal, webhooks and metered usage.

Three things live here and nowhere else:

* :class:`StripeBilling`, the only code that calls the Stripe API;
* :func:`handle_event`, which turns a verified webhook event into tenant state;
* :func:`report_usage`, the cron job that sends claim usage to Stripe's meter.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Any, Protocol

import stripe
from sqlalchemy.orm import Session

from . import repositories as repo
from .db import session_scope
from .logging import log_context
from .models import Tenant
from .plans import PLANS, next_period
from .settings import get_settings

logger = logging.getLogger(__name__)

SIGNATURE_TOLERANCE_SECONDS = 300
# Stripe rejects meter events older than 35 days; stay inside that.
REPORT_LOOKBACK_DAYS = 30
# Subscription states in which the customer is entitled to the plan.
_ENTITLED = {"active", "trialing", "past_due"}
_ENDED = {"canceled", "unpaid", "incomplete_expired"}


class BillingError(Exception):
    """Stripe refused or could not be reached. The message is safe to show."""


def base_lookup_key(plan: str) -> str:
    return f"pm_{plan}_base"


def claims_lookup_key(plan: str) -> str:
    return f"pm_{plan}_claims"


def plan_for_lookup_key(lookup_key: str | None) -> str | None:
    for plan in PLANS:
        if lookup_key in (base_lookup_key(plan), claims_lookup_key(plan)):
            return plan
    return None


def self_serve_plans() -> list[str]:
    return [name for name, limits in PLANS.items() if limits.self_serve]


class Billing(Protocol):
    """What the service needs from a payment provider."""

    def create_customer(self, tenant: Tenant) -> str: ...

    def checkout_url(self, tenant: Tenant, customer_id: str, plan: str) -> str: ...

    def portal_url(self, customer_id: str) -> str: ...

    def subscription(self, subscription_id: str) -> dict[str, Any]: ...

    def report_claims(
        self, customer_id: str, quantity: int, *, identifier: str, timestamp: datetime
    ) -> None: ...


class StripeBilling:
    def __init__(
        self,
        secret_key: str,
        *,
        api_base: str | None = None,
        meter_event_name: str = "pm_claims",
        return_url: str = "http://localhost:8000/",
    ) -> None:
        self._client = stripe.StripeClient(
            secret_key,
            base_addresses={"api": api_base} if api_base else None,
            max_network_retries=2,
        )
        self._meter_event_name = meter_event_name
        self._return_url = return_url

    # -- customers and sessions ------------------------------------------

    def create_customer(self, tenant: Tenant) -> str:
        with _translate():
            customer = self._client.v1.customers.create(
                params={"name": tenant.name, "metadata": {"tenant_id": str(tenant.id)}},
                # One customer per tenant even if two requests race.
                options={"idempotency_key": f"pm-customer-{tenant.id}"},
            )
        return str(customer.id)

    def _price_ids(self, plan: str) -> tuple[str, str]:
        keys = [base_lookup_key(plan), claims_lookup_key(plan)]
        with _translate():
            prices = self._client.v1.prices.list(params={"lookup_keys": keys, "active": True})
        by_key = {p.lookup_key: str(p.id) for p in prices.data}
        missing = [k for k in keys if k not in by_key]
        if missing:
            raise BillingError(
                f"Stripe has no active price for {', '.join(missing)}; run 'pm-admin stripe-setup'"
            )
        return by_key[keys[0]], by_key[keys[1]]

    def checkout_url(self, tenant: Tenant, customer_id: str, plan: str) -> str:
        base_price, claims_price = self._price_ids(plan)
        metadata = {"tenant_id": str(tenant.id), "plan": plan}
        # Bill on the first of the month, UTC, so Stripe's usage period is the
        # same period the quota and /v1/usage count in. The first invoice is
        # prorated by Stripe.
        today = datetime.now(UTC).date()
        anchor = datetime.combine(
            next_period(today.replace(day=1)), datetime.min.time(), tzinfo=UTC
        )
        with _translate():
            session = self._client.v1.checkout.sessions.create(
                params={
                    "mode": "subscription",
                    "customer": customer_id,
                    "client_reference_id": str(tenant.id),
                    "line_items": [
                        {"price": base_price, "quantity": 1},
                        {"price": claims_price},  # metered: Stripe forbids a quantity
                    ],
                    "metadata": metadata,
                    "subscription_data": {
                        "metadata": metadata,
                        "billing_cycle_anchor": int(anchor.timestamp()),
                    },
                    "success_url": self._return_url,
                    "cancel_url": self._return_url,
                }
            )
        if not session.url:
            raise BillingError("Stripe did not return a checkout URL")
        return str(session.url)

    def portal_url(self, customer_id: str) -> str:
        with _translate():
            session = self._client.v1.billing_portal.sessions.create(
                params={"customer": customer_id, "return_url": self._return_url}
            )
        return str(session.url)

    def subscription(self, subscription_id: str) -> dict[str, Any]:
        with _translate():
            sub = self._client.v1.subscriptions.retrieve(subscription_id)
        return dict(sub.to_dict())

    # -- metered usage ----------------------------------------------------

    def report_claims(
        self, customer_id: str, quantity: int, *, identifier: str, timestamp: datetime
    ) -> None:
        try:
            self._client.v1.billing.meter_events.create(
                params={
                    "event_name": self._meter_event_name,
                    "payload": {"stripe_customer_id": customer_id, "value": str(quantity)},
                    "identifier": identifier,
                    "timestamp": int(timestamp.timestamp()),
                }
            )
        except stripe.InvalidRequestError as exc:
            # Stripe has this identifier already: an earlier attempt got
            # through and only our bookkeeping was lost. That is success.
            if "identifier" in str(exc).lower() and "already" in str(exc).lower():
                return
            raise BillingError(_safe_message(exc)) from exc
        except stripe.StripeError as exc:
            raise BillingError(_safe_message(exc)) from exc

    # -- one-off setup ----------------------------------------------------

    def setup(self) -> dict[str, str]:
        """Create the meter, products and prices. Safe to run again."""
        created: dict[str, str] = {}
        with _translate():
            meters = self._client.v1.billing.meters.list(params={"status": "active", "limit": 100})
            meter = next((m for m in meters.data if m.event_name == self._meter_event_name), None)
            if meter is None:
                meter = self._client.v1.billing.meters.create(
                    params={
                        "display_name": "Claims processed",
                        "event_name": self._meter_event_name,
                        "default_aggregation": {"formula": "sum"},
                    }
                )
            created["meter"] = str(meter.id)

            wanted = [
                k for p in self_serve_plans() for k in (base_lookup_key(p), claims_lookup_key(p))
            ]
            existing = {
                p.lookup_key: str(p.id)
                for p in self._client.v1.prices.list(
                    params={"lookup_keys": wanted, "active": True}
                ).data
            }
            for plan in self_serve_plans():
                limits = PLANS[plan]
                assert limits.price_cents and limits.overage_cents_per_1k is not None
                assert limits.claims_per_month is not None
                Decimal(limits.overage_cents_per_1k) / 1000
                product_name = f"provenance-miner {plan.capitalize()}"
                base_key, claims_key = base_lookup_key(plan), claims_lookup_key(plan)
                if base_key not in existing:
                    price = self._client.v1.prices.create(
                        params={
                            "currency": "usd",
                            "unit_amount": limits.price_cents,
                            "recurring": {"interval": "month"},
                            "lookup_key": base_key,
                            "product_data": {"name": product_name},
                        }
                    )
                    existing[base_key] = str(price.id)
                if claims_key not in existing:
                    price = self._client.v1.prices.create(
                        params={
                            "currency": "usd",
                            "billing_scheme": "tiered",
                            "tiers_mode": "graduated",
                            "tiers": [
                                {"up_to": limits.claims_per_month, "unit_amount": 0},
                                {
                                    "up_to": "inf",
                                    # cents per claim; 40 cents per 1k is 0.04
                                    "unit_amount_decimal": Decimal(limits.overage_cents_per_1k)
                                    / 1000,
                                },
                            ],
                            "recurring": {
                                "interval": "month",
                                "usage_type": "metered",
                                "meter": created["meter"],
                            },
                            "lookup_key": claims_key,
                            "product_data": {"name": f"{product_name} claims"},
                        }
                    )
                    existing[claims_key] = str(price.id)
                created[base_key] = existing[base_key]
                created[claims_key] = existing[claims_key]
        return created


def _safe_message(exc: stripe.StripeError) -> str:
    return exc.user_message or "the payment provider could not complete the request"


class _translate:
    """Turn Stripe SDK errors into :class:`BillingError`, logging the detail."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type: object, exc: BaseException | None, tb: object) -> None:
        if isinstance(exc, stripe.StripeError):
            logger.warning("stripe call failed", extra={"stripe_error": str(exc)})
            raise BillingError(_safe_message(exc)) from exc


@lru_cache
def get_billing() -> StripeBilling | None:
    """The Stripe gateway, or None when no secret key is configured."""
    settings = get_settings()
    if not settings.stripe_secret_key:
        return None
    return StripeBilling(
        settings.stripe_secret_key,
        api_base=settings.stripe_api_base,
        meter_event_name=settings.stripe_meter_event_name,
        return_url=settings.billing_return_url,
    )


# -- webhooks ---------------------------------------------------------------


class SignatureError(Exception):
    pass


def sign_payload(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    """A ``Stripe-Signature`` header value for ``payload``. Used by the tests."""
    ts = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def verify_event(payload: bytes, header: str | None, secret: str) -> dict[str, Any]:
    """Check Stripe's signature over the raw body and return the event."""
    if not header:
        raise SignatureError("missing Stripe-Signature header")
    parts = [item.partition("=") for item in header.split(",")]
    timestamps = [value for name, _, value in parts if name.strip() == "t"]
    signatures = [value for name, _, value in parts if name.strip() == "v1"]
    if not timestamps or not signatures or not timestamps[0].isdigit():
        raise SignatureError("malformed Stripe-Signature header")
    ts = int(timestamps[0])
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, candidate) for candidate in signatures):
        raise SignatureError("signature does not match")
    if abs(time.time() - ts) > SIGNATURE_TOLERANCE_SECONDS:
        raise SignatureError("signature timestamp is outside the tolerance window")
    try:
        event = json.loads(payload)
    except ValueError as exc:
        raise SignatureError("body is not JSON") from exc
    if not isinstance(event, dict) or not event.get("id") or not event.get("type"):
        raise SignatureError("body is not a Stripe event")
    return event


def _id(value: Any) -> str | None:
    """Stripe sends related objects either as an id or expanded."""
    if isinstance(value, dict):
        value = value.get("id")
    return value if isinstance(value, str) and value else None


def _plan_of(subscription: dict[str, Any]) -> str | None:
    items = (subscription.get("items") or {}).get("data") or []
    for item in items:
        plan = plan_for_lookup_key((item.get("price") or {}).get("lookup_key"))
        if plan:
            return plan
    plan = (subscription.get("metadata") or {}).get("plan")
    return plan if plan in self_serve_plans() else None


def _tenant_for(session: Session, obj: dict[str, Any]) -> Tenant | None:
    customer = _id(obj.get("customer"))
    if customer:
        tenant = repo.billing.find_tenant_by_customer(session, customer)
        if tenant is not None:
            return tenant
    # Checkout sessions and subscriptions we created carry the tenant id.
    reference = obj.get("client_reference_id") or (obj.get("metadata") or {}).get("tenant_id")
    try:
        tenant_id = uuid.UUID(str(reference))
    except ValueError:
        return None
    tenant = repo.tenants.get(session, tenant_id)
    if tenant is not None and customer and tenant.stripe_customer_id is None:
        repo.billing.set_customer(session, tenant.id, customer)
    return tenant


def _sync_subscription(session: Session, tenant: Tenant, subscription: dict[str, Any]) -> str:
    sub_id = _id(subscription)
    status = subscription.get("status")
    current = tenant.stripe_subscription_id
    if status in _ENDED:
        # An old subscription ending must not cancel the one that replaced it.
        if current is None or current == sub_id:
            repo.billing.downgrade_to_free(session, tenant.id)
            return "downgraded to free"
        return "ignored: not the current subscription"
    if status not in _ENTITLED or sub_id is None:
        return f"ignored: subscription is {status}"
    plan = _plan_of(subscription)
    if plan is None:
        logger.error("subscription has no recognisable plan", extra={"subscription": sub_id})
        return "ignored: unknown plan"
    repo.billing.apply_subscription(session, tenant.id, plan=plan, subscription_id=sub_id)
    if status == "past_due":
        repo.billing.mark_past_due(session, tenant.id, datetime.now(UTC))
    else:
        repo.billing.mark_paid(session, tenant.id)
    return f"plan set to {plan}"


def handle_event(
    session: Session,
    event: dict[str, Any],
    fetch_subscription: Callable[[str], dict[str, Any]] | None = None,
) -> str:
    """Apply one verified Stripe event. Returns a short outcome for the log.

    Idempotent: a redelivered event is recognised by id and skipped. Stripe
    does not deliver in order, so subscription events are not trusted for
    their content; the subscription is re-read from Stripe when
    ``fetch_subscription`` is given, and the current state is applied.
    """
    event_id, event_type = str(event["id"]), str(event["type"])
    if not repo.billing.claim_event(session, event_id, event_type):
        return "duplicate"
    obj = (event.get("data") or {}).get("object") or {}
    if not isinstance(obj, dict):
        return "ignored: no object"

    if event_type.startswith("customer.subscription.") or (
        event_type == "checkout.session.completed" and obj.get("mode") == "subscription"
    ):
        tenant = _tenant_for(session, obj)
        if tenant is None:
            return "ignored: unknown customer"
        with log_context(tenant_id=str(tenant.id)):
            if event_type == "checkout.session.completed":
                sub_id = _id(obj.get("subscription"))
                if sub_id is None or fetch_subscription is None:
                    return "customer linked"
                subscription = fetch_subscription(sub_id)
            else:
                sub_id = _id(obj)
                subscription = fetch_subscription(sub_id) if fetch_subscription and sub_id else obj
            return _sync_subscription(session, tenant, subscription)

    if event_type in ("invoice.payment_failed", "invoice.paid", "invoice.payment_succeeded"):
        tenant = _tenant_for(session, obj)
        if tenant is None:
            return "ignored: unknown customer"
        if event_type == "invoice.payment_failed":
            # A late failure for a subscription that is already gone would
            # leave a free tenant locked out with nothing left to pay.
            if tenant.stripe_subscription_id is None:
                return "ignored: no subscription"
            repo.billing.mark_past_due(session, tenant.id, datetime.now(UTC))
            return "marked past_due"
        repo.billing.mark_paid(session, tenant.id)
        return "marked paid"

    return "ignored: unhandled type"


# -- usage reporting ----------------------------------------------------------


@dataclass
class ReportSummary:
    tenants: int = 0
    reports: int = 0
    claims: int = 0
    failed: int = 0


def report_usage(billing: Billing, *, now: datetime | None = None) -> ReportSummary:
    """Send claim usage that Stripe has not seen yet. Run from cron.

    Two phases per tenant, each in its own transaction. First the unreported
    usage is written to the ``usage_reports`` outbox under the tenant lock.
    Then each outbox row is sent with its stored identifier and stamped. A
    crash between the two leaves a row that the next run re-sends; Stripe
    deduplicates on the identifier, so usage is neither lost nor counted twice.
    """
    moment = now or datetime.now(UTC)
    since = moment - timedelta(days=REPORT_LOOKBACK_DAYS)
    summary = ReportSummary()
    with session_scope() as session:
        tenant_ids = repo.billing.billable_tenant_ids(session)

    for tenant_id in tenant_ids:
        summary.tenants += 1
        with log_context(tenant_id=str(tenant_id)):
            with session_scope() as session:
                repo.tenants.lock(session, tenant_id)
                repo.billing.stage_reports(session, tenant_id, since=since)
            with session_scope() as session:
                pending = repo.billing.pending_reports(session, tenant_id)
            for report in pending:
                # Keep the event inside its own billing month even if the
                # last usage row was written a moment after midnight.
                period_end = datetime.combine(
                    next_period(report.period), datetime.min.time(), tzinfo=UTC
                )
                try:
                    billing.report_claims(
                        report.customer_id,
                        report.quantity,
                        identifier=report.identifier,
                        timestamp=min(report.event_timestamp, period_end - timedelta(seconds=1)),
                    )
                except BillingError:
                    summary.failed += 1
                    logger.exception("usage report failed", extra={"report_id": report.id})
                    continue
                with session_scope() as session:
                    repo.billing.mark_reported(session, tenant_id, report.id)
                summary.reports += 1
                summary.claims += report.quantity
                logger.info(
                    "usage reported",
                    extra={"report_id": report.id, "claims": report.quantity},
                )
    return summary
