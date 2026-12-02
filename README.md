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
| `verify` | the claim contains an opinion marker, the timestamp is unparseable, or the evidence is older than `--max-age-days` |
| `dedupe` | the fingerprint already exists, or token overlap with an accepted claim exceeds `--duplicate-threshold` |
| `novelty` | token overlap with a known/background claim exceeds `--known-threshold` |
| `score` | confidence is below `--min-confidence` |

Each gate is a pure function of `(candidate, state)`, so you can test one in isolation or swap it out without touching the others.

## Install

```sh
pip install -e .
```

Requires Python 3.10+. No runtime dependencies — stdlib only.

## Usage

```sh
# mine a JSON candidate file
provminer mine --query "solar output Q3" --input candidates.json --out report.md

# mine an RSS or Atom feed you already downloaded
provminer mine --query "energy" --input feed.xml --format rss --json report.json

# filter against claims the market has already priced in
provminer mine --query "gas" --input c.json --known known.txt

# explain how a single claim would be judged
provminer score --claim "EU gas storage at 94%" --known known.txt

# see the whole pipeline work, offline
provminer demo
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

## Design notes

**Fingerprints, not string equality.** A claim's identity is the hash of its sorted content tokens with stopwords removed, so `"Solar output rose 12% in Q3"` and `"in Q3, solar output rose 12%"` collapse to the same fingerprint. Dedupe catches syndicated copies, not just byte-identical ones.

**Integer-free scoring.** Confidence is a float in `[0, 1]` supplied by the caller. This library does not pretend to know how confident you should be; it enforces a floor and records what you claimed.

**No network in the default path.** v0.0.1 ships fetchers for static lists, JSON files and RSS/Atom feeds already on disk. A live HTTP fetcher is deliberately absent: it would make the default path depend on someone else's rate limits and make the test suite flaky. `Fetcher` is the protocol where one drops in.

## Status: v0.0.1

Working today:

- five-gate pipeline with per-gate rejection reasons
- full provenance chain on every accepted item
- token-set fingerprinting and Jaccard similarity
- markdown and JSON reports
- static, JSON-file and RSS/Atom fetchers
- 47 tests, no runtime dependencies

Not in v0.0.1 (see [ROADMAP.md](ROADMAP.md)):

- live HTTP fetching and a real crawler
- LLM-based claim extraction from article bodies
- embedding-based novelty instead of token overlap
- a scoring API that ranks evidence by expected impact

## Development

```sh
make test     # pytest
make lint     # ruff, if installed
make demo     # the built-in fixture
```

## License

MIT — see [LICENSE](LICENSE).
