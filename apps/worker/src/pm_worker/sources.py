"""Turn a run's input into candidates: either the ones supplied, or fetched pages."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pmcloud.settings import Settings
from pmcloud.ssrf import SSRFError, check_url, guarded_open
from provminer import Cache, Candidate, FetchError, HTTPFetcher, PageClaimExtractor, Source

logger = logging.getLogger(__name__)


@dataclass
class Gathered:
    candidates: list[Candidate]
    # URLs that produced nothing, and why. They go into the rejection log.
    errors: list[FetchError] = field(default_factory=list)
    fetched: int = 0


def candidates_from_input(items: list[dict[str, Any]]) -> list[Candidate]:
    """Rebuild library candidates from the validated request stored with the run."""
    return [
        Candidate(
            claim=item["claim"],
            source=Source(
                url=item["url"],
                title=item.get("title", ""),
                publisher=item.get("publisher", ""),
                published_at=item.get("published_at", ""),
            ),
            observed_at=item.get("observed_at", ""),
            excerpt=item.get("excerpt", ""),
            tags=list(item.get("tags", [])),
            confidence=float(item.get("confidence", 0.5)),
            extraction_note=item.get("extraction_note", ""),
        )
        for item in items
    ]


def fetch_candidates(
    urls: list[str], query: str, tenant_id: uuid.UUID, settings: Settings
) -> Gathered:
    """Fetch customer URLs through the SSRF guard and extract claims from each page.

    The guard runs twice: ``check_url`` up front, so a blocked URL gets a clear
    entry in the rejection log, and again inside ``guarded_open`` at connect
    time, which is the check that actually cannot be bypassed.
    """
    errors: list[FetchError] = []
    allowed: list[str] = []
    for url in urls:
        try:
            allowed.append(check_url(url))
        except SSRFError as exc:
            logger.warning("url blocked by ssrf guard", extra={"url": url, "reason": str(exc)})
            errors.append(FetchError(url, f"blocked by SSRF guard: {exc}"))

    if not allowed:
        return Gathered([], errors, 0)

    def opener(url: str, timeout: float, user_agent: str) -> bytes:
        return guarded_open(url, timeout, user_agent, max_bytes=settings.fetch_max_bytes)

    fetcher = HTTPFetcher(
        urls=allowed,
        extractor=PageClaimExtractor(),
        min_interval=settings.fetch_min_interval_seconds,
        timeout=settings.fetch_timeout_seconds,
        # Per-tenant directory: one customer's cached page is never served to another.
        cache=Cache(
            Path(settings.fetch_cache_dir) / str(tenant_id), ttl=settings.fetch_cache_ttl_seconds
        ),
    )
    # HTTPFetcher's transport seam. It is the only way to swap the opener
    # without modifying the library, and robots.txt requests go through it too.
    fetcher._opener = opener
    candidates = fetcher.fetch(query)
    errors.extend(fetcher.errors)
    return Gathered(candidates, errors, len(allowed))
