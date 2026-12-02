"""A built-in fixture so `provminer demo` shows the whole pipeline offline.

The candidates are deliberately mixed: good evidence, an opinion, a duplicate,
an already-known fact, a stale item and an unsourced claim. The demo output
should accept the good ones and reject the rest with a reason for each.
"""

from __future__ import annotations

from .models import Source
from .pipeline import Candidate


def demo_candidates() -> list[Candidate]:
    return [
        Candidate(
            claim="Nordex received a 1.2 GW turbine order from a Spanish utility in November 2026",
            source=Source(
                url="https://example.com/nordex-order",
                title="Nordex lands 1.2 GW Spanish order",
                publisher="Example Wire",
                published_at="2026-11-18T09:00:00Z",
            ),
            observed_at="2026-11-18T09:00:00Z",
            excerpt="The order covers 180 turbines for three projects in Aragon.",
            tags=["wind", "orders"],
            confidence=0.82,
        ),
        Candidate(
            claim="I think offshore wind will probably beat solar on cost by 2030",
            source=Source(url="https://example.com/opinion", title="A take"),
            observed_at="2026-11-20T00:00:00Z",
            confidence=0.6,
        ),
        Candidate(
            claim="Nordex received a 1.2 GW turbine order from a Spanish utility in November 2026",
            source=Source(url="https://example.org/syndicated", title="Syndicated copy"),
            observed_at="2026-11-19T00:00:00Z",
            confidence=0.8,
        ),
        Candidate(
            claim="EU gas storage stood at 94% of capacity at the start of November 2026",
            source=Source(url="https://example.com/gas-storage", title="Storage update"),
            observed_at="2026-11-02T00:00:00Z",
            confidence=0.88,
        ),
        Candidate(
            claim="German day-ahead power prices averaged 82 EUR/MWh in October 2026",
            source=Source(url="https://example.com/prices-2024", title="Old market report"),
            observed_at="2024-11-01T00:00:00Z",
            confidence=0.9,
        ),
        Candidate(
            claim="A new electrolyser factory opened somewhere in Europe recently",
            source=Source(url="about:blank", title="No link"),
            observed_at="2026-11-10T00:00:00Z",
            confidence=0.5,
        ),
    ]


def demo_known() -> list[str]:
    """Claims the forecaster has already priced in."""
    return [
        "EU gas storage stood at 94% of capacity at the start of November 2026",
        "German day-ahead power prices averaged 78 EUR/MWh in September 2026",
    ]
