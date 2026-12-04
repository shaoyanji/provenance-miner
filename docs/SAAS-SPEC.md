# provenance-miner Cloud — product & architecture spec

This document is the build contract for turning the `provenance-miner` library
into a hosted SaaS product. It is written to be implemented, not admired.

Read `README.md` first for what the library already does. Everything here is
additive: the library stays dependency-free and usable on its own.

---

## 1. What we are selling

**The product:** an API that turns a stream of candidate claims into a set of
accepted, sourced, scored facts — and returns a rejection log explaining every
claim it dropped and why.

**The wedge:** every other extraction product shows you what it kept. That is
unfalsifiable. Ours shows both sides, so the output can be audited. That is the
entire pitch and every feature should serve it.

**Who buys it:**

| Segment | Pain | What they buy |
| --- | --- | --- |
| Quant / research desks | Need dated, sourced facts for models; can't trust an LLM's output | Auditable evidence feed with a rejection log |
| AI agent builders | Agents hallucinate; need grounding with citations | Grounding API with provenance chains |
| Compliance / risk | Must show *why* a fact was accepted | Immutable provenance + calibration history |

**What we are not:** a search engine, a crawler-for-hire, or a truth oracle. We
check provenance and novelty, not whether a source is correct. Say this in the
docs and the pricing page; it is a trust signal, not a limitation.

---

## 2. Architecture

```
                    ┌──────────────┐
   client ─────────▶│  API (FastAPI)│
                     └──────┬───────┘
                            │ enqueue
                     ┌──────▼───────┐
                     │  Redis queue │
                     └──────┬───────┘
                            │
              ┌─────────────▼──────────────┐
              │  Worker pool (provminer)   │
              │  fetch → extract → gates   │
              └─────────────┬──────────────┘
                            │
        ┌───────────────────┼───────────────────┐
        ▼                   ▼                   ▼
  ┌──────────┐      ┌─────────────┐     ┌─────────────┐
  │ Postgres │      │  S3 / R2    │     │   Stripe    │
  │ tenants, │      │ report blobs│     │  metered    │
  │ runs,    │      │ (md/json/   │     │  billing    │
  │ usage    │      │  html)      │     │             │
  └──────────┘      └─────────────┘     └─────────────┘
```

**Why a queue:** a mine run can take minutes (network fetches, rate limits). The
API must return immediately with a run id and let the client poll or receive a
webhook. Synchronous mining is a toy.

**Why Postgres:** multi-tenancy, usage metering and billing all need
transactions. Do not use SQLite in production.

**Why S3/R2 for reports:** reports are blobs, they are immutable once written,
and they are the thing customers archive for audit. Keep them out of the
database.

### Stack decisions (do not relitigate without a reason)

- **FastAPI** + **Pydantic v2** — async, OpenAPI for free, which is the
  developer-facing sales surface.
- **SQLAlchemy 2.x** + **Alembic** — migrations are not optional for a paid
  product.
- **Postgres 16**, **Redis 7**.
- **Celery** or **RQ** for workers. Prefer RQ: simpler, and we do not need
  Celery's routing.
- **Stripe** for billing, metered subscriptions.
- **Docker Compose** for local dev, one Dockerfile for the API and one for the
  worker.
- **pytest** + **httpx** for API tests, **testcontainers** or a Compose service
  for Postgres in CI.

---

## 3. Data model

Minimum viable schema. Add columns, do not add tables without a reason.

```sql
-- A paying customer. One tenant per organisation.
create table tenants (
  id              uuid primary key default gen_random_uuid(),
  name            text not null,
  slug            text not null unique,
  stripe_customer_id text unique,
  plan            text not null default 'free',   -- free | starter | pro | enterprise
  status          text not null default 'active', -- active | past_due | cancelled
  created_at      timestamptz not null default now()
);

-- A user belongs to exactly one tenant (v1). No cross-tenant access, ever.
create table users (
  id          uuid primary key default gen_random_uuid(),
  tenant_id   uuid not null references tenants(id) on delete cascade,
  email       citext not null unique,
  password_hash text,          -- null when the user only uses OAuth
  role        text not null default 'member', -- owner | admin | member | viewer
  created_at  timestamptz not null default now()
);

-- API keys are hashed at rest. The plaintext is shown once, at creation.
create table api_keys (
  id          uuid primary key default gen_random_uuid(),
  tenant_id   uuid not null references tenants(id) on delete cascade,
  name        text not null,
  prefix      text not null,          -- first 8 chars, for display
  key_hash    text not null unique,   -- sha256 of the full key
  scopes      text[] not null default '{mine,read}',
  last_used_at timestamptz,
  revoked_at  timestamptz,
  created_at  timestamptz not null default now()
);

-- One mine run. This is the unit of work and the unit of billing.
create table runs (
  id           uuid primary key default gen_random_uuid(),
  tenant_id    uuid not null references tenants(id) on delete cascade,
  api_key_id   uuid references api_keys(id) on delete set null,
  query        text not null,
  status       text not null default 'queued', -- queued|running|succeeded|failed|cancelled
  config       jsonb not null default '{}',
  input_count  int not null default 0,
  accepted     int not null default 0,
  rejected     int not null default 0,
  error        text,
  report_key   text,                 -- S3 key of the report bundle
  started_at   timestamptz,
  finished_at  timestamptz,
  created_at   timestamptz not null default now()
);
create index on runs (tenant_id, created_at desc);

-- Metered usage, one row per billable event. Never mutate; append.
create table usage_events (
  id          bigserial primary key,
  tenant_id   uuid not null references tenants(id) on delete cascade,
  run_id      uuid references runs(id) on delete set null,
  kind        text not null,   -- run | claim | fetch
  quantity    int not null default 1,
  period      date not null,   -- billing period, UTC date of first of month
  created_at  timestamptz not null default now()
);
create index on usage_events (tenant_id, period);

-- Calibration outcomes, so a customer can prove their confidence was honest.
create table outcomes (
  id          bigserial primary key,
  tenant_id   uuid not null references tenants(id) on delete cascade,
  run_id      uuid references runs(id) on delete cascade,
  fingerprint text not null,
  confidence  real not null,
  held        boolean not null,
  created_at  timestamptz not null default now()
);
```

