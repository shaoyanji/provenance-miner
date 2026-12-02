"""The gate pipeline.

A candidate flows through five gates in order. Each gate either passes it on
(enriching its provenance) or rejects it with a recorded reason. The order
matters: cheap structural checks run before expensive semantic ones, and the
novelty gate runs last because it needs the full accepted set to compare
against.

    ingest → verify → dedupe → novelty → score

Every gate is a pure function of (candidate, state), which makes the pipeline
trivially testable and lets you swap one gate without touching the others.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Sequence

from .models import (
    Evidence,
    Gate,
    MiningReport,
    ProvenanceStep,
    Rejection,
    RejectionReason,
    Source,
    fingerprint,
    jaccard,
    parse_time,
)


@dataclass
class Candidate:
    """A raw claim plus its source, before any gate has judged it."""

    claim: str
    source: Source
    observed_at: str = ""
    excerpt: str = ""
    tags: list[str] = field(default_factory=list)
    confidence: float = 0.5


@dataclass
class PipelineConfig:
    """Knobs for the gates. Defaults are deliberately conservative."""

    # Reject evidence older than this many days. 0 disables the check.
    max_age_days: int = 90
    # Minimum token-set overlap with an accepted claim to call it a duplicate.
    duplicate_threshold: float = 0.85
    # Minimum overlap with a known/background claim to call it already known.
    known_threshold: float = 0.72
    # Minimum confidence to accept.
    min_confidence: float = 0.3
    # Domains that are never acceptable as a source.
    blocked_domains: tuple[str, ...] = ()
    # Phrases that mark a claim as opinion rather than fact.
    opinion_markers: tuple[str, ...] = (
        "i think",
        "i believe",
        "in my opinion",
        "feels like",
        "probably will",
        "should be",
        "everyone knows",
        "obviously",
    )


class Pipeline:
    """Runs candidates through the gates and accumulates a report."""

    def __init__(self, query: str, config: PipelineConfig | None = None) -> None:
        self.config = config or PipelineConfig()
        self.report = MiningReport(query=query)
        self._accepted_fingerprints: set[str] = set()

    # -- gates ---------------------------------------------------------

    def _gate_ingest(self, c: Candidate) -> Rejection | None:
        if not c.claim.strip():
            return Rejection(c.claim, RejectionReason.NO_SOURCE, Gate.INGEST, "empty claim")
        if not c.source.url.startswith(("http://", "https://")):
            return Rejection(
                c.claim, RejectionReason.NO_SOURCE, Gate.INGEST,
                f"source url is not http(s): {c.source.url!r}", c.source.url,
            )
        if self.config.blocked_domains and c.source.domain in self.config.blocked_domains:
            return Rejection(
                c.claim, RejectionReason.UNVERIFIABLE, Gate.INGEST,
                f"blocked domain {c.source.domain}", c.source.url,
            )
        return None

    def _gate_verify(self, c: Candidate) -> Rejection | None:
        lowered = c.claim.lower()
        for marker in self.config.opinion_markers:
            if marker in lowered:
                return Rejection(
                    c.claim, RejectionReason.OPINION, Gate.VERIFY,
                    f"opinion marker {marker!r}", c.source.url,
                )
        if c.observed_at:
            try:
                observed = parse_time(c.observed_at)
            except ValueError:
                return Rejection(
                    c.claim, RejectionReason.UNVERIFIABLE, Gate.VERIFY,
                    f"unparseable observed_at {c.observed_at!r}", c.source.url,
                )
            if self.config.max_age_days > 0:
                cutoff = datetime.now(timezone.utc) - timedelta(days=self.config.max_age_days)
                if observed < cutoff:
                    return Rejection(
                        c.claim, RejectionReason.STALE, Gate.VERIFY,
                        f"observed {observed.date()}, older than {self.config.max_age_days}d",
                        c.source.url,
                    )
        return None

    def _gate_dedupe(self, c: Candidate) -> Rejection | None:
        fp = fingerprint(c.claim)
        if fp in self._accepted_fingerprints:
            return Rejection(
                c.claim, RejectionReason.DUPLICATE, Gate.DEDUPE,
                f"identical fingerprint {fp}", c.source.url,
            )
        for existing in self.report.evidence:
            sim = jaccard(c.claim, existing.claim)
            if sim >= self.config.duplicate_threshold:
                return Rejection(
                    c.claim, RejectionReason.DUPLICATE, Gate.DEDUPE,
                    f"{sim:.0%} overlap with {existing.fingerprint}", c.source.url,
                )
        return None

    def _gate_novelty(self, c: Candidate, known: Sequence[str]) -> Rejection | None:
        for k in known:
            sim = jaccard(c.claim, k)
            if sim >= self.config.known_threshold:
                return Rejection(
                    c.claim, RejectionReason.ALREADY_KNOWN, Gate.NOVELTY,
                    f"{sim:.0%} overlap with known claim", c.source.url,
                )
        return None

    def _gate_score(self, c: Candidate) -> Rejection | None:
        if c.confidence < self.config.min_confidence:
            return Rejection(
                c.claim, RejectionReason.LOW_CONFIDENCE, Gate.SCORE,
                f"confidence {c.confidence:.2f} < {self.config.min_confidence:.2f}",
                c.source.url,
            )
        return None

    # -- driver --------------------------------------------------------

    def run(self, candidates: Sequence[Candidate], known: Sequence[str] = ()) -> MiningReport:
        """Push candidates through every gate and return the finished report."""
        for c in candidates:
            steps = [ProvenanceStep(Gate.INGEST, "accepted", c.source.domain)]

            rejection = self._gate_ingest(c)
            if rejection is None:
                steps.append(ProvenanceStep(Gate.VERIFY, "passed"))
                rejection = self._gate_verify(c)
            if rejection is None:
                steps.append(ProvenanceStep(Gate.DEDUPE, "passed"))
                rejection = self._gate_dedupe(c)
            if rejection is None:
                steps.append(ProvenanceStep(Gate.NOVELTY, "passed"))
                rejection = self._gate_novelty(c, known)
            if rejection is None:
                steps.append(ProvenanceStep(Gate.SCORE, "passed"))
                rejection = self._gate_score(c)

            if rejection is not None:
                self.report.rejections.append(rejection)
                continue

            ev = Evidence(
                claim=c.claim.strip(),
                source=c.source,
                observed_at=c.observed_at,
                confidence=c.confidence,
                provenance=steps,
                excerpt=c.excerpt,
                tags=list(c.tags),
            )
            self.report.evidence.append(ev)
            self._accepted_fingerprints.add(ev.fingerprint)

        return self.report.finish()


def run_pipeline(
    query: str,
    candidates: Sequence[Candidate],
    known: Sequence[str] = (),
    config: PipelineConfig | None = None,
) -> MiningReport:
    """Convenience wrapper for a single run."""
    return Pipeline(query, config).run(candidates, known)
