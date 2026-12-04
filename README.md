# provenance-miner

**Sourced-fact extraction with a full audit trail.**

Give it a pile of candidate claims. It returns the ones that survive five gates, each carrying a provenance chain back to the bytes it came from — and a rejection log explaining every candidate it threw away and why.

```
$ provminer demo
# Evidence report: demo: energy market catalysts

**1 accepted**, 5 rejected (17% acceptance).
Rejections: opinion ×1, duplicate ×1, already_known ×1, stale ×1, no_source ×1

## Accepted evidence

### 1. Nordex received a 1.2 GW turbine order from a Spanish utility in November 2026

- **Source:** [Nordex lands 1.2 GW Spanish order](https://example.com/nordex-order)
- **Observed:** 2026-11-18T09:00:00Z
- **Confidence:** 0.82
- **Impact:** 0.83
- **Fingerprint:** `4f338b01f5520728`
- **Provenance:** ingest:accepted → verify:passed → dedupe:passed → novelty:passed → score:passed

## Rejection log

| Claim | Reason | Gate | Detail |
| --- | --- | --- | --- |
| I think offshore wind will probably beat solar on cost by 2030 | `opinion` | verify | opinion marker 'i think' |
| Nordex received a 1.2 GW turbine order… | `duplicate` | dedupe | identical fingerprint 4f338b01f5520728 |
| EU gas storage stood at 94% of capacity… | `already_known` | novelty | 100% overlap with known claim |
| German day-ahead power prices averaged 82 EUR/MWh… | `stale` | verify | observed 2024-11-01, older than 90d |
| A new electrolyser factory opened somewhere… | `no_source` | ingest | source url is not http(s): 'about:blank' |
```

## Why the rejection log is the product

Most extraction tools show you what they kept. That is unfalsifiable: you cannot tell whether a missing fact was never found or was found and silently dropped.

This one shows both sides. Every rejection names the gate that made the call and the specific reason. A judge, a reviewer or a downstream agent can audit the reasoning instead of trusting the output — which is exactly what evidence-mining competitions score, and what makes an LLM pipeline defensible in production.

## The five gates

Candidates flow through in this order. Cheap structural checks run before expensive semantic ones; novelty runs last because it needs the full accepted set to compare against.

| Gate | Rejects when |
| --- | --- |
| `ingest` | the claim is empty, the source is not http(s), or the domain is blocked |
| `verify` | the claim contains an opinion marker, the timestamp is unparseable, the evidence is older than `--max-age-days`, or it falls outside `--since`/`--until` |
| `dedupe` | the fingerprint already exists, or similarity with an accepted claim exceeds `--duplicate-threshold` |
| `novelty` | similarity with a known/background claim exceeds `--known-threshold` |
| `score` | confidence is below `--min-confidence`, or impact is below `--min-impact` |

Each gate is a pure function of `(candidate, state)`, so you can test one in isolation or swap it out without touching the others.

## Install

```sh
pip install -e "packages/core[dev]"
```

Requires Python 3.10+. No runtime dependencies — stdlib only.

## Usage

```sh
# mine a JSON candidate file
provminer mine --query "solar output Q3" --input candidates.json --out report.md

# mine an RSS or Atom feed you already downloaded
provminer mine --query "energy" --input feed.xml --format rss --json report.json

# fetch a live feed, politely, with a cache
provminer mine --query "energy" --url https://example.com/feed.xml --format rss \
  --cache-dir .provminer-cache --min-interval 2

# fetch a list of pages and extract claims from the article bodies
provminer mine --query "energy" --urls packages/core/examples/urls.txt --html report.html

# filter against claims the market has already priced in
provminer mine --query "gas" --input c.json --known known.txt

# restrict to a time window
provminer mine --query "gas" --input c.json --since 2026-01-01 --until 2026-12-01

# resolve entity aliases so "Nordex SE" and "Nordex" are one company
provminer mine --query "wind" --input c.json --aliases packages/core/examples/aliases.json

# explain how a single claim would be judged
provminer score --claim "EU gas storage at 94%" --known known.txt

# report hit rate by confidence band
provminer calibrate --outcomes packages/core/examples/outcomes.json

# run the HTTP API
provminer serve --port 8080

# see the whole pipeline work, offline
provminer demo --html demo_report.html
```

Candidate JSON shape:

```json
[
  {
    "claim": "Nordex received a 1.2 GW turbine order in November 2026",
    "url": "https://example.com/nordex-order",
    "title": "Nordex lands 1.2 GW order",
    "observed_at": "2026-11-18T09:00:00Z",
    "excerpt": "180 turbines across three projects.",
    "tags": ["wind"],
    "confidence": 0.82
  }
]
```

`claim` and `url` are required; everything else is optional.

