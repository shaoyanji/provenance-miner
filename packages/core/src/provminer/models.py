"""Core data model for provenance-miner.

Everything the pipeline produces is one of three things:

* an ``Evidence`` item that survived every gate, carrying a full provenance
  chain back to the bytes it came from;
* a ``Rejection`` recording why a candidate was thrown away;
* a ``MiningReport`` that bundles both, so a judge can see the reasoning and
  not just the output.

The rejection log is the point. A tool that only shows you what it kept is
unfalsifiable; a tool that shows you what it dropped and why can be audited.
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class RejectionReason(str, Enum):
    """Why a candidate evidence item was dropped."""

    NO_SOURCE = "no_source"
    UNVERIFIABLE = "unverifiable"
    ALREADY_KNOWN = "already_known"
    DUPLICATE = "duplicate"
    OPINION = "opinion"
    STALE = "stale"
    LOW_CONFIDENCE = "low_confidence"
    OUT_OF_SCOPE = "out_of_scope"


class Gate(str, Enum):
    """The pipeline stage that produced a decision."""

    INGEST = "ingest"
    NORMALISE = "normalise"
    VERIFY = "verify"
    DEDUPE = "dedupe"
    NOVELTY = "novelty"
    SCORE = "score"


@dataclass(frozen=True)
class Source:
    """Where a piece of evidence came from."""

    url: str
    title: str = ""
    publisher: str = ""
    published_at: str = ""  # ISO 8601, UTC
    retrieved_at: str = ""

    def __post_init__(self) -> None:
        if not self.url:
            raise ValueError("source requires a url")

    @property
    def domain(self) -> str:
        """The bare hostname: no port, no userinfo, lowercased.

        A blocklist entry of ``example.com`` has to catch
        ``https://example.com:8443/x`` and ``https://user@example.com/x`` too,
        so the authority is parsed rather than regex-matched.
        """
        try:
            host = urllib.parse.urlsplit(self.url).hostname
        except ValueError:
            return ""
        return (host or "").lower()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProvenanceStep:
    """One hop in the chain from raw bytes to a published claim."""

    gate: Gate
    action: str
    detail: str = ""
    at: str = field(default_factory=lambda: _now())

    def to_dict(self) -> dict[str, Any]:
        return {"gate": self.gate.value, "action": self.action, "detail": self.detail, "at": self.at}


@dataclass
class Evidence:
    """A dated, sourced fact that passed every gate."""

    claim: str
    source: Source
    observed_at: str
    confidence: float
    provenance: list[ProvenanceStep] = field(default_factory=list)
    excerpt: str = ""
    tags: list[str] = field(default_factory=list)
    # Expected-impact score in [0, 1]; see Pipeline.impact.
    impact: float = 0.0
    # How the claim was found ("llm:...", "page-claims", "feed-title").
    extraction_note: str = ""

    @property
    def fingerprint(self) -> str:
        """Stable identity of the claim, independent of wording noise."""
        return fingerprint(self.claim)

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim": self.claim,
            "source": self.source.to_dict(),
            "observed_at": self.observed_at,
            "confidence": round(self.confidence, 4),
            "impact": round(self.impact, 4),
            "excerpt": self.excerpt,
            "tags": list(self.tags),
            "fingerprint": self.fingerprint,
            "extraction_note": self.extraction_note,
            "provenance": [s.to_dict() for s in self.provenance],
        }


@dataclass
class Rejection:
    """A candidate that was dropped, and exactly why."""

    claim: str
    reason: RejectionReason
    gate: Gate
    detail: str = ""
    source_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim": self.claim,
            "reason": self.reason.value,
            "gate": self.gate.value,
            "detail": self.detail,
            "source_url": self.source_url,
        }


@dataclass
class MiningReport:
    """The full output of one mining run: what was kept and what was not."""

    query: str
    evidence: list[Evidence] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)
    started_at: str = field(default_factory=lambda: _now())
    finished_at: str = ""

    def finish(self) -> MiningReport:
        self.finished_at = _now()
        return self

    @property
    def acceptance_rate(self) -> float:
        total = len(self.evidence) + len(self.rejections)
        return len(self.evidence) / total if total else 0.0

    def rejection_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for r in self.rejections:
            counts[r.reason.value] = counts.get(r.reason.value, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: -kv[1]))

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "summary": {
                "accepted": len(self.evidence),
                "rejected": len(self.rejections),
                "acceptance_rate": round(self.acceptance_rate, 4),
                "rejection_counts": self.rejection_counts(),
            },
            "evidence": [e.to_dict() for e in self.evidence],
            "rejections": [r.to_dict() for r in self.rejections],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    def to_markdown(self) -> str:
        return render_markdown(self)


_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "but",
        "by",
        "for",
        "from",
        "had",
        "has",
        "have",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "their",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "was",
        "were",
        "will",
        "with",
    ]
)

_NON_WORD = re.compile(r"[^a-z0-9 ]+")
_WS = re.compile(r"\s+")


def normalise(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace."""
    return _WS.sub(" ", _NON_WORD.sub(" ", text.lower())).strip()


