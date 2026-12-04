from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool

from pmcloud import repositories as repo
from pmcloud.billing import (
    Billing,
    BillingError,
    SignatureError,
    get_billing,
    handle_event,
    verify_event,
)
from pmcloud.db import session_scope
from pmcloud.settings import get_settings

from ..deps import CanManageBilling, SessionDep
from ..errors import ApiError
from ..schemas import BillingUrl, CheckoutRequest

logger = logging.getLogger(__name__)
router = APIRouter(tags=["billing"])


def _not_configured() -> ApiError:
    return ApiError("internal_error", "billing is not configured on this deployment", status=503)


def require_billing(billing: Annotated[Billing | None, Depends(get_billing)]) -> Billing:
    if billing is None:
        raise _not_configured()
    return billing


BillingDep = Annotated[Billing, Depends(require_billing)]


def _provider_error(exc: BillingError) -> ApiError:
    return ApiError("internal_error", f"billing provider error: {exc}", status=502)


@router.post("/v1/billing/checkout", response_model=BillingUrl)
def start_checkout(
    body: CheckoutRequest, principal: CanManageBilling, session: SessionDep, billing: BillingDep
) -> BillingUrl:
    """A Stripe Checkout URL that subscribes this tenant to a paid plan.

    The plan changes when Stripe's webhook confirms payment, not here.
    """
    # Serialise, so two concurrent requests cannot create two Stripe customers.
    tenant = repo.tenants.lock(session, principal.tenant.id)
    if tenant is None:
        raise ApiError("not_found", "tenant not found")
    if tenant.stripe_subscription_id is not None:
        raise ApiError(
            "validation_error",
            f"this account already has a subscription ({tenant.plan}); "
            "change or cancel it through POST /v1/billing/portal",
            status=409,
        )
    try:
        customer_id = tenant.stripe_customer_id
        if customer_id is None:
            customer_id = billing.create_customer(tenant)
            repo.billing.set_customer(session, tenant.id, customer_id)
            session.commit()
        url = billing.checkout_url(tenant, customer_id, body.plan)
    except BillingError as exc:
        raise _provider_error(exc) from None
    logger.info("checkout started", extra={"plan": body.plan})
    return BillingUrl(url=url)


@router.post("/v1/billing/portal", response_model=BillingUrl)
def open_portal(principal: CanManageBilling, billing: BillingDep) -> BillingUrl:
    """A Stripe customer-portal URL: payment method, invoices, plan changes, cancel."""
    customer_id = principal.tenant.stripe_customer_id
    if customer_id is None:
        raise ApiError(
            "validation_error",
            "this account has no billing profile yet; start with POST /v1/billing/checkout",
            status=409,
        )
    try:
        return BillingUrl(url=billing.portal_url(customer_id))
    except BillingError as exc:
        raise _provider_error(exc) from None


def _apply(event: dict, billing: Billing | None) -> str:  # type: ignore[type-arg]
    with session_scope() as session:
        return handle_event(session, event, billing.subscription if billing else None)


@router.post("/webhooks/stripe", include_in_schema=False)
async def stripe_webhook(
    request: Request, billing: Annotated[Billing | None, Depends(get_billing)]
) -> dict[str, str]:
    """Stripe's event feed. Authenticated by signature, not by API key."""
    secret = get_settings().stripe_webhook_secret
    if not secret:
        raise _not_configured()
    try:
        event = verify_event(await request.body(), request.headers.get("stripe-signature"), secret)
    except SignatureError as exc:
        raise ApiError("unauthorized", f"invalid webhook signature: {exc}") from None
    try:
        outcome = await run_in_threadpool(_apply, event, billing)
    except BillingError as exc:
        # Nothing was committed; a 5xx makes Stripe redeliver.
        raise _provider_error(exc) from None
    logger.info(
        "stripe event",
        extra={"event_id": event["id"], "event_type": event["type"], "outcome": outcome},
    )
    return {"status": "ok", "outcome": outcome}