## Library use

```python
from provminer import Candidate, Source, Pipeline, PipelineConfig

candidates = [
    Candidate(
        claim="Nordex received a 1.2 GW turbine order in November 2026",
        source=Source(url="https://example.com/nordex", title="Nordex order"),
        observed_at="2026-11-18T09:00:00Z",
        confidence=0.82,
    ),
]

report = Pipeline("energy catalysts", PipelineConfig(max_age_days=30)).run(
    candidates,
    known=["EU gas storage was at 94 percent in November 2026"],
)

print(report.to_markdown())
print(report.to_dict()["summary"])
```

## Numbers are the same claim however they are written

`94%`, `94 percent`, `94 pct` and `0.94` are one fact written four ways. v0.0.1's token overlap saw four different strings and called them novel. The numeric-aware path canonicalises them first:

```python
from provminer import canonical_fingerprint, numeric_facts, numbers_conflict

canonical_fingerprint("storage at 94%") == canonical_fingerprint("storage at 0.94")  # True
numeric_facts("a 1.2 GW order, 82 EUR/MWh")   # {'1.2gw', '82eur/mwh'}
numbers_conflict("storage at 94%", "storage at 84%")  # True — different facts
```

That last one matters: two claims that disagree on a number are *not* duplicates, and the dedupe gate refuses to collapse them.

## Entity resolution

```python
from provminer import EntityResolver, PipelineConfig

resolver = EntityResolver({"nordex": ["nordex se", "nordex ag"]})
config = PipelineConfig(resolver=resolver)
```

With no aliases it still strips corporate suffixes, so `Nordex SE` → `nordex`.

## Pluggable similarity

Dedupe and novelty take any object with a `score(a, b) -> float`:

```python
from provminer import EmbeddingSimilarity, HybridSimilarity, JaccardSimilarity, PipelineConfig

similarity = HybridSimilarity([
    JaccardSimilarity(),
    EmbeddingSimilarity(embed=my_model.encode),   # bring your own vectors
])
config = PipelineConfig(similarity=similarity)
```

`EmbeddingSimilarity` bundles no model — it takes an `embed` callable, so you can wire in OpenAI, sentence-transformers or a local hashing trick without this library growing a dependency or a network call. It also refuses to call two claims similar when their numbers conflict, which is the failure mode embeddings have and token overlap does not.

## Impact scoring

Confidence is what the caller claimed. Impact is a transparent weighting of three things a reader can check:

```
impact = w_conf·confidence + w_rec·recency + w_spec·specificity
```

Recency decays linearly to zero at `max_age_days`; specificity counts numbers and named entities, saturating at three of each. Weights are `PipelineConfig.impact_weights`. Set `--min-impact` to reject low-impact evidence.

## Calibration

A pipeline that says "confidence 0.9" is making a promise. `provminer calibrate` tests it:

```
$ provminer calibrate --outcomes packages/core/examples/outcomes.json
# Calibration report

**4/7 held** (57% hit rate), mean confidence 0.77, Brier 0.283.

| Band | n | Held | Hit rate | Predicted | Gap |
| --- | --- | --- | --- | --- | --- |
| 0.5–0.6 | 1 | 0 | 0% | 0.55 | +0.55 |
| 0.7–0.8 | 2 | 2 | 100% | 0.75 | -0.25 |
| 0.8–0.9 | 3 | 2 | 67% | 0.85 | +0.18 |
| 0.9–1.0 | 1 | 0 | 0% | 0.95 | +0.95 |

**Overconfident band:** 0.9–1.0 claims held up 0% of the time against a predicted 0.95 (gap +0.95). Discount this band.
```

The interesting number is not the hit rate. It is the **gap**: a band whose observed rate sits far below its predicted confidence is a band you should stop trusting, and the report names it.

## HTTP API

