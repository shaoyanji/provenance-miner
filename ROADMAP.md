# Roadmap

## v0.0.1 — current

The auditable core. A pipeline whose reasoning you can inspect.

- [x] five gates: ingest, verify, dedupe, novelty, score
- [x] per-gate rejection reasons, not a single "dropped" bucket
- [x] provenance chain on every accepted item
- [x] token-set fingerprints, order- and filler-insensitive
- [x] Jaccard similarity for near-duplicate and already-known detection
- [x] markdown and JSON reports
- [x] static, JSON-file and RSS/Atom fetchers
- [x] CLI: mine, score, demo

## v0.1.0 — real input

- [ ] HTTP fetcher with polite rate limiting and a per-domain budget
- [ ] article body extraction (readability-style) so a feed item yields claims, not just a headline
- [ ] claim extraction from body text via an LLM, with the model's reasoning stored in the provenance chain
- [ ] `--since` / `--until` windowing
- [ ] cache layer so re-runs do not re-fetch

## v0.2.0 — better novelty

- [ ] embedding-based similarity as an alternative to token overlap
- [ ] a `--known` source that pulls from a market's existing priced facts
- [ ] numeric-aware comparison: `94%` vs `94 percent` vs `0.94` are the same claim
- [ ] entity resolution so "Nordex" and "Nordex SE" match

## v0.3.0 — impact scoring

- [ ] score evidence by expected impact, not just confidence
- [ ] calibration: track whether high-confidence items actually held up
- [ ] a `provminer calibrate` command that reports your hit rate by confidence band

## v0.4.0 — surfaces

- [ ] HTTP API: `POST /mine`, `GET /report/{id}`
- [ ] a static report viewer
- [ ] a GitHub Action that mines a feed on a schedule and opens a PR with the report

## Explicitly out of scope

- Being a search engine. This consumes candidates; it does not crawl the web for you in v0.x.
- Trading. It produces evidence, not orders.
- Truth. It checks provenance and novelty, not whether a source is right. A well-sourced wrong claim passes; that is the caller's problem to model.
