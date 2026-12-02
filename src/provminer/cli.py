"""CLI for provenance-miner.

    provminer mine --query "solar output Q3" --input candidates.json --out report.md
    provminer mine --query "..." --input feed.xml --format rss --json report.json
    provminer score --claim "..." --known known.txt
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .fetchers import JSONFileFetcher, RSSFetcher, StaticFetcher
from .models import fingerprint, jaccard, tokens
from .pipeline import Candidate, Pipeline, PipelineConfig


def _build_fetcher(path: str, fmt: str):
    p = Path(path)
    if not p.exists():
        raise SystemExit(f"provminer: input not found: {path}")
    if fmt == "auto":
        fmt = "rss" if p.suffix.lower() in {".xml", ".rss", ".atom"} else "json"
    if fmt == "rss":
        return RSSFetcher(p)
    if fmt == "json":
        return JSONFileFetcher(p)
    raise SystemExit(f"provminer: unknown format {fmt!r}")


def cmd_mine(args: argparse.Namespace) -> int:
    fetcher = _build_fetcher(args.input, args.format)
    candidates = fetcher.fetch(args.query)

    known: list[str] = []
    if args.known:
        known = [
            line.strip()
            for line in Path(args.known).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]

    config = PipelineConfig(
        max_age_days=args.max_age_days,
        duplicate_threshold=args.duplicate_threshold,
        known_threshold=args.known_threshold,
        min_confidence=args.min_confidence,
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

    s = report.to_dict()["summary"]
    print(
        f"{s['accepted']} accepted / {s['rejected']} rejected "
        f"({s['acceptance_rate']:.0%} acceptance)",
        file=sys.stderr,
    )
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    """Explain how one claim would be judged against a known set."""
    known: list[str] = []
    if args.known:
        known = [
            line.strip()
            for line in Path(args.known).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]
    print(f"claim:       {args.claim}")
    print(f"fingerprint: {fingerprint(args.claim)}")
    print(f"tokens:      {' '.join(tokens(args.claim))}")
    if known:
        scored = sorted(((jaccard(args.claim, k), k) for k in known), reverse=True)
        print("closest known claims:")
        for sim, k in scored[:5]:
            print(f"  {sim:5.1%}  {k[:90]}")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    """Run the pipeline over a built-in fixture so the tool shows something."""
    from .demo import demo_candidates, demo_known

    report = Pipeline("demo: energy market catalysts").run(demo_candidates(), demo_known())
    if args.json:
        Path(args.json).write_text(report.to_json(), encoding="utf-8")
        print(f"wrote {args.json}", file=sys.stderr)
    print(report.to_markdown())
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="provminer",
        description="Sourced-fact extraction with a full audit trail.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    m = sub.add_parser("mine", help="mine candidates from an input file")
    m.add_argument("--query", required=True, help="what you are looking for")
    m.add_argument("--input", required=True, help="candidates file (JSON or feed)")
    m.add_argument("--format", default="auto", choices=["auto", "json", "rss"])
    m.add_argument("--known", help="file of already-known claims, one per line")
    m.add_argument("--out", help="write a markdown report here")
    m.add_argument("--json", help="write the JSON report here")
    m.add_argument("--max-age-days", type=int, default=90)
    m.add_argument("--duplicate-threshold", type=float, default=0.85)
    m.add_argument("--known-threshold", type=float, default=0.72)
    m.add_argument("--min-confidence", type=float, default=0.3)
    m.set_defaults(func=cmd_mine)

    s = sub.add_parser("score", help="explain how one claim would be judged")
    s.add_argument("--claim", required=True)
    s.add_argument("--known", help="file of already-known claims")
    s.set_defaults(func=cmd_score)

    d = sub.add_parser("demo", help="run the built-in demo fixture")
    d.add_argument("--json", help="write the JSON report here")
    d.set_defaults(func=cmd_demo)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
