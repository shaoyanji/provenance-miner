# Decisions

Judgement calls made while building M1 and M2, where `docs/SAAS-SPEC.md` was
silent or ambiguous. One line of reasoning each.

## Repository layout

1. **A third package, `packages/common` (`pmcloud`), holds everything the API and worker share** (models, repositories, settings, storage, queue, SSRF guard, logging). The alternative was the worker importing from the API or duplicating the schema; both rot.
2. **`packages/core` is the library moved with `git mv`, byte-for-byte.** Its `pyproject.toml`, `Makefile` and `examples/` moved with it so its tests and CLI docs keep working unchanged; the root `Makefile` is new and owns `up/down/test/migrate/lint`.
3. **Service code requires Python 3.11+; the library stays 3.10+ and dependency-free.** The services are deployed as containers on 3.12, so there is nothing to gain from 3.10 there; the library's support matrix is a public promise.
4. **Tests that need the stack live in the root `tests/`, not split per app.** Almost every app test crosses the API → queue → worker boundary; splitting them by app would mean duplicating the fixtures.

## Infrastructure

5. **MinIO runs from `cgr.dev/chainguard/minio:latest`, not `minio/minio`.** The official `minio/minio` image is no longer pullable from Docker Hub or quay.io; Chainguard's is a maintained build of the same server. It only publishes `latest` for free, so the tag is unpinned - pin a digest before relying on it beyond local dev and CI.
6. **Migrations and bucket creation run as a one-shot `migrate` compose service, not on API boot.** Two API replicas migrating at once is a race; a release step is the same shape as the Fly `release_command` in spec section 10.
7. **Compose falls back to local-only dev credentials when `.env` is absent.** "`docker compose up` on a clean machine" must work with zero setup; the values are throwaway, bound to 127.0.0.1, and documented as such in `.env.example`.
8. **CI also runs on pushes to `feat/**`**, so this branch is verified without needing an open PR.

## Tenancy and auth

9. **Tenants are created with an operator CLI (`pm-admin create-tenant`).** Signup is M4 (dashboard); M2 still needs a first tenant and key to exist. `POST /v1/keys` cannot bootstrap itself because it requires a key.
10. **`api_keys.prefix` is the 8 characters after `pm_live_`.** The spec says "first 8 chars, for display", but the literal first 8 are `pm_live_` for every key, which identifies nothing.
11. **A third scope, `keys`, gates `/v1/keys`; default scopes for a new key stay `{mine,read}`.** Otherwise any leaked read-only key could mint full-access keys. A key also cannot grant a scope it does not hold.
12. **`DELETE /v1/keys/{id}` is a soft revoke (sets `revoked_at`) and is idempotent.** The schema has `revoked_at`, and a revoked key must stay listed for audit.
13. **Another tenant's resource returns 404, not 403.** A 403 would confirm the id exists.
14. **Three repository functions are deliberately unscoped** - key lookup by hash, tenant creation, tenant lookup by slug - plus the health ping. They run before a tenant is known; the allowlist is explicit and a test caps its size.
15. **The "no raw query outside the repository layer" test parses the AST** rather than grepping for `session.execute`: it also catches `.scalars()`, `.query()`, `.get()` and importing `select`/`text`, and is itself tested against known-bad snippets.

## Runs

16. **The request payload (candidates, known, source URLs) is stored in object storage as `input.json`, not in Postgres.** The spec's `runs` table has no column for it ("exact schema"), `runs.config` is specified as the `PipelineConfig`, and up to 8 MB per run does not belong in a row or a Redis job.
17. **The job id is the run id.** One lookup to cancel, and re-enqueueing the same run cannot create a second job.
18. **Quota counts queued and running runs as already spent, and the check runs under a per-tenant row lock.** Otherwise a burst of concurrent submissions all pass the check before any of them bills.
19. **`claim` usage is the number of candidates the pipeline judged (accepted + rejected); `fetch` usage is one per URL fetched.** The spec names the kinds but not their quantities; rejected claims count because judging them is the work.
20. **Usage is written in the same transaction that marks the run succeeded; failed, timed-out and cancelled runs bill nothing.** A customer is never billed without a report, and with the `(run_id, kind)` unique index a retried job cannot bill twice.
21. **`quota_exceeded` is 429, `plan_required` is 402, cancelling a finished run is 409 `validation_error`.** The spec lists the codes but not their statuses; cancelling an already-cancelled run is a 200 no-op.
22. **`source.urls` requires a paid plan and is capped at 50 URLs per run.** Spec section 7 calls URL sources a paid-tier feature; the cap keeps a run inside the 300s limit at the fetcher's polite rate.
23. **The time limit is RQ's `job_timeout`.** It raises inside the job, so the run is marked `failed` with `run exceeded the hard time limit of 300s` by the same code path as any other failure.
24. **`GET /v1/runs/{id}/report` streams the bytes through the API; the run object also carries signed URLs.** `curl .../report?format=md` then returns the report itself (the definition of done), without following a redirect to a storage host the caller may not be able to reach.
25. **`GET /v1/runs` uses an opaque cursor over `(created_at, id)`.** Offset pagination skips or repeats rows while runs are being created.
26. **`webhook_url` is accepted, SSRF-validated and stored, but not delivered.** Signed webhook delivery is M5; accepting the field now keeps the request contract stable.
27. **Request rate limiting is not implemented.** It is M5 in the spec; monthly quota (M2) is. The `rate_limited` code is reserved.

