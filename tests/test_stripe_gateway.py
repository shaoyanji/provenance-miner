"""The real Stripe client, run against stripe-mock.

stripe-mock validates every request against Stripe's published OpenAPI spec,
so a wrong parameter name or shape fails here rather than in production. It is
stateless and returns fixtures, so behaviour is tested in ``test_billing.py``.

Start it with ``docker compose up -d stripe-mock`` (``make test`` does).
"""

from __future__ import annotations

import os
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime

import pytest

from pmcloud.billing import BillingError, StripeBilling
from pmcloud.models import Tenant

STRIPE_MOCK_URL = os.environ.get("STRIPE_MOCK_URL", "http://localhost:12111")


def _reachable() -> bool:
    try:
        urllib.request.urlopen(STRIPE_MOCK_URL, timeout=2)  # noqa: S310 - fixed local URL
    except urllib.error.HTTPError:
        return True  # it answers 401 without a key: it is up
    except OSError:
        return False
    return True


@pytest.fixture(scope="module")
def gateway() -> StripeBilling:
    if not _reachable():
        if os.environ.get("CI"):
            pytest.fail(f"stripe-mock is not reachable at {STRIPE_MOCK_URL}")
        pytest.skip("stripe-mock is not running")
    return StripeBilling("sk_test_mock", api_base=STRIPE_MOCK_URL)


@pytest.fixture
def tenant_row() -> Tenant:
    return Tenant(id=uuid.uuid4(), name="Acme", slug="acme", plan="free", status="active")


def test_setup_creates_meter_and_prices(gateway: StripeBilling) -> None:
    created = gateway.setup()
    assert created["meter"]
    for key in ("pm_starter_base", "pm_starter_claims", "pm_pro_base", "pm_pro_claims"):
        assert created[key].startswith("price_")


def test_create_customer(gateway: StripeBilling, tenant_row: Tenant) -> None:
    assert gateway.create_customer(tenant_row).startswith("cus_")


def test_checkout_fails_clearly_when_prices_are_missing(
    gateway: StripeBilling, tenant_row: Tenant
) -> None:
    # stripe-mock's fixture price has no lookup key, which is exactly what a
    # Stripe account looks like before `pm-admin stripe-setup` has been run.
    with pytest.raises(BillingError, match="stripe-setup"):
        gateway.checkout_url(tenant_row, "cus_123", "starter")


def test_checkout_session_request_is_valid(
    gateway: StripeBilling, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gateway, "_price_ids", lambda plan: ("price_base", "price_claims"))
    assert gateway.checkout_url(tenant_row, "cus_123", "pro").startswith("https://")


def test_portal_session(gateway: StripeBilling) -> None:
    assert gateway.portal_url("cus_123").startswith("https://")


def test_subscription_is_returned_as_a_plain_dict(gateway: StripeBilling) -> None:
    sub = gateway.subscription("sub_123")
    assert isinstance(sub, dict)
    assert sub["status"]
    assert "lookup_key" in sub["items"]["data"][0]["price"]


def test_report_claims(gateway: StripeBilling) -> None:
    gateway.report_claims("cus_123", 42, identifier="pm-test-1", timestamp=datetime.now(UTC))


def test_stripe_errors_become_billing_errors(tenant_row: Tenant) -> None:
    unreachable = StripeBilling("sk_test_mock", api_base="http://127.0.0.1:9")
    with pytest.raises(BillingError):
        unreachable.create_customer(tenant_row)
