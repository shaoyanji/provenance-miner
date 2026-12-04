"""M3: usage, quota with overage, Stripe checkout/portal, webhooks, usage reporting."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from pmcloud import repositories as repo
from pmcloud.billing import SignatureError, report_usage, sign_payload, verify_event
from pmcloud.db import session_scope
from pmcloud.plans import PLANS, billing_period

from .conftest import WEBHOOK_SECRET, FakeBilling, TenantHandle

# -- helpers ------------------------------------------------------------------


def _tenant(tenant_id: uuid.UUID):
    with session_scope() as session:
        return repo.tenants.get(session, tenant_id)


def _subscription(
    customer: str, plan: str = "starter", status: str = "active", sub_id: str | None = None
) -> dict:
    return {
        "id": sub_id or f"sub_{uuid.uuid4().hex[:14]}",
        "object": "subscription",
        "customer": customer,
        "status": status,
        "metadata": {},
        "items": {"data": [{"price": {"lookup_key": f"pm_{plan}_base"}}]},
    }


def _send(client: TestClient, event_type: str, obj: dict, event_id: str | None = None):
    payload = json.dumps(
        {
            "id": event_id or f"evt_{uuid.uuid4().hex}",
            "type": event_type,
            "data": {"object": obj},
        }
    ).encode()
    return client.post(
        "/webhooks/stripe",
        content=payload,
        headers={"Stripe-Signature": sign_payload(payload, WEBHOOK_SECRET)},
    )


@pytest.fixture
def subscribe(
    client: TestClient, billing: FakeBilling, make_tenant: Callable[..., TenantHandle]
) -> Callable[..., tuple[TenantHandle, str, dict]]:
    """A tenant taken through checkout and the subscription webhook."""

    def run(plan: str = "starter") -> tuple[TenantHandle, str, dict]:
        tenant = make_tenant()
        r = client.post("/v1/billing/checkout", json={"plan": plan}, headers=tenant.auth)
        assert r.status_code == 200, r.text
        customer = billing.customers[-1]
        sub = _subscription(customer, plan)
        billing.subscriptions[sub["id"]] = sub
        assert _send(client, "customer.subscription.created", sub).status_code == 200
        return tenant, customer, sub

    return run


def _add_usage(tenant_id: uuid.UUID, claims: int, when: datetime | None = None) -> None:
    """Bill ``claims`` to a tenant through a real, finished run."""
    with session_scope() as session:
        run = repo.runs.create(
            session,
            tenant_id,
            run_id=uuid.uuid4(),
            api_key_id=None,
            query="q",
            config={},
            input_count=claims,
        )
        repo.runs.mark_cancelled(session, tenant_id, run.id)
        repo.usage.record(
            session,
            tenant_id,
            run_id=run.id,
            kind="claim",
            quantity=claims,
            period=billing_period(when),
        )
        repo.usage.record(
            session, tenant_id, run_id=run.id, kind="run", quantity=1, period=billing_period(when)
        )


# -- GET /v1/usage --------------------------------------------------------------


def test_usage_reports_the_period_against_plan_limits(
    client: TestClient, tenant: TenantHandle, mine_body: dict, work: Callable[[], None]
) -> None:
    before = client.get("/v1/usage", headers=tenant.auth).json()
    assert before["plan"] == "free"
    assert before["runs"] == {"used": 0, "in_flight": 0, "limit": 100, "remaining": 100}
    assert before["claims"]["limit"] == 5000
    assert before["claims"]["overage_billed"] is False
    assert before["period"] == billing_period().isoformat()

    assert client.post("/v1/mine", json=mine_body, headers=tenant.auth).status_code == 201
    queued = client.get("/v1/usage", headers=tenant.auth).json()
    assert queued["runs"]["in_flight"] == 1
    assert queued["claims"]["in_flight"] == 3
    assert queued["claims"]["remaining"] == 4997

    work()
    after = client.get("/v1/usage", headers=tenant.auth).json()
    assert after["runs"] == {"used": 1, "in_flight": 0, "limit": 100, "remaining": 99}
    assert after["claims"]["used"] == 3
    assert after["claims"]["overage"] == 0


def test_usage_requires_auth_and_is_tenant_scoped(
    client: TestClient, make_tenant: Callable[..., TenantHandle]
) -> None:
    assert client.get("/v1/usage").status_code == 401
    a, b = make_tenant(), make_tenant()
    _add_usage(a.id, 40)
    assert client.get("/v1/usage", headers=a.auth).json()["claims"]["used"] == 40
    assert client.get("/v1/usage", headers=b.auth).json()["claims"]["used"] == 0


# -- quota and overage ----------------------------------------------------------


def test_free_tier_is_a_hard_stop_never_a_bill(
    client: TestClient, tenant: TenantHandle, mine_body: dict
) -> None:
    _add_usage(tenant.id, 4_999)
    r = client.post("/v1/mine", json=mine_body, headers=tenant.auth)
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "quota_exceeded"


def test_subscribed_plan_bills_overage_instead_of_stopping(
    client: TestClient, subscribe: Callable[..., tuple], mine_body: dict
) -> None:
    tenant, _, _ = subscribe("starter")
    _add_usage(tenant.id, PLANS["starter"].claims_per_month + 500)
    r = client.post("/v1/mine", json=mine_body, headers=tenant.auth)
    assert r.status_code == 201, r.text
    usage = client.get("/v1/usage", headers=tenant.auth).json()
    assert usage["claims"]["overage"] == 500
    assert usage["claims"]["overage_billed"] is True
    assert usage["claims"]["overage_cents_per_1k"] == 40
    assert usage["claims"]["remaining"] is None


def test_paid_plan_without_a_subscription_keeps_the_hard_stop(
    client: TestClient, make_tenant: Callable[..., TenantHandle], mine_body: dict
) -> None:
    tenant = make_tenant("starter")  # granted by an operator; nobody to invoice
    _add_usage(tenant.id, PLANS["starter"].claims_per_month)
    r = client.post("/v1/mine", json=mine_body, headers=tenant.auth)
    assert r.status_code == 429


def test_run_cap_still_applies_to_subscribed_plans(
    client: TestClient, subscribe: Callable[..., tuple], mine_body: dict
) -> None:
    tenant, _, _ = subscribe("starter")
    with session_scope() as session:
        run = repo.runs.create(
            session,
            tenant.id,
            run_id=uuid.uuid4(),
            api_key_id=None,
            query="q",
            config={},
            input_count=0,
        )
        repo.runs.mark_cancelled(session, tenant.id, run.id)
        repo.usage.record(
            session,
            tenant.id,
            run_id=run.id,
            kind="run",
            quantity=PLANS["starter"].runs_per_month,
            period=billing_period(),
        )
    assert client.post("/v1/mine", json=mine_body, headers=tenant.auth).status_code == 429


# -- checkout and portal ----------------------------------------------------------


def test_checkout_creates_one_customer_and_returns_a_url(
    client: TestClient, billing: FakeBilling, tenant: TenantHandle
) -> None:
    r = client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=tenant.auth)
    assert r.status_code == 200
    assert r.json()["url"].endswith("/pro")
    # The plan does not change until Stripe confirms payment.
    assert _tenant(tenant.id).plan == "free"

    client.post("/v1/billing/checkout", json={"plan": "starter"}, headers=tenant.auth)
    assert len(billing.customers) == 1
    assert _tenant(tenant.id).stripe_customer_id == billing.customers[0]


@pytest.mark.parametrize("plan", ["free", "enterprise", "gold"])
def test_checkout_rejects_plans_that_cannot_be_bought(
    client: TestClient, billing: FakeBilling, tenant: TenantHandle, plan: str
) -> None:
    r = client.post("/v1/billing/checkout", json={"plan": plan}, headers=tenant.auth)
    assert r.status_code == 422
    assert not billing.customers


def test_checkout_refuses_a_second_subscription(
    client: TestClient, subscribe: Callable[..., tuple]
) -> None:
    tenant, _, _ = subscribe()
    r = client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=tenant.auth)
    assert r.status_code == 409
    assert "portal" in r.json()["error"]["message"]


def test_portal_needs_a_billing_profile(
    client: TestClient, billing: FakeBilling, tenant: TenantHandle, subscribe: Callable[..., tuple]
) -> None:
    assert client.post("/v1/billing/portal", headers=tenant.auth).status_code == 409
    subscribed, customer, _ = subscribe()
    r = client.post("/v1/billing/portal", headers=subscribed.auth)
    assert r.status_code == 200
    assert r.json()["url"].endswith(customer)


def test_billing_needs_the_billing_scope(
    client: TestClient, billing: FakeBilling, tenant: TenantHandle
) -> None:
    key = client.post("/v1/keys", json={"name": "ci"}, headers=tenant.auth).json()["key"]
    limited = {"Authorization": f"Bearer {key}"}
    for path, body in (("/v1/billing/checkout", {"plan": "pro"}), ("/v1/billing/portal", None)):
        r = client.post(path, json=body, headers=limited)
        assert r.status_code == 403, path
    assert client.get("/v1/usage", headers=limited).status_code == 200


def test_billing_endpoints_are_off_without_a_stripe_key(
    client: TestClient, tenant: TenantHandle
) -> None:
    r = client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=tenant.auth)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "internal_error"
    # Quota and usage do not depend on Stripe.
    assert client.get("/v1/usage", headers=tenant.auth).status_code == 200


# -- webhook signature ------------------------------------------------------------


def test_webhook_rejects_unsigned_and_tampered_payloads(client: TestClient) -> None:
    payload = b'{"id": "evt_1", "type": "invoice.paid", "data": {"object": {}}}'
    good = sign_payload(payload, WEBHOOK_SECRET)
    for headers in (
        {},
        {"Stripe-Signature": "nonsense"},
        {"Stripe-Signature": sign_payload(payload, "whsec_wrong")},
        {"Stripe-Signature": sign_payload(payload, WEBHOOK_SECRET, int(time.time()) - 3600)},
    ):
        r = client.post("/webhooks/stripe", content=payload, headers=headers)
        assert r.status_code == 401, headers
        assert r.json()["error"]["code"] == "unauthorized"
    tampered = payload.replace(b"evt_1", b"evt_2")
    r = client.post("/webhooks/stripe", content=tampered, headers={"Stripe-Signature": good})
    assert r.status_code == 401


def test_verify_event_accepts_any_matching_v1_signature() -> None:
    payload = b'{"id": "evt_1", "type": "x"}'
    header = sign_payload(payload, "s") + ",v1=" + "0" * 64 + ",v0=ignored"
    assert verify_event(payload, header, "s")["id"] == "evt_1"
    with pytest.raises(SignatureError):
        verify_event(b"not json", sign_payload(b"not json", "s"), "s")


# -- webhook events ---------------------------------------------------------------


def test_subscription_created_upgrades_the_tenant(
    client: TestClient, subscribe: Callable[..., tuple]
) -> None:
    tenant, _, sub = subscribe("pro")
    row = _tenant(tenant.id)
    assert (row.plan, row.status, row.stripe_subscription_id) == ("pro", "active", sub["id"])


def test_checkout_completed_links_the_customer_and_applies_the_plan(
    client: TestClient, billing: FakeBilling, tenant: TenantHandle
) -> None:
    # The customer was created out of band: only client_reference_id names the tenant.
    sub = _subscription("cus_out_of_band_" + uuid.uuid4().hex[:8], "starter")
    billing.subscriptions[sub["id"]] = sub
    session_obj = {
        "mode": "subscription",
        "customer": sub["customer"],
        "subscription": sub["id"],
        "client_reference_id": str(tenant.id),
    }
    assert _send(client, "checkout.session.completed", session_obj).status_code == 200
    row = _tenant(tenant.id)
    assert (row.plan, row.stripe_customer_id) == ("starter", sub["customer"])


def test_plan_change_in_the_portal_is_picked_up(
    client: TestClient, billing: FakeBilling, subscribe: Callable[..., tuple]
) -> None:
    tenant, customer, sub = subscribe("starter")
    billing.subscriptions[sub["id"]] = _subscription(customer, "pro", sub_id=sub["id"])
    _send(client, "customer.subscription.updated", sub)  # stale body, fresh fetch
    assert _tenant(tenant.id).plan == "pro"


def test_a_redelivered_event_is_processed_once(
    client: TestClient, billing: FakeBilling, subscribe: Callable[..., tuple]
) -> None:
    tenant, customer, _sub = subscribe("starter")
    event_id = f"evt_{uuid.uuid4().hex}"
    first = _send(client, "invoice.payment_failed", {"customer": customer}, event_id)
    assert first.json()["outcome"] == "marked past_due"
    since = _tenant(tenant.id).past_due_since
    second = _send(client, "invoice.payment_failed", {"customer": customer}, event_id)
    assert second.status_code == 200
    assert second.json()["outcome"] == "duplicate"
    assert _tenant(tenant.id).past_due_since == since


def test_payment_failed_gives_seven_days_then_402(
    client: TestClient, subscribe: Callable[..., tuple], mine_body: dict
) -> None:
    tenant, customer, _ = subscribe("starter")
    _send(client, "invoice.payment_failed", {"customer": customer})
    row = _tenant(tenant.id)
    assert row.status == "past_due"
    assert row.plan == "starter"

    # Inside the grace period the API keeps working.
    assert client.post("/v1/mine", json=mine_body, headers=tenant.auth).status_code == 201
    usage = client.get("/v1/usage", headers=tenant.auth).json()
    ends = datetime.fromisoformat(usage["access_ends_at"])
    assert timedelta(days=6, hours=23) < ends - datetime.now(UTC) <= timedelta(days=7)

    # A second failed invoice does not restart the clock.
    with session_scope() as session:
        repo.billing.mark_paid(session, tenant.id)
        repo.billing.mark_past_due(session, tenant.id, datetime.now(UTC) - timedelta(days=8))
    _send(client, "invoice.payment_failed", {"customer": customer})

    r = client.post("/v1/mine", json=mine_body, headers=tenant.auth)
    assert r.status_code == 402
    assert r.json()["error"]["code"] == "plan_required"
    # Reads, usage and the way out all stay open.
    assert client.get("/v1/runs", headers=tenant.auth).status_code == 200
    assert client.get("/v1/usage", headers=tenant.auth).status_code == 200
    assert client.post("/v1/billing/portal", headers=tenant.auth).status_code == 200

    _send(client, "invoice.paid", {"customer": customer})
    row = _tenant(tenant.id)
    assert (row.status, row.past_due_since) == ("active", None)
    assert client.post("/v1/mine", json=mine_body, headers=tenant.auth).status_code == 201


def test_subscription_deleted_downgrades_and_keeps_the_data(
    client: TestClient,
    billing: FakeBilling,
    subscribe: Callable[..., tuple],
    mine_body: dict,
    work: Callable[[], None],
) -> None:
    tenant, customer, sub = subscribe("starter")
    run_id = client.post("/v1/mine", json=mine_body, headers=tenant.auth).json()["id"]
    work()
    _send(client, "invoice.payment_failed", {"customer": customer})

    billing.subscriptions[sub["id"]] = {**sub, "status": "canceled"}
    r = _send(client, "customer.subscription.deleted", {**sub, "status": "canceled"})
    assert r.json()["outcome"] == "downgraded to free"

    row = _tenant(tenant.id)
    assert (row.plan, row.status, row.stripe_subscription_id) == ("free", "active", None)
    assert row.stripe_customer_id == customer
    report = client.get(f"/v1/runs/{run_id}/report?format=md", headers=tenant.auth)
    assert report.status_code == 200
    assert "Rejection log" in report.text
    assert client.get("/v1/usage", headers=tenant.auth).json()["claims"]["used"] == 3


def test_an_old_subscription_ending_does_not_cancel_its_replacement(
    client: TestClient, billing: FakeBilling, subscribe: Callable[..., tuple]
) -> None:
    tenant, customer, _current = subscribe("pro")
    old = _subscription(customer, "starter", status="canceled")
    billing.subscriptions[old["id"]] = old
    r = _send(client, "customer.subscription.deleted", old)
    assert r.json()["outcome"].startswith("ignored")
    assert _tenant(tenant.id).plan == "pro"


def test_a_late_failed_invoice_cannot_lock_out_a_free_tenant(
    client: TestClient, billing: FakeBilling, tenant: TenantHandle
) -> None:
    client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=tenant.auth)
    _send(client, "invoice.payment_failed", {"customer": billing.customers[-1]})
    assert _tenant(tenant.id).status == "active"


def test_events_for_unknown_customers_and_types_are_acknowledged(client: TestClient) -> None:
    r = _send(client, "invoice.paid", {"customer": "cus_someone_else"})
    assert (r.status_code, r.json()["outcome"]) == (200, "ignored: unknown customer")
    r = _send(client, "charge.refunded", {"customer": "cus_someone_else"})
    assert (r.status_code, r.json()["outcome"]) == (200, "ignored: unhandled type")


def test_a_failed_handler_leaves_the_event_unclaimed_for_retry(
    client: TestClient, billing: FakeBilling, subscribe: Callable[..., tuple]
) -> None:
    _tenant_handle, customer, sub = subscribe("starter")
    event_id = f"evt_{uuid.uuid4().hex}"
    stored = billing.subscriptions.pop(sub["id"])  # the provider lookup now fails
    assert _send(client, "customer.subscription.updated", sub, event_id).status_code == 500
    billing.subscriptions[sub["id"]] = {**stored, "items": _subscription(customer, "pro")["items"]}
    r = _send(client, "customer.subscription.updated", sub, event_id)
    assert r.json()["outcome"] == "plan set to pro"


# -- usage reporting --------------------------------------------------------------


def test_report_usage_sends_each_claim_exactly_once(
    billing: FakeBilling, subscribe: Callable[..., tuple]
) -> None:
    tenant, customer, _ = subscribe("starter")
    _add_usage(tenant.id, 120)
    _add_usage(tenant.id, 30)

    report_usage(billing)
    assert billing.claims_for(customer) == 150

    report_usage(billing)  # nothing new: nothing sent
    assert billing.claims_for(customer) == 150

    _add_usage(tenant.id, 7)
    report_usage(billing)
    assert billing.claims_for(customer) == 157
    with session_scope() as session:
        assert repo.billing.reported_claims(session, tenant.id, billing_period()) == 157


def test_report_usage_skips_tenants_without_a_subscription(
    billing: FakeBilling, tenant: TenantHandle
) -> None:
    _add_usage(tenant.id, 50)
    report_usage(billing)
    assert not [i for i in billing.meter_events if str(tenant.id) in i]


def test_a_failed_report_is_retried_with_the_same_identifier(
    billing: FakeBilling, subscribe: Callable[..., tuple]
) -> None:
    tenant, customer, _ = subscribe("starter")
    _add_usage(tenant.id, 80)

    billing.fail_reports = True
    assert report_usage(billing).failed >= 1
    assert billing.claims_for(customer) == 0
    with session_scope() as session:
        (pending,) = repo.billing.pending_reports(session, tenant.id)

    # More usage arrives before the retry; it must not be folded into the stuck report.
    _add_usage(tenant.id, 5)
    billing.fail_reports = False
    report_usage(billing)
    assert billing.meter_events[pending.identifier] == (customer, 80)
    assert billing.claims_for(customer) == 85


def test_a_report_lost_after_stripe_accepted_it_is_not_double_counted(
    billing: FakeBilling, subscribe: Callable[..., tuple]
) -> None:
    tenant, customer, _ = subscribe("starter")
    _add_usage(tenant.id, 60)
    with session_scope() as session:
        repo.tenants.lock(session, tenant.id)
        since = datetime.now(UTC) - timedelta(days=1)
        (staged,) = repo.billing.stage_reports(session, tenant.id, since=since)
        identifier = staged.identifier
    # Stripe got the event, then the process died before stamping the row.
    billing.report_claims(customer, 60, identifier=identifier, timestamp=datetime.now(UTC))

    report_usage(billing)
    assert billing.claims_for(customer) == 60
    with session_scope() as session:
        assert repo.billing.pending_reports(session, tenant.id) == []


def test_usage_is_reported_per_billing_month(
    billing: FakeBilling, subscribe: Callable[..., tuple]
) -> None:
    tenant, customer, _ = subscribe("starter")
    last_month = datetime.now(UTC).replace(day=1) - timedelta(days=1)
    _add_usage(tenant.id, 11, when=last_month)
    _add_usage(tenant.id, 22)
    report_usage(billing)
    mine = sorted(q for c, q in billing.meter_events.values() if c == customer)
    assert mine == [11, 22]
