"""The gate pipeline.

A candidate flows through five gates in order. Each gate either passes it on
(enriching its provenance) or rejects it with a recorded reason. The order
matters: cheap structural checks run before expensive semantic ones, and the
novelty gate runs last because it needs the full accepted set to compare
against.

    ingest → verify → dedupe → novelty → score

Every gate is a pure function of (candidate, state), which makes the pipeline
trivially testable and lets you swap one gate without touching the others.

v0.1.0–v0.3.0 additions, all opt-in and all backwards compatible:

* ``since`` / ``until`` windowing, enforced in the verify gate
* a pluggable :class:`~provminer.similarity.Similarity` for dedupe and novelty
* numeric-conflict detection, so ``94%`` and ``84%`` are never "duplicates"
* impact scoring: confidence weighted by recency, source quality and
  specificity, recorded on every accepted item
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .models import (
    Evidence,
    Gate,
    MiningReport,
    ProvenanceStep,
    Rejection,
    RejectionReason,
    Source,
    fingerprint,
    parse_time,
)
from .similarity import JaccardSimilarity, Similarity, best_match
from .text import EntityResolver, numbers_conflict


@dataclass
class Candidate:
    """A raw claim plus its source, before any gate has judged it."""

    claim: str
    source: Source
    observed_at: str = ""
    excerpt: str = ""
    tags: list[str] = field(default_factory=list)
    confidence: float = 0.5
    # How this claim was found ("llm:...", "page-claims", "feed-title").
    extraction_note: str = ""


@dataclass
class PipelineConfig:
    """Knobs for the gates. Defaults are deliberately conservative."""

    # Reject evidence older than this many days. 0 disables the check.
    max_age_days: int = 90
    # Minimum similarity with an accepted claim to call it a duplicate.
    duplicate_threshold: float = 0.85
    # Minimum similarity with a known/background claim to call it already known.
    known_threshold: float = 0.72
    # Minimum confidence to accept.
    min_confidence: float = 0.3
    # Minimum impact score to accept. 0 disables the check.
    min_impact: float = 0.0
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
    # Inclusive lower / exclusive upper bound on observed_at (ISO 8601).
    since: str = ""
    until: str = ""
    # How to measure similarity. Defaults to numeric-aware Jaccard.
    similarity: Similarity | None = None
    # Entity aliases for canonicalisation.
    resolver: EntityResolver | None = None
    # Reject a claim whose numbers contradict an accepted claim's numbers.
    numeric_conflict_guard: bool = True
    # Weighting for the impact score. Must sum to anything; it is normalised.
    impact_weights: tuple[float, float, float] = (0.5, 0.3, 0.2)  # confidence, recency, specificity

    def similarity_engine(self) -> Similarity:
        if self.similarity is not None:
            return self.similarity
        return JaccardSimilarity(resolver=self.resolver)


class Pipeline:
    """Runs candidates through the gates and accumulates a report."""

    def __init__(self, query: str, config: PipelineConfig | None = None) -> None:
        self.config = config or PipelineConfig()
        self._validate_config()
        self.report = MiningReport(query=query)
        self._accepted_fingerprints: set[str] = set()
        self._similarity: Similarity = self.config.similarity_engine()

    def _validate_config(self) -> None:
        """Fail fast on a malformed window rather than mid-run."""
        for name in ("since", "until"):
            value = getattr(self.config, name)
            if not value:
                continue
            try:
                parse_time(value)
            except ValueError:
                raise ValueError(f"config.{name} is not a timestamp: {value!r}") from None
        if self.config.since and self.config.until and parse_time(self.config.since) >= parse_time(self.config.until):
            raise ValueError(f"config.since ({self.config.since}) must be before config.until ({self.config.until})")

    # -- gates ---------------------------------------------------------

    def _gate_ingest(self, c: Candidate) -> Rejection | None:
        if not c.claim.strip():
            return Rejection(c.claim, RejectionReason.NO_SOURCE, Gate.INGEST, "empty claim")
        if not c.source.url.startswith(("http://", "https://")):
            return Rejection(
                c.claim,
                RejectionReason.NO_SOURCE,
                Gate.INGEST,
                f"source url is not http(s): {c.source.url!r}",
                c.source.url,
            )
        if self.config.blocked_domains and c.source.domain in self.config.blocked_domains:
            return Rejection(
                c.claim,
                RejectionReason.UNVERIFIABLE,
                Gate.INGEST,
                f"blocked domain {c.source.domain}",
                c.source.url,
            )
        return None

    def _gate_verify(self, c: Candidate) -> Rejection | None:
        lowered = c.claim.lower()
        for marker in self.config.opinion_markers:
            if marker in lowered:
                return Rejection(
                    c.claim,
                    RejectionReason.OPINION,
                    Gate.VERIFY,
                    f"opinion marker {marker!r}",
                    c.source.url,
                )

        if c.observed_at:
            try:
                observed = parse_time(c.observed_at)
            except ValueError:
                return Rejection(
                    c.claim,
                    RejectionReason.UNVERIFIABLE,
                    Gate.VERIFY,
                    f"unparseable observed_at {c.observed_at!r}",
                    c.source.url,
                )

            if self.config.max_age_days > 0:
                cutoff = datetime.now(timezone.utc) - timedelta(days=self.config.max_age_days)
                if observed < cutoff:
                    return Rejection(
                        c.claim,
                        RejectionReason.STALE,
                        Gate.VERIFY,
                        f"observed {observed.date()}, older than {self.config.max_age_days}d",
                        c.source.url,
                    )

            window = self._window_rejection(c, observed)
            if window is not None:
                return window
        elif self.config.since or self.config.until:
            # A window was requested but this candidate has no observation
            # time, so it cannot be shown to fall inside it. Accepting it would
            # silently widen the window to "everything undated".
            return Rejection(
                c.claim,
                RejectionReason.OUT_OF_SCOPE,
                Gate.VERIFY,
                "no observed_at, so it cannot be placed in the requested window",
                c.source.url,
            )

        return None

    def _window_rejection(self, c: Candidate, observed: datetime) -> Rejection | None:
        """Enforce ``since`` / ``until`` on the observation time."""
        if self.config.since:
            try:
                start = parse_time(self.config.since)
            except ValueError:
                raise ValueError(f"config.since is not a timestamp: {self.config.since!r}") from None
            if observed < start:
                return Rejection(
                    c.claim,
                    RejectionReason.OUT_OF_SCOPE,
                    Gate.VERIFY,
                    f"observed {observed.date()} before window start {start.date()}",
                    c.source.url,
                )
        if self.config.until:
            try:
                end = parse_time(self.config.until)
            except ValueError:
                raise ValueError(f"config.until is not a timestamp: {self.config.until!r}") from None
            if observed >= end:
                return Rejection(
                    c.claim,
                    RejectionReason.OUT_OF_SCOPE,
                    Gate.VERIFY,
                    f"observed {observed.date()} at or after window end {end.date()}",
                    c.source.url,
                )
        return None

    def _gate_dedupe(self, c: Candidate) -> Rejection | None:
        fp = fingerprint(c.claim)
        if fp in self._accepted_fingerprints:
            return Rejection(
                c.claim,
                RejectionReason.DUPLICATE,
                Gate.DEDUPE,
                f"identical fingerprint {fp}",
                c.source.url,
            )

        # Numeric guard: two claims that assert different values for the same
        # dimension are different facts, however similar the words are.
        if self.config.numeric_conflict_guard:
            for existing in self.report.evidence:
                if numbers_conflict(c.claim, existing.claim):
                    continue  # never a duplicate of this one
                sim = self._similarity.score(c.claim, existing.claim)
                if sim >= self.config.duplicate_threshold:
                    return Rejection(
                        c.claim,
                        RejectionReason.DUPLICATE,
                        Gate.DEDUPE,
                        f"{sim:.0%} overlap with {existing.fingerprint}",
                        c.source.url,
                    )
            return None

        for existing in self.report.evidence:
            sim = self._similarity.score(c.claim, existing.claim)
            if sim >= self.config.duplicate_threshold:
                return Rejection(
                    c.claim,
                    RejectionReason.DUPLICATE,
                    Gate.DEDUPE,
                    f"{sim:.0%} overlap with {existing.fingerprint}",
                    c.source.url,
                )
        return None

    def _gate_novelty(self, c: Candidate, known: Sequence[str]) -> Rejection | None:
        if not known:
            return None
        sim, match = best_match(c.claim, known, self._similarity)
        if sim >= self.config.known_threshold:
            return Rejection(
                c.claim,
                RejectionReason.ALREADY_KNOWN,
                Gate.NOVELTY,
                f"{sim:.0%} overlap with known claim: {match[:60]}",
                c.source.url,
            )
        return None

    def _gate_score(self, c: Candidate) -> Rejection | None:
        if c.confidence < self.config.min_confidence:
            return Rejection(
                c.claim,
                RejectionReason.LOW_CONFIDENCE,
                Gate.SCORE,
                f"confidence {c.confidence:.2f} < {self.config.min_confidence:.2f}",
                c.source.url,
            )
        if self.config.min_impact > 0:
            impact = self.impact(c)
            if impact < self.config.min_impact:
                return Rejection(
                    c.claim,
                    RejectionReason.LOW_CONFIDENCE,
                    Gate.SCORE,
                    f"impact {impact:.2f} < {self.config.min_impact:.2f}",
                    c.source.url,
                )
        return None

    # -- impact --------------------------------------------------------

    def impact(self, c: Candidate) -> float:
        """Expected impact in ``[0, 1]``: confidence × recency × specificity.

        Not a prediction of importance — a transparent, auditable weighting of
        three things a reader can check: how sure the caller was, how fresh the
        evidence is, and how much concrete detail (numbers, dates, entities)
        the claim carries. Weights come from ``config.impact_weights``.
        """
        w_conf, w_rec, w_spec = self.config.impact_weights
        total_w = (w_conf + w_rec + w_spec) or 1.0

        confidence = max(0.0, min(1.0, c.confidence))
        recency = self._recency(c)
        specificity = self._specificity(c.claim)

        return round((w_conf * confidence + w_rec * recency + w_spec * specificity) / total_w, 4)

    def _recency(self, c: Candidate) -> float:
        """1.0 for today, decaying linearly to 0.0 at ``max_age_days``."""
        if not c.observed_at:
            return 0.5  # unknown age is neither fresh nor stale
        try:
            observed = parse_time(c.observed_at)
        except ValueError:
            return 0.0
        horizon = self.config.max_age_days or 90
        age_days = (datetime.now(timezone.utc) - observed).total_seconds() / 86400
        if age_days <= 0:
            return 1.0
        return max(0.0, min(1.0, 1.0 - age_days / horizon))

    @staticmethod
    def _specificity(claim: str) -> float:
        """How much checkable detail a claim carries, in ``[0, 1]``.

        Counts numbers and capitalised multi-word entities; saturates at three
        of either, because a fourth number does not make a claim more useful.
        """
        import re

        numbers = len(re.findall(r"\d+(?:[.,]\d+)?", claim))
        entities = len(re.findall(r"\b[A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)*", claim))
        return min(1.0, (min(numbers, 3) + min(entities, 3)) / 6.0)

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
                impact=self.impact(c),
                extraction_note=c.extraction_note,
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