**Tenancy rule, enforced in one place:** every query goes through a repository
layer that takes `tenant_id` as a required argument. No route handler builds a
query without it. Add a test that greps for raw `session.execute` outside the
repository package and fails if it finds one.

---

## 4. API surface

Versioned at `/v1`. Auth via `Authorization: Bearer pm_live_...`.

### `POST /v1/mine`

Start a run. Returns immediately.

```json
{
  "query": "EU energy market catalysts",
  "candidates": [
    {"claim": "...", "url": "https://...", "observed_at": "...", "confidence": 0.82}
  ],
  "known": ["..."],
  "config": {"max_age_days": 30, "min_impact": 0.4},
  "webhook_url": "https://customer.example/hooks/pm"
}
```

`201` → `{"id": "...", "status": "queued", "poll_url": "/v1/runs/{id}"}`

Also accept `"source": {"urls": [...]}` instead of `candidates`, which makes the
worker fetch and extract. That is the paid-tier feature; gate it on plan.

### `GET /v1/runs/{id}`

`200` → run status plus, when finished, the summary and a signed report URL.

### `GET /v1/runs/{id}/report?format=json|md|html`

The report itself. `format=html` returns the self-contained viewer page.

### `GET /v1/runs`

Paginated list, newest first. `?limit=&cursor=&status=`

### `POST /v1/runs/{id}/cancel`

Cancel a queued or running run.

### `POST /v1/outcomes`

Record calibration outcomes for a run. Body: `{"run_id": "...", "verdicts": {"<fingerprint>": true}}`

### `GET /v1/calibration`

The customer's calibration report across all recorded outcomes.

### `POST /v1/keys`, `GET /v1/keys`, `DELETE /v1/keys/{id}`

API key management. Plaintext key returned once on create.

### `GET /v1/usage`

Current period usage against plan limits.

### `GET /healthz`, `GET /readyz`

Liveness and readiness (readiness checks Postgres and Redis).

### Errors

One shape everywhere:

```json
{"error": {"code": "quota_exceeded", "message": "...", "request_id": "..."}}
```

Codes: `unauthorized`, `forbidden`, `not_found`, `validation_error`,
`quota_exceeded`, `rate_limited`, `plan_required`, `internal_error`.

Every response carries `X-Request-Id`. Log it. It is the only way support works.

---

## 5. Auth, quotas, rate limits

- **API keys:** `pm_live_` + 32 bytes urlsafe. Store `sha256(key)`. Show once.
  Constant-time compare. A revoked key is rejected at the auth dependency.
- **Sessions:** cookie-based for the dashboard, `SameSite=Lax`, `HttpOnly`,
  `Secure`. CSRF token on every mutating form.
- **Rate limits:** Redis token bucket, per key and per tenant.
  - free: 10 req/min, 100 runs/month, 5k claims/month
  - starter: 60 req/min, 1k runs/month, 100k claims/month
  - pro: 300 req/min, 10k runs/month, 1M claims/month
  - enterprise: negotiated
- **Quota enforcement:** check before enqueue, decrement on completion. A run
  that fails does not bill. Return `quota_exceeded` with the reset date.

---

## 6. Billing

Stripe metered subscriptions. One meter: **claims processed**.

| Plan | Price | Included claims | Overage |
| --- | --- | --- | --- |
| Free | $0 | 5,000 / mo | hard stop |
| Starter | $49 / mo | 100,000 / mo | $0.40 / 1k |
| Pro | $299 / mo | 1,000,000 / mo | $0.25 / 1k |
| Enterprise | contact | custom | custom |

- Report usage to Stripe on a daily cron from `usage_events`, not per request.
  Per-request reporting will rate-limit you and lose events.
- Handle `invoice.payment_failed` → set tenant `past_due`, keep the API working
  for 7 days, then 402.
- Handle `customer.subscription.deleted` → downgrade to free, do not delete data.
- A free-tier tenant that hits the cap gets `quota_exceeded`, never a surprise
  bill. That is a support-ticket preventer.