## SSRF guard

28. **Checked three times: statically at the API (reject early), with DNS in the worker before fetching, and again on the socket at connect time.** Only the last one defeats DNS rebinding; the first two exist to give the customer a clear error.
29. **A hostname is refused if any of its addresses is non-public.** Mixed public/private records are what a rebinding setup looks like; failing closed costs nothing legitimate.
30. **A blocked or failed URL becomes a rejection-log entry; the run still succeeds.** One bad URL among fifty should not discard the other forty-nine, and "why did this produce nothing" is exactly what the rejection log is for.
31. **The guard is installed through `HTTPFetcher._opener`.** It is the library's transport seam and the only way to replace the opener (for pages and `robots.txt`) without modifying the library; a test fails if the default `urllib` opener is ever reached.
32. **URLs on inline candidates are not SSRF-checked.** They are citations; the worker never fetches them.
33. **The fetch cache is per tenant.** A shared cache would serve one customer's fetched page to another.

## Observability

34. **`/readyz` failure is a 503 in the standard error shape**, naming the failed dependency in `message`. "Single error shape" is taken literally.
35. **A caller-supplied `X-Request-Id` is honoured only if it matches `[A-Za-z0-9._-]{1,64}`.** It lets customers correlate, without letting them inject into logs or headers.

## Billing (M3)

36. **Each paid plan is one subscription with two prices: a flat licensed price and a graduated metered price on the claims meter** (first N claims at 0, the rest at the overage rate). This lets Stripe compute overage from raw usage, so we report totals and never do invoice arithmetic ourselves.
37. **Prices are found by lookup key (`pm_<plan>_base`, `pm_<plan>_claims`), created by `pm-admin stripe-setup`.** No Stripe price ids in config, and the same code works in test and live mode.
38. **Subscriptions are anchored to the first of the next UTC month.** The spec's quota is a calendar month; anchoring makes Stripe's invoice period and our `period` column the same thing.
39. **The plan changes only when a webhook says so, never on the checkout redirect.** A redirect proves nothing about payment.
40. **Webhook handlers re-fetch the subscription from Stripe instead of trusting the event body.** Stripe does not guarantee delivery order; the fetch makes a stale event harmless.
41. **Webhook events are deduplicated by event id in a `stripe_events` table, claimed in the same transaction as their effect.** A failed handler rolls the claim back so Stripe's retry is processed.
42. **The webhook signature is verified with our own HMAC check rather than the SDK helper.** It is twenty lines, has no dependency on the SDK's event model, and is tested against tampering, wrong secrets and replays (5 minute tolerance).
43. **Usage reporting is an outbox (`usage_reports`).** Unreported `usage_events` are summed into a row with a stable identifier, committed, then sent as a Stripe meter event with that identifier, then stamped. A crash at any point is retried with the same identifier, which Stripe deduplicates, so usage is neither lost nor double-billed.
44. **Only tenants with a live Stripe subscription are reported and only they get overage.** A paid plan granted by an operator (no subscription) keeps a hard stop at its included claims: there is nobody to invoice.
45. **The monthly run cap still applies to subscribed plans.** The spec meters claims only; runs stay a hard limit.
46. **The 7-day grace period starts at the first failed invoice and is not restarted by later failures.** Otherwise Stripe's own retries would extend it indefinitely.
47. **After the grace period only new runs are refused (402 `plan_required`).** Reports, run history, `/v1/usage` and the billing portal stay available: the customer needs them to fix the problem, and the spec says not to take data away.
48. **Any terminal subscription status (`canceled`, `unpaid`, `incomplete_expired`) downgrades to free**, not only `customer.subscription.deleted`. The Stripe customer id is kept so re-subscribing reuses it.
49. **A `billing` API-key scope guards checkout and portal.** It is not in the default scopes, so a key handed to a CI job cannot open a billing session.
50. **Without `STRIPE_SECRET_KEY` the service runs with billing off:** quotas and `/v1/usage` work, `/v1/billing/*` returns 503. `docker compose up` on a clean machine must not need a Stripe account.
51. **The daily cron is a `billing-cron` compose service looping `pm-admin report-usage`.** No new scheduler dependency; in production any cron can run the same command.
52. **`/v1/usage` reports `used`, `in_flight`, `limit` and `remaining` per meter.** Queued runs reserve quota (decision in Runs), so showing only `used` would not explain a 429.
53. **Tests use an in-memory provider for behaviour and stripe-mock for request validity.** stripe-mock checks every call against Stripe's OpenAPI spec but is stateless, so neither alone is enough. Nothing has been run against a real Stripe account.