```sh
provminer serve --port 8080
```

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/mine` | run a pipeline over posted candidates |
| `GET` | `/report/{id}` | fetch a stored report |
| `GET` | `/reports` | list stored reports |
| `GET` | `/healthz` | liveness |

```sh
curl -s localhost:8080/mine -H 'content-type: application/json' -d '{
  "query": "energy",
  "candidates": [{"claim": "EU gas storage at 94 percent in November 2026",
                  "url": "https://example.com/a", "confidence": 0.9}]
}'
```

Reports are held in memory. That is the honest scope for a single-process service: it is a demo surface and a seam for a real store (`api.Store` is the protocol), not a database.

## Static report viewer

`--html` writes one self-contained file: no framework, no CDN, no build step. The rejection log is visible by default, not hidden behind a toggle — a reader who only sees what was kept cannot audit the pipeline.

## Scheduled mining

`.github/workflows/mine.yml` mines a feed on a weekday schedule and opens a PR with the report, so each run lands as a reviewable diff. Set `PROVMINER_QUERY`, `PROVMINER_URLS` and `PROVMINER_KNOWN` as repository variables.

## Design notes

**Fingerprints, not string equality.** A claim's identity is the hash of its sorted content tokens with stopwords removed, so `"Solar output rose 12% in Q3"` and `"in Q3, solar output rose 12%"` collapse to the same fingerprint. The canonical path goes further and also collapses number formatting and corporate suffixes.

**Integer-free scoring.** Confidence is a float in `[0, 1]` supplied by the caller. This library does not pretend to know how confident you should be; it enforces a floor and records what you claimed.

**No network in the default path.** The offline fetchers remain the default and the test suite never touches the network. The live path is opt-in, polite (robots.txt, per-domain rate limit and budget, identifying User-Agent), and cached so re-runs do not re-hit anyone's server.

**Extraction is a seam, not a dependency.** `PageClaimExtractor` is a deterministic readability heuristic. `LLMClaimExtractor` wraps a caller-supplied `complete` function and records the model's output in the provenance chain. Neither adds a dependency.

## Status: v0.4.0

Working today:

- five-gate pipeline with per-gate rejection reasons
- full provenance chain on every accepted item
- token-set fingerprinting and Jaccard similarity
- numeric-aware canonicalisation and entity resolution
- pluggable similarity, including embeddings and hybrid
- polite HTTP fetching with robots.txt, rate limits, budget and cache
- article body extraction and claim extraction (heuristic or LLM)
- `--since` / `--until` windowing
- impact scoring and `--min-impact`
- calibration report with Brier score and overconfident-band detection
- markdown, JSON and static HTML reports
- HTTP API: `POST /mine`, `GET /report/{id}`, `GET /reports`
- scheduled mining workflow that opens a PR
- 270 tests, 94% coverage, no runtime dependencies

See [ROADMAP.md](ROADMAP.md) for what is deliberately out of scope.

## Development

```sh
cd packages/core
make test     # pytest
make lint     # ruff, if installed
make cov      # coverage
make demo     # the built-in fixture, as HTML
make serve    # the HTTP API on :8080
```

## License

MIT — see [LICENSE](LICENSE).

## Repository layout

```
packages/core/     the provenance-miner library (this README). No runtime dependencies.
packages/common/   code shared by the hosted services: schema, repositories, storage, SSRF guard
apps/api/          FastAPI service + Alembic migrations
apps/worker/       RQ worker that runs provminer.Pipeline
tests/             service tests, run against real Postgres, Redis and MinIO
```

The library's own `make` targets above are run from `packages/core/`.

## Hosted API (local)

The hosted product ([spec](docs/SAAS-SPEC.md), [decisions](docs/DECISIONS.md)) runs locally with Docker:

```bash
make up                    # api, worker, postgres, redis, minio; API on :8000
make seed                  # creates a tenant, prints its API key once
export KEY=pm_live_...

curl -s -X POST localhost:8000/v1/mine -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' -d '{
    "query": "solid state battery",
    "candidates": [
      {"claim": "Toyota plans to launch solid state battery vehicles by 2027.",
       "url": "https://www.ft.com/content/toyota-solid-state"}
    ]}'
# {"id": "<run id>", "status": "queued", "poll_url": "/v1/runs/<run id>"}

curl -s "localhost:8000/v1/runs/<run id>/report?format=md" -H "Authorization: Bearer $KEY"
```

```bash
make test     # library tests + service tests (starts postgres, redis, minio, stripe-mock)
make lint     # ruff + mypy
make smoke    # the curl loop above, asserted, against the running stack
make down
```

### Billing

Billing is off until `STRIPE_SECRET_KEY` is set; quotas and `GET /v1/usage` work without it.

```bash
# .env: STRIPE_SECRET_KEY=sk_test_...  STRIPE_WEBHOOK_SECRET=whsec_...
make up
make stripe-setup          # once per Stripe account: meter, products, prices

curl -s localhost:8000/v1/usage -H "Authorization: Bearer $KEY"
curl -s -X POST localhost:8000/v1/billing/checkout -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' -d '{"plan": "starter"}'      # {"url": "https://checkout.stripe.com/..."}
curl -s -X POST localhost:8000/v1/billing/portal -H "Authorization: Bearer $KEY"
```

Point a Stripe webhook endpoint at `POST /webhooks/stripe` with the events
`checkout.session.completed`, `customer.subscription.created|updated|deleted`,
`invoice.payment_failed` and `invoice.paid`
(locally: `stripe listen --forward-to localhost:8000/webhooks/stripe`).
The `billing-cron` service reports claim usage to Stripe once a day.

Configuration is environment-only; see [`.env.example`](.env.example).