---

## 7. Dashboard

Server-rendered (Jinja2 + HTMX) is the right call for v1. Do not build a SPA;
the surface is a handful of tables and one chart.

Pages:

1. **Overview** — runs this month, acceptance rate, claims used vs plan, recent runs.
2. **Runs** — table with status, query, accepted/rejected, duration. Click through.
3. **Run detail** — the report rendered inline (reuse `provminer.viewer`), the
   rejection log, the provenance chain, and a "download" menu for md/json/html.
4. **Calibration** — the band table and the overconfident-band callout.
5. **API keys** — create, name, revoke. Plaintext shown once with a copy button.
6. **Billing** — plan, usage bar, Stripe portal link.
7. **Settings** — tenant name, webhook URL, default config.

Design: use the existing viewer's CSS variables so the dashboard and the report
look like one product. Neutral surfaces, no gradients.

---

## 8. Worker

```
for each run:
  mark running
  build PipelineConfig from run.config
  if input candidates: use them
  else: HTTPFetcher over source.urls with the cache, then PageClaimExtractor
  run Pipeline
  write report bundle to S3 (md, json, html)
  update run row: accepted, rejected, report_key, finished_at
  append usage_events (claims = accepted + rejected)
  fire webhook if configured
```

- **Idempotent.** A retried job must not double-bill. Key usage events on
  `(run_id, kind)` with a unique index.
- **Bounded.** Hard timeout per run (default 300s). A run that exceeds it is
  marked failed with a clear error.
- **Observable.** Structured JSON logs with `run_id`, `tenant_id`, `request_id`.
- **Webhooks** are signed: `X-PM-Signature: sha256=<hmac>` over the raw body.
  Retry 3 times with backoff, then mark the delivery failed.

---

## 9. Security & compliance checklist

- [ ] Secrets only from env; no secret in the repo or in logs.
- [ ] API keys hashed at rest, shown once.
- [ ] Every query scoped by `tenant_id`; test enforces it.
- [ ] Rate limit and quota on every mutating endpoint.
- [ ] Input size caps (body ≤ 8 MB, ≤ 5,000 candidates per run).
- [ ] SSRF guard on any customer-supplied URL: block private CIDRs, localhost,
      link-local, and non-http(s) schemes. **This is not optional** — the worker
      fetches customer URLs.
- [ ] robots.txt respected by default, with an explicit opt-out flag the
      customer must set and we log.
- [ ] Audit log table for key creation, revocation, plan changes.
- [ ] Data retention: reports kept 90 days on free, 1 year on paid, configurable.
- [ ] GDPR: delete-tenant endpoint that hard-deletes runs, reports and usage.
- [ ] Dependency scanning in CI (`pip-audit`).

---

## 10. Deployment

- **Local:** `docker compose up` → api, worker, postgres, redis, mailhog.
- **Staging + prod:** one container image, two entrypoints (`api`, `worker`).
  Fly.io or Render for v1; the Dockerfile is portable.
- **Migrations** run as a release step, never on app boot.
- **Health checks** wired to `/healthz` and `/readyz`.
- **Backups:** nightly Postgres snapshot, 30-day retention. Test a restore once
  before launch and write down how long it took.

---

## 11. Milestones

Ship in this order. Each milestone ends with something demoable.

**M1 — skeleton that runs (do first)**
Repo restructure into `apps/api`, `apps/worker`, `packages/core` (the existing
library, unchanged), `docker-compose.yml`, Alembic with the schema above, health
endpoints, CI green.

**M2 — the core loop**
`POST /v1/mine` → queue → worker → report in S3 → `GET /v1/runs/{id}` returns it.
API key auth. Tenant scoping. Integration test that runs the whole loop against
a real Postgres and Redis in CI.

**M3 — money**
Stripe plans, usage metering from `usage_events`, quota enforcement, the
`/v1/usage` endpoint, billing webhooks.

**M4 — the dashboard**
The seven pages above, HTMX, reusing the viewer CSS.

**M5 — hardening**
SSRF guard, rate limits, audit log, retention job, GDPR delete, `pip-audit` in CI.

**M6 — launch surface**
Landing page with pricing, OpenAPI docs published, a quickstart that works in
under five minutes, and a status page.

---

## 12. Definition of done for the whole thing

- A new customer can sign up, get a key, run a mine, and download an auditable
  report without talking to a human.
- Every run is billable, attributable to a tenant, and reproducible from its
  stored config.
- The rejection log is visible in the API, the dashboard and the report. If a
  feature hides it, the feature is wrong.
- `docker compose up` on a clean machine gives a working product.
- CI runs the full loop against real Postgres and Redis, not mocks.

---

## 13. Non-goals for v1

Say no to these out loud so they do not creep in:

- A visual pipeline builder. The config is JSON; that is the product.
- Real-time streaming ingestion. Batch runs only.
- A custom crawler. We fetch what the customer points at.
- Multi-region. One region, backed up.
- SSO/SAML. Enterprise can wait for the first enterprise deal.
- Mobile. It is a developer tool.
