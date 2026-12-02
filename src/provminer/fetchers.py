"""Pluggable fetchers.

A fetcher turns a query into ``Candidate`` objects. v0.0.1 ships three that
need no network and no API key, so the pipeline is testable and demoable
offline:

* ``StaticFetcher`` — candidates you hand it, for tests and fixtures
* ``JSONFileFetcher`` — a JSON array of candidate objects on disk
* ``RSSFetcher`` — parses an RSS/Atom feed you already downloaded

A live HTTP fetcher is deliberately not in v0.0.1: it would make the default
path depend on the network and on someone else's rate limits. The interface is
the seam where one drops in.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Protocol, Sequence

from .models import Source
from .pipeline import Candidate


class Fetcher(Protocol):
    """Anything that can turn a query into candidates."""

    name: str

    def fetch(self, query: str) -> list[Candidate]: ...


@dataclass
class StaticFetcher:
    """Returns a fixed list of candidates. For tests and demos."""

    candidates: list[Candidate]
    name: str = "static"

    def fetch(self, query: str) -> list[Candidate]:
        return list(self.candidates)


@dataclass
class JSONFileFetcher:
    """Reads candidates from a JSON array on disk.

    Each object may carry: claim (required), url (required), title, publisher,
    published_at, observed_at, excerpt, tags, confidence.
    """

    path: Path
    name: str = "json-file"

    def fetch(self, query: str) -> list[Candidate]:
        raw = json.loads(Path(self.path).read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError(f"{self.path}: expected a JSON array of candidates")
        out: list[Candidate] = []
        for i, item in enumerate(raw):
            if "claim" not in item or "url" not in item:
                raise ValueError(f"{self.path}: item {i} needs 'claim' and 'url'")
            out.append(
                Candidate(
                    claim=item["claim"],
                    source=Source(
                        url=item["url"],
                        title=item.get("title", ""),
                        publisher=item.get("publisher", ""),
                        published_at=item.get("published_at", ""),
                        retrieved_at=item.get("retrieved_at", ""),
                    ),
                    observed_at=item.get("observed_at", ""),
                    excerpt=item.get("excerpt", ""),
                    tags=list(item.get("tags", [])),
                    confidence=float(item.get("confidence", 0.5)),
                )
            )
        return out


_ATOM = "{http://www.w3.org/2005/Atom}"


@dataclass
class RSSFetcher:
    """Parses an RSS 2.0 or Atom feed already on disk into candidates.

    The item's title becomes the claim and its link becomes the source. This is
    crude on purpose: a real extractor would run a model over the item body,
    which is exactly the v0.1.0 upgrade.
    """

    path: Path
    name: str = "rss"

    def fetch(self, query: str) -> list[Candidate]:
        tree = ET.parse(self.path)
        root = tree.getroot()

        items = root.findall(".//item")  # RSS 2.0
        if items:
            return [self._from_rss(it) for it in items]

        entries = root.findall(f".//{_ATOM}entry")  # Atom
        if entries:
            return [self._from_atom(en) for en in entries]

        raise ValueError(f"{self.path}: no RSS <item> or Atom <entry> elements found")

    @staticmethod
    def _from_rss(item: ET.Element) -> Candidate:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        desc = _strip_tags(item.findtext("description") or "")
        return Candidate(
            claim=title,
            source=Source(url=link or "about:blank", title=title, published_at=pub),
            excerpt=desc[:280],
        )

    @staticmethod
    def _from_atom(entry: ET.Element) -> Candidate:
        title = (entry.findtext(f"{_ATOM}title") or "").strip()
        link_el = entry.find(f"{_ATOM}link")
        link = link_el.get("href", "") if link_el is not None else ""
        updated = (entry.findtext(f"{_ATOM}updated") or "").strip()
        summary = _strip_tags(entry.findtext(f"{_ATOM}summary") or "")
        return Candidate(
            claim=title,
            source=Source(url=link or "about:blank", title=title, published_at=updated),
            excerpt=summary[:280],
        )


_TAG = re.compile(r"<[^>]+>")


def _strip_tags(html: str) -> str:
    return re.sub(r"\s+", " ", _TAG.sub(" ", html)).strip()
