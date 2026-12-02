"""CLI for provenance-miner.

provminer mine --query "solar output Q3" --input candidates.json --out report.md
provminer mine --query "..." --input feed.xml --format rss --json report.json
provminer mine --query "..." --url https://example.com/feed.xml --format rss
provminer mine --query "..." --urls urls.txt --html report.html
provminer score --claim "..." --known known.txt
provminer calibrate --outcomes outcomes.json
provminer serve --port 8080
provminer demo
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .calibration import Outcome, calibrate
from .extract import PageClaimExtractor
from .fetchers import (
    Cache,
    FeedURLFetcher,
    Fetcher,
    HTTPFetcher,
    JSONFileFetcher,
    RSSFetcher,
    URLDirectoryFetcher,
)
from .models import fingerprint, jaccard, tokens
from .pipeline import Pipeline, PipelineConfig
from .text import EntityResolver, canonical_fingerprint, numeric_facts


def _read_known(path: str | None) -> list[str]:
    if not path:
        return []
    return [
        line.strip()
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _build_fetcher(args: argparse.Namespace) -> Fetcher:
    """Pick a fetcher from the flags. File inputs win over network inputs."""
    if args.input:
        p = Path(args.input)
        if not p.exists():
            raise SystemExit(f"provminer: input not found: {args.input}")
        fmt = args.format
        if fmt == "auto":
            fmt = "rss" if p.suffix.lower() in {".xml", ".rss", ".atom"} else "json"
        if fmt == "rss":
            return RSSFetcher(p)
        if fmt == "json":
            return JSONFileFetcher(p)
        raise SystemExit(f"provminer: unknown format {fmt!r}")

    if args.url or args.urls:
        cache = Cache(Path(args.cache_dir), ttl=args.cache_ttl) if args.cache_dir else None
        http = HTTPFetcher(
            urls=[],
            min_interval=args.min_interval,
            per_domain_budget=args.per_domain_budget,
            respect_robots=not args.ignore_robots,
            cache=cache,
            timeout=args.timeout,
        )
        if args.urls:
            http.extractor = PageClaimExtractor()
            return URLDirectoryFetcher(Path(args.urls), http)
        fmt = args.format
        if fmt == "auto":
            fmt = "rss" if Path(args.url).suffix.lower() in {".xml", ".rss", ".atom"} else "html"
        if fmt == "rss":
            return FeedURLFetcher(args.url, http)
        # An HTML page needs real body extraction: without an extractor the
        # fetcher falls back to `default_extractor`, which emits only the page
        # title, so `--url` would mine headlines instead of the article's
        # factual claims.
        http.extractor = PageClaimExtractor()
        http.urls = [args.url]
        return http

    raise SystemExit("provminer: one of --input, --url or --urls is required")


def cmd_mine(args: argparse.Namespace) -> int:
    fetcher = _build_fetcher(args)
    candidates = fetcher.fetch(args.query)

    known = _read_known(args.known)

    resolver = None
    if args.aliases:
        raw = json.loads(Path(args.aliases).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise SystemExit("provminer: --aliases must be a JSON object of canonical → [variants]")
        resolver = EntityResolver(raw)

    config = PipelineConfig(
        max_age_days=args.max_age_days,
        duplicate_threshold=args.duplicate_threshold,
        known_threshold=args.known_threshold,
        min_confidence=args.min_confidence,
        min_impact=args.min_impact,
        since=args.since or "",
        until=args.until or "",
        resolver=resolver,
    )
    report = Pipeline(args.query, config).run(candidates, known)

    if args.out:
        Path(args.out).write_text(report.to_markdown(), encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(report.to_markdown())

    if args.json:
        Path(args.json).write_text(report.to_json(), encoding="utf-8")
        print(f"wrote {args.json}", file=sys.stderr)

    if args.html:
        from .viewer import write_html

        write_html(report, args.html)
        print(f"wrote {args.html}", file=sys.stderr)

    s = report.to_dict()["summary"]
    print(
        f"{s['accepted']} accepted / {s['rejected']} rejected ({s['acceptance_rate']:.0%} acceptance)",
        file=sys.stderr,
    )

    errors = getattr(fetcher, "errors", None)
    if errors:
        print(f"{len(errors)} fetch error(s):", file=sys.stderr)
        for err in errors:
            print(f"  {err.url}: {err.reason}", file=sys.stderr)
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    """Explain how one claim would be judged against a known set."""
    known = _read_known(args.known)
    print(f"claim:       {args.claim}")
    print(f"fingerprint: {fingerprint(args.claim)}")
    print(f"canonical:   {canonical_fingerprint(args.claim)}")
    print(f"tokens:      {' '.join(tokens(args.claim))}")
    facts = numeric_facts(args.claim)
    if facts:
        print(f"numbers:     {' '.join(sorted(facts))}")
    if known:
        scored = sorted(((jaccard(args.claim, k), k) for k in known), reverse=True)
        print("closest known claims:")
        for sim, k in scored[:5]:
            print(f"  {sim:5.1%}  {k[:90]}")
    return 0


def cmd_calibrate(args: argparse.Namespace) -> int:
    """Report hit rate by confidence band from a recorded outcomes file."""
    raw = json.loads(Path(args.outcomes).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise SystemExit("provminer: outcomes file must be a JSON array")

    outcomes: list[Outcome] = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or "confidence" not in item or "held" not in item:
            raise SystemExit(f"provminer: outcomes[{i}] needs 'confidence' and 'held'")
        outcomes.append(
            Outcome(
                claim=str(item.get("claim", "")),
                confidence=float(item["confidence"]),
                held=bool(item["held"]),
                fingerprint=str(item.get("fingerprint", "")),
            )
        )

    report = calibrate(outcomes)
    if args.json:
        Path(args.json).write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
        print(f"wrote {args.json}", file=sys.stderr)
    print(report.to_markdown())
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    """Run the HTTP API."""
    from .api import serve

    serve(args.host, args.port)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    """Run the pipeline over a built-in fixture so the tool shows something."""
    from .demo import demo_candidates, demo_known

    report = Pipeline("demo: energy market catalysts").run(demo_candidates(), demo_known())
    if args.json:
        Path(args.json).write_text(report.to_json(), encoding="utf-8")
        print(f"wrote {args.json}", file=sys.stderr)
    if args.html:
        from .viewer import write_html

        write_html(report, args.html)
        print(f"wrote {args.html}", file=sys.stderr)
    print(report.to_markdown())
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="provminer",
        description="Sourced-fact extraction with a full audit trail.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    m = sub.add_parser("mine", help="mine candidates from a file, URL or feed")
    m.add_argument("--query", required=True, help="what you are looking for")
    m.add_argument("--input", help="candidates file (JSON or feed) on disk")
    m.add_argument("--url", help="a live URL or feed to fetch")
    m.add_argument("--urls", help="a file of URLs, one per line")
    m.add_argument("--format", default="auto", choices=["auto", "json", "rss", "html"])
    m.add_argument("--known", help="file of already-known claims, one per line")
    m.add_argument("--aliases", help="JSON object of entity aliases, canonical → [variants]")
    m.add_argument("--out", help="write a markdown report here")
    m.add_argument("--json", help="write the JSON report here")
    m.add_argument("--html", help="write a static HTML report here")
    m.add_argument("--max-age-days", type=int, default=90)
    m.add_argument("--duplicate-threshold", type=float, default=0.85)
    m.add_argument("--known-threshold", type=float, default=0.72)
    m.add_argument("--min-confidence", type=float, default=0.3)
    m.add_argument("--min-impact", type=float, default=0.0)
    m.add_argument("--since", help="only accept evidence observed at or after this ISO timestamp")
    m.add_argument("--until", help="only accept evidence observed before this ISO timestamp")
    m.add_argument("--min-interval", type=float, default=1.0, help="seconds between hits to one domain")
    m.add_argument("--per-domain-budget", type=int, default=20)
    m.add_argument("--timeout", type=float, default=15.0)
    m.add_argument("--ignore-robots", action="store_true", help="skip the robots.txt check")
    m.add_argument("--cache-dir", help="directory for the response cache")
    m.add_argument("--cache-ttl", type=int, default=3600, help="cache lifetime in seconds")
    m.set_defaults(func=cmd_mine)

    s = sub.add_parser("score", help="explain how one claim would be judged")
    s.add_argument("--claim", required=True)
    s.add_argument("--known", help="file of already-known claims")
    s.set_defaults(func=cmd_score)

    c = sub.add_parser("calibrate", help="hit rate by confidence band")
    c.add_argument("--outcomes", required=True, help="JSON array of {claim, confidence, held}")
    c.add_argument("--json", help="write the calibration JSON here")
    c.set_defaults(func=cmd_calibrate)

    v = sub.add_parser("serve", help="run the HTTP API")
    v.add_argument("--host", default="127.0.0.1")
    v.add_argument("--port", type=int, default=8080)
    v.set_defaults(func=cmd_serve)

    d = sub.add_parser("demo", help="run the built-in demo fixture")
    d.add_argument("--json", help="write the JSON report here")
    d.add_argument("--html", help="write the HTML report here")
    d.set_defaults(func=cmd_demo)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
