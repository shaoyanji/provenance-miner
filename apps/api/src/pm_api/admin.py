"""Operator CLI (``pm-admin``).

Signup is the dashboard's job (M4). Until then this is how the first tenant and
its first API key come to exist.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence

from pmcloud import repositories as repo
from pmcloud.db import session_scope
from pmcloud.keys import ALL_SCOPES
from pmcloud.plans import PLANS
from pmcloud.storage import get_report_store


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "tenant"


def create_tenant(name: str, slug: str | None, plan: str, key_name: str) -> tuple[str, str, str]:
    """Create a tenant and its first, fully-scoped key. Returns (tenant_id, slug, key)."""
    slug = slug or _slugify(name)
    with session_scope() as session:
        if repo.tenants.find_by_slug(session, slug) is not None:
            raise SystemExit(f"a tenant with slug {slug!r} already exists")
        tenant = repo.tenants.create(session, name=name, slug=slug, plan=plan)
        _, plaintext = repo.api_keys.create(session, tenant.id, name=key_name, scopes=ALL_SCOPES)
        return str(tenant.id), slug, plaintext


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pm-admin", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    tenant = sub.add_parser("create-tenant", help="create a tenant and print its first API key")
    tenant.add_argument("--name", required=True)
    tenant.add_argument("--slug")
    tenant.add_argument("--plan", default="free", choices=sorted(PLANS))
    tenant.add_argument("--key-name", default="default")
    tenant.add_argument("--quiet", action="store_true", help="print only the API key")

    sub.add_parser("ensure-bucket", help="create the report bucket if it does not exist")

    reap = sub.add_parser(
        "reap-stale-runs",
        help="fail runs that were committed but never enqueued (they hold quota)",
    )
    reap.add_argument(
        "--older-than-seconds",
        type=int,
        default=None,
        help="defaults to settings.stale_queued_run_seconds",
    )

    sub.add_parser(
        "stripe-setup",
        help="create the Stripe meter, products and prices (safe to re-run)",
    )
    sub.add_parser(
        "report-usage",
        help="send unreported claim usage to Stripe; run from cron, hourly or daily",
    )

    args = parser.parse_args(argv)
    if args.command == "create-tenant":
        tenant_id, slug, key = create_tenant(args.name, args.slug, args.plan, args.key_name)
        if args.quiet:
            print(key)
        else:
            print(f"tenant:  {tenant_id} ({slug}, {args.plan})")
            print(f"api key: {key}")
            print("Store this key now. It is hashed at rest and cannot be shown again.")
    elif args.command == "ensure-bucket":
        get_report_store().ensure_bucket()
        print("bucket ready")
    elif args.command == "reap-stale-runs":
        from pmcloud.settings import get_settings

        threshold = args.older_than_seconds or get_settings().stale_queued_run_seconds
        with session_scope() as session:
            count = repo.runs.reap_stale_queued(session, older_than_seconds=threshold)
        print(f"failed {count} stale queued run(s) older than {threshold}s")
    elif args.command in ("stripe-setup", "report-usage"):
        from pmcloud.billing import get_billing, report_usage

        billing = get_billing()
        if billing is None:
            raise SystemExit("STRIPE_SECRET_KEY is not set")
        if args.command == "stripe-setup":
            for name, stripe_id in billing.setup().items():
                print(f"{name}: {stripe_id}")
        else:
            summary = report_usage(billing)
            print(
                f"reported {summary.claims} claim(s) in {summary.reports} report(s) "
                f"for {summary.tenants} subscribed tenant(s); {summary.failed} failed"
            )
            return 1 if summary.failed else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