def tokens(text: str) -> list[str]:
    """Content tokens of a string, stopwords removed."""
    return [t for t in normalise(text).split() if t not in _STOPWORDS and len(t) > 1]


def fingerprint(text: str) -> str:
    """Semantic-ish fingerprint: sorted content tokens, hashed.

    Word order and filler words do not change the fingerprint, so
    "Solar output rose 12% in Q3" and "in Q3, solar output rose 12%"
    collapse to the same identity.
    """
    key = " ".join(sorted(set(tokens(text))))
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def jaccard(a: str, b: str) -> float:
    """Token-set similarity in [0, 1]."""
    ta, tb = set(tokens(a)), set(tokens(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_time(value: str) -> datetime:
    """Parse an ISO 8601 timestamp, tolerating a trailing Z."""
    v = value.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(v)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def render_markdown(report: MiningReport) -> str:
    """Human-readable report: accepted evidence first, then the rejection log."""
    lines: list[str] = []
    lines.append(f"# Evidence report: {report.query}")
    lines.append("")
    s = report.to_dict()["summary"]
    lines.append(f"**{s['accepted']} accepted**, {s['rejected']} rejected ({s['acceptance_rate']:.0%} acceptance).")
    if s["rejection_counts"]:
        parts = ", ".join(f"{k} ×{v}" for k, v in s["rejection_counts"].items())
        lines.append(f"Rejections: {parts}")
    lines.append("")

    if report.evidence:
        lines.append("## Accepted evidence")
        lines.append("")
        for i, e in enumerate(report.evidence, 1):
            lines.append(f"### {i}. {e.claim}")
            lines.append("")
            lines.append(f"- **Source:** [{e.source.title or e.source.domain}]({e.source.url})")
            lines.append(f"- **Observed:** {e.observed_at}")
            lines.append(f"- **Confidence:** {e.confidence:.2f}")
            if e.impact:
                lines.append(f"- **Impact:** {e.impact:.2f}")
            lines.append(f"- **Fingerprint:** `{e.fingerprint}`")
            if e.extraction_note:
                lines.append(f"- **Extracted by:** {e.extraction_note}")
            if e.excerpt:
                lines.append(f"- **Excerpt:** “{e.excerpt}”")
            if e.provenance:
                chain = " → ".join(f"{p.gate.value}:{p.action}" for p in e.provenance)
                lines.append(f"- **Provenance:** {chain}")
            lines.append("")

    if report.rejections:
        lines.append("## Rejection log")
        lines.append("")
        lines.append("| Claim | Reason | Gate | Detail |")
        lines.append("| --- | --- | --- | --- |")
        for r in report.rejections:
            claim = r.claim.replace("|", "\\|")[:80]
            detail = r.detail.replace("|", "\\|")[:80]
            lines.append(f"| {claim} | `{r.reason.value}` | {r.gate.value} | {detail} |")
        lines.append("")

    return "\n".join(lines)
