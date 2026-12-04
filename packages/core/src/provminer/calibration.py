"""Calibration: did your confidence mean anything?

A pipeline that says "confidence 0.9" is making a promise. Calibration is the
test of that promise: of the items you called 90% confident, how many actually
held up?

This module takes a set of *outcomes* — for each accepted claim, whether it
later turned out to be true — and reports, per confidence band, the predicted
confidence against the observed hit rate. That is the whole of a reliability
diagram, in text, with no plotting dependency.

The interesting number is not the hit rate. It is the **gap**: a band whose
observed rate sits far below its predicted confidence is a band you should stop
trusting, and the report names it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .models import MiningReport

# Default bands: [0.0, 0.5), [0.5, 0.6), ... [0.9, 1.0]
DEFAULT_BANDS: tuple[float, ...] = (0.0, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)


@dataclass
class Outcome:
    """One accepted claim and whether it held up."""

    claim: str
    confidence: float
    held: bool
    fingerprint: str = ""

    def __post_init__(self) -> None:
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError(f"confidence must be in [0, 1], got {self.confidence}")


@dataclass
class Band:
    """One confidence band and what actually happened in it."""

    low: float
    high: float
    total: int = 0
    held: int = 0
    confidence_sum: float = 0.0

    @property
    def hit_rate(self) -> float:
        return self.held / self.total if self.total else 0.0

    @property
    def midpoint(self) -> float:
        return (self.low + self.high) / 2

    @property
    def mean_confidence(self) -> float:
        """The band's actual mean confidence, falling back to its midpoint.

        The midpoint is a poor stand-in for a wide band: an outcome at 0.49 in
        the 0.0-0.5 band would be scored as a 0.25 prediction, which can hide
        real overconfidence. Use what was actually claimed.
        """
        if self.total and self.confidence_sum > 0:
            return self.confidence_sum / self.total
        return self.midpoint

    @property
    def gap(self) -> float:
        """Predicted confidence minus observed hit rate.

        Positive means overconfident: you claimed more than you delivered.
        """
        return self.mean_confidence - self.hit_rate

    @property
    def label(self) -> str:
        return f"{self.low:.1f}–{self.high:.1f}"

    def to_dict(self) -> dict[str, object]:
        return {
            "band": self.label,
            "total": self.total,
            "held": self.held,
            "hit_rate": round(self.hit_rate, 4),
            "midpoint": round(self.midpoint, 4),
            "mean_confidence": round(self.mean_confidence, 4),
            "gap": round(self.gap, 4),
        }


@dataclass
class CalibrationReport:
    """Hit rate per confidence band, plus the headline numbers."""

    outcomes: list[Outcome] = field(default_factory=list)
    bands: list[Band] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.outcomes)

    @property
    def held(self) -> int:
        return sum(1 for o in self.outcomes if o.held)

    @property
    def hit_rate(self) -> float:
        return self.held / self.total if self.total else 0.0

    @property
    def mean_confidence(self) -> float:
        return sum(o.confidence for o in self.outcomes) / self.total if self.total else 0.0

    @property
    def brier(self) -> float:
        """Brier score: mean squared error of confidence against outcome.

        0.0 is perfect, 0.25 is the score of always saying 0.5, and anything
        above 0.25 is worse than a coin flip.
        """
        if not self.total:
            return 0.0
        return sum((o.confidence - (1.0 if o.held else 0.0)) ** 2 for o in self.outcomes) / self.total

    @property
    def worst_band(self) -> Band | None:
        """The band with the largest positive gap (most overconfident)."""
        over = [b for b in self.bands if b.total and b.gap > 0]
        return max(over, key=lambda b: b.gap) if over else None

    def to_dict(self) -> dict[str, object]:
        return {
            "total": self.total,
            "held": self.held,
            "hit_rate": round(self.hit_rate, 4),
            "mean_confidence": round(self.mean_confidence, 4),
            "brier": round(self.brier, 4),
            "bands": [b.to_dict() for b in self.bands],
        }

    def to_markdown(self) -> str:
        lines = ["# Calibration report", ""]
        if not self.total:
            lines.append("No outcomes recorded.")
            return "\n".join(lines)

        lines.append(
            f"**{self.held}/{self.total} held** ({self.hit_rate:.0%} hit rate), "
            f"mean confidence {self.mean_confidence:.2f}, Brier {self.brier:.3f}."
        )
        lines.append("")
        lines.append("| Band | n | Held | Hit rate | Predicted | Gap |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for b in self.bands:
            if not b.total:
                continue
            lines.append(f"| {b.label} | {b.total} | {b.held} | {b.hit_rate:.0%} | {b.mean_confidence:.2f} | {b.gap:+.2f} |")
        lines.append("")

        worst = self.worst_band
        if worst is not None:
            lines.append(
                f"**Overconfident band:** {worst.label} claims held up {worst.hit_rate:.0%} "
                f"of the time against a predicted {worst.mean_confidence:.2f} "
                f"(gap {worst.gap:+.2f}). Discount this band."
            )
        else:
            lines.append("No band is overconfident: observed hit rates meet or beat predicted confidence.")
        lines.append("")
        return "\n".join(lines)


def calibrate(
    outcomes: Iterable[Outcome],
    bands: Sequence[float] = DEFAULT_BANDS,
) -> CalibrationReport:
    """Bucket outcomes into confidence bands and score each one."""
    if len(bands) < 2:
        raise ValueError("need at least two band edges")
    if list(bands) != sorted(bands):
        raise ValueError("band edges must be ascending")

    items = list(outcomes)
    buckets = [Band(low=bands[i], high=bands[i + 1]) for i in range(len(bands) - 1)]

    for o in items:
        for i, b in enumerate(buckets):
            last = i == len(buckets) - 1
            if (b.low <= o.confidence < b.high) or (last and o.confidence == b.high):
                b.total += 1
                b.confidence_sum += o.confidence
                if o.held:
                    b.held += 1
                break

    return CalibrationReport(outcomes=items, bands=buckets)


def outcomes_from_report(
    report: MiningReport,
    verdicts: Mapping[str, bool],
) -> list[Outcome]:
    """Build outcomes from a :class:`MiningReport` and a fingerprint→held map.

    ``verdicts`` maps a claim fingerprint to whether it held up. Claims with no
    verdict are skipped rather than assumed true: an unjudged claim is not
    evidence about your calibration.
    """
    out: list[Outcome] = []
    for e in report.evidence:
        fp = e.fingerprint
        if fp in verdicts:
            out.append(Outcome(e.claim, e.confidence, verdicts[fp], fp))
    return out
