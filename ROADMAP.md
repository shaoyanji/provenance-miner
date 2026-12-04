# Roadmap

## v0.0.1 — the auditable core

A pipeline whose reasoning you can inspect.

- [x] five gates: ingest, verify, dedupe, novelty, score
- [x] per-gate rejection reasons, not a single "dropped" bucket
- [x] provenance chain on every accepted item
- [x] token-set fingerprints, order- and filler-insensitive
- [x] Jaccard similarity for near-duplicate and already-known detection
- [x] markdown and JSON reports
- [x] static, JSON-file and RSS/Atom fetchers
- [x] CLI: mine, score, demo

## v0.1.0 — real input

- [x] HTTP fetcher with polite rate limiting and a per-domain budget
- [x] robots.txt awareness, failing closed on a disallow
- [x] identifying User-Agent on every request
- [x] article body extraction (readability-style) so a feed item yields claims, not just a headline
- [x] claim extraction from body text, heuristic and via a caller-supplied LLM
- [x] `--since` / `--until` windowing
- [x] cache layer so re-runs do not re-fetch
- [x] fetch errors recorded per URL, not swallowed

## v0.2.0 — better novelty

- [x] embedding-based similarity as an alternative to token overlap
- [x] hybrid similarity: max of lexical and semantic
- [x] numeric-aware comparison: `94%` vs `94 percent` vs `0.94` are the same claim
- [x] numeric-conflict guard: `94%` and `84%` are never duplicates
- [x] entity resolution so "Nordex" and "Nordex SE" match
- [x] a `--known` source that pulls from a market's existing priced facts

## v0.3.0 — impact scoring

- [x] score evidence by expected impact, not just confidence
- [x] calibration: track whether high-confidence items actually held up
- [x] a `provminer calibrate` command that reports your hit rate by confidence band
- [x] Brier score and overconfident-band detection

## v0.4.0 — surfaces

- [x] HTTP API: `POST /mine`, `GET /report/{id}`, `GET /reports`, `GET /healthz`
- [x] a static report viewer (one self-contained HTML file)
- [x] a GitHub Action that mines a feed on a schedule and opens a PR with the report

## Next

- [ ] persistent report store behind the `api.Store` protocol (SQLite, then Postgres)
- [ ] a real crawler: follow links from a seed set with a depth and host budget
- [ ] streaming ingestion so a large feed does not buffer in memory
- [ ] per-source reliability priors feeding the impact score
- [ ] a `provminer diff` command comparing two runs and naming what changed

## Explicitly out of scope

- Being a search engine. This consumes candidates; it does not crawl the web for you.
- Trading. It produces evidence, not orders.
- Truth. It checks provenance and novelty, not whether a source is right. A well-sourced wrong claim passes; that is the caller's problem to model.
