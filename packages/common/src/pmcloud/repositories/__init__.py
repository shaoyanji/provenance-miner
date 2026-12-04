"""The repository layer: the only place that builds database queries.

Tenancy is enforced here and nowhere else. Every function takes ``tenant_id``
as a required argument and puts it in the ``WHERE`` clause, so a route handler
or a job cannot forget it — it has no way to query without one.

The exceptions are listed in :data:`UNSCOPED` and are exactly the operations
that cannot have a tenant yet: resolving an API key to its tenant, creating a
tenant, and the readiness ping. ``tests/test_architecture.py`` fails if a query
is written outside this package or if a function here drops ``tenant_id``.
"""

from . import api_keys, billing, health, runs, tenants, usage

# module.function names allowed to run without a tenant_id.
UNSCOPED = frozenset(
    {
        "api_keys.find_active_by_hash",
        "tenants.create",
        "tenants.find_by_slug",
        "health.ping",
        # The stale-run reaper is cross-tenant by definition: it sweeps every
        # tenant's orphaned queued runs. It cannot take a tenant_id because it
        # does not know which tenants are affected until it looks.
        "runs.reap_stale_queued",
        # Stripe webhooks name a customer, not a tenant, and are deduplicated
        # before any tenant is resolved. The usage reporter walks every
        # subscribed tenant, then does all its work through scoped functions.
        "billing.find_tenant_by_customer",
        "billing.claim_event",
        "billing.billable_tenant_ids",
    }
)

__all__ = ["UNSCOPED", "api_keys", "billing", "health", "runs", "tenants", "usage"]
