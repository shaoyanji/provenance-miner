"""Shared fixtures. These tests talk to real Postgres, Redis and MinIO.

Start them with ``docker compose up -d --wait postgres redis minio`` (``make
test`` does). Connection settings come from the environment; anything unset
falls back to the local-development values in ``.env.example``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load_env_defaults() -> None:
    for line in (ROOT / ".env.example").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name, _, value = line.partition("=")
            os.environ.setdefault(name, value)
    # A queue of our own, so a developer's running worker never steals test jobs.
    os.environ["QUEUE_NAME"] = f"runs-test-{uuid.uuid4().hex[:8]}"
    os.environ["LOG_LEVEL"] = "WARNING"
    # Not a real secret: it only signs the webhook payloads these tests build.
    os.environ["STRIPE_WEBHOOK_SECRET"] = "whsec_test_only"
    # The API tests use an in-memory provider; no test may reach real Stripe.
    os.environ.pop("STRIPE_SECRET_KEY", None)


_load_env_defaults()

from fastapi.testclient import TestClient  # noqa: E402
from rq import Worker  # noqa: E402

from pm_api.admin import create_tenant  # noqa: E402
from pm_api.main import create_app  # noqa: E402
from pmcloud.db import session_scope  # noqa: E402
from pmcloud.queue import get_queue, get_redis  # noqa: E402
from pmcloud.storage import get_report_store  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _stack() -> Iterator[None]:
    """Migrate the real database and create the bucket, once per test session."""
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT / "apps" / "api",
        check=True,
        capture_output=True,
    )
    get_report_store().ensure_bucket()
    yield
    get_queue().delete(delete_jobs=True)


@dataclass(frozen=True)
class TenantHandle:
    id: uuid.UUID
    key: str

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(), raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def make_tenant() -> Callable[..., TenantHandle]:
    def make(plan: str = "free") -> TenantHandle:
        slug = f"t-{uuid.uuid4().hex[:12]}"
        tenant_id, _, key = create_tenant(f"Tenant {slug}", slug, plan, "default")
        return TenantHandle(uuid.UUID(tenant_id), key)

    return make


@pytest.fixture
def tenant(make_tenant: Callable[..., TenantHandle]) -> TenantHandle:
    return make_tenant()


@pytest.fixture
def work() -> Callable[[], None]:
    """Run a real RQ worker over the real queue until it is empty."""

    def run() -> None:
        Worker([get_queue()], connection=get_redis()).work(burst=True, logging_level="WARNING")

    return run


@pytest.fixture
def db():
    with session_scope() as session:
        yield session


CANDIDATES = [
    {
        "claim": "QuantumScape shipped B-sample solid state battery cells to automakers in 2024.",
        "url": "https://www.reuters.com/technology/quantumscape-b-sample",
        "publisher": "Reuters",
        "published_at": "2024-10-01",
        "excerpt": "QuantumScape shipped B-sample solid state battery cells to automakers.",
    },
    {
        "claim": "Toyota plans to launch solid state battery vehicles by 2027.",
        "url": "https://www.ft.com/content/toyota-solid-state",
        "publisher": "Financial Times",
        "excerpt": "Toyota plans to launch solid state battery vehicles by 2027.",
    },
    {
        # Same claim as the first: must land in the rejection log as a duplicate.
        "claim": "QuantumScape shipped B-sample solid state battery cells to automakers in 2024.",
        "url": "https://www.reuters.com/technology/quantumscape-b-sample",
    },
]


@pytest.fixture
def mine_body() -> dict:
    return {"query": "solid state battery", "candidates": [dict(c) for c in CANDIDATES]}


WEBHOOK_SECRET = os.environ["STRIPE_WEBHOOK_SECRET"]


class FakeBilling:
    """An in-memory payment provider that records what it was asked to do."""

    def __init__(self) -> None:
        self.customers: list[str] = []
        self.checkouts: list[tuple[str, str]] = []
        self.subscriptions: dict[str, dict] = {}
        self.meter_events: dict[str, tuple[str, int]] = {}
        self.fail_reports = False

    def create_customer(self, tenant) -> str:
        customer_id = f"cus_{uuid.uuid4().hex[:14]}"
        self.customers.append(customer_id)
        return customer_id

    def checkout_url(self, tenant, customer_id: str, plan: str) -> str:
        self.checkouts.append((customer_id, plan))
        return f"https://checkout.stripe.test/{customer_id}/{plan}"

    def portal_url(self, customer_id: str) -> str:
        return f"https://portal.stripe.test/{customer_id}"

    def subscription(self, subscription_id: str) -> dict:
        return self.subscriptions[subscription_id]

    def report_claims(self, customer_id: str, quantity: int, *, identifier: str, timestamp) -> None:
        from pmcloud.billing import BillingError

        if self.fail_reports:
            raise BillingError("stripe is down")
        # Stripe deduplicates on the identifier; so does the fake.
        self.meter_events.setdefault(identifier, (customer_id, quantity))

    def claims_for(self, customer_id: str) -> int:
        return sum(q for c, q in self.meter_events.values() if c == customer_id)


@pytest.fixture
def billing(client: TestClient) -> FakeBilling:
    from pmcloud.billing import get_billing

    fake = FakeBilling()
    client.app.dependency_overrides[get_billing] = lambda: fake
    return fake
