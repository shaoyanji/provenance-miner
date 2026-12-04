"""Fetchers: turn a query into candidates.

v0.0.1 shipped three offline fetchers. v0.1.0 adds the real-input path:

* ``HTTPFetcher`` — polite live fetching with a per-domain rate limit, a
  per-domain request budget, robots.txt awareness and an on-disk cache.
* ``URLListFetcher`` — a file of URLs, fetched and turned into candidates.
* ``FeedURLFetcher`` — a live RSS/Atom feed URL.

The offline fetchers (``StaticFetcher``, ``JSONFileFetcher``, ``RSSFetcher``)
are unchanged and remain the default for tests: the test suite never touches
the network.

Design rules for the live path:

* **Polite by default.** One request per domain per ``min_interval`` seconds,
  a hard ``per_domain_budget``, an identifying User-Agent, and a robots.txt
  check that fails *closed* on a disallow.
* **Cache first.** A cached response is reused until ``cache_ttl`` seconds have
  passed, so re-running a mine does not re-hit anyone's server.
* **Never silent.** A fetch that fails is recorded, not swallowed: the caller
  gets a ``FetchError`` per URL so the rejection log can explain the gap.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .models import Source
from .pipeline import Candidate

DEFAULT_USER_AGENT = "provminer/0.1 (+https://github.com/shaoyanji/provenance-miner)"


class Fetcher(Protocol):
    """Anything that can turn a query into candidates."""

    name: str

    def fetch(self, query: str) -> list[Candidate]: ...


@dataclass
class FetchError:
    """A URL that could not be turned into candidates, and why."""

    url: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"url": self.url, "reason": self.reason}


# --------------------------------------------------------------------------
# offline fetchers (v0.0.1, unchanged behaviour)
# --------------------------------------------------------------------------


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
    which is exactly what ``provminer.extract`` now does.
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


def parse_feed_bytes(data: bytes, *, source_url: str = "") -> list[Candidate]:
    """Parse RSS/Atom bytes into candidates. Shared by file and HTTP fetchers."""
    root = ET.fromstring(data)

    items = root.findall(".//item")
    if items:
        return [RSSFetcher._from_rss(it) for it in items]

    entries = root.findall(f".//{_ATOM}entry")
    if entries:
        return [RSSFetcher._from_atom(en) for en in entries]

    raise ValueError(f"{source_url or 'feed'}: no RSS <item> or Atom <entry> elements found")


# --------------------------------------------------------------------------
# cache
# --------------------------------------------------------------------------


@dataclass
class Cache:
    """A tiny on-disk response cache.

    Keyed by URL, storing the body and the fetch time. ``ttl`` of 0 disables
    reads (every call re-fetches) but still writes, which is what you want when
    you want a warm cache for the next run but fresh data now.
    """

    directory: Path
    ttl: int = 3600

    def _path(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode()).hexdigest()[:32]
        return Path(self.directory) / f"{digest}.json"

    def get(self, url: str) -> bytes | None:
        if self.ttl <= 0:
            return None
        p = self._path(url)
        if not p.exists():
            return None
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if payload.get("url") != url:
            return None
        if time.time() - float(payload.get("at", 0)) > self.ttl:
            return None
        body = payload.get("body")
        if not isinstance(body, str):
            return None
        return body.encode("utf-8")

    def put(self, url: str, body: bytes) -> None:
        p = self._path(url)
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = {"url": url, "at": time.time(), "body": body.decode("utf-8", "replace")}
        p.write_text(json.dumps(payload), encoding="utf-8")


# --------------------------------------------------------------------------
# robots.txt
# --------------------------------------------------------------------------


@dataclass
class RobotsPolicy:
    """A minimal robots.txt check.

    Only the ``User-agent: *`` group is honoured, and only ``Disallow`` rules
    that are a prefix of the path. That is the common case and it fails closed:
    if a rule matches, we do not fetch.
    """

    disallow: tuple[str, ...] = ()
    allow: tuple[str, ...] = ()

    @classmethod
    def parse(cls, text: str) -> RobotsPolicy:
        disallow: list[str] = []
        allow: list[str] = []
        applies = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line or ":" not in line:
                continue
            key, _, value = line.partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                applies = value == "*"
            elif applies and key == "disallow" and value:
                disallow.append(value)
            elif applies and key == "allow" and value:
                allow.append(value)
        return cls(tuple(disallow), tuple(allow))

    def allows(self, path: str) -> bool:
        if not path:
            path = "/"
        # Longest matching rule wins, as in the real spec.
        best_len, verdict = -1, True
        for rule in self.allow:
            if path.startswith(rule) and len(rule) > best_len:
                best_len, verdict = len(rule), True
        for rule in self.disallow:
            if path.startswith(rule) and len(rule) > best_len:
                best_len, verdict = len(rule), False
        return verdict


# --------------------------------------------------------------------------
# HTTP fetcher
# --------------------------------------------------------------------------


@dataclass
class HTTPFetcher:
    """Fetches URLs politely and turns the responses into candidates.

    ``urls`` is the seed set. Each response is handed to ``extractor`` — a
    callable ``(url, body_bytes) -> list[Candidate]`` — so the fetcher stays
    about *transport* and the extraction strategy stays swappable. The default
    extractor treats a feed as a feed and an HTML page as one candidate whose
    claim is the page title.

    Politeness knobs:

    ``min_interval``      seconds between requests to the same domain
    ``per_domain_budget`` hard cap on requests per domain per run
    ``respect_robots``    check robots.txt before the first request per domain
    ``cache``             a :class:`Cache`, or ``None`` to always fetch
    """

    urls: Sequence[str]
    extractor: Callable[[str, bytes], list[Candidate]] | None = None
    user_agent: str = DEFAULT_USER_AGENT
    min_interval: float = 1.0
    per_domain_budget: int = 20
    respect_robots: bool = True
    cache: Cache | None = None
    timeout: float = 15.0
    name: str = "http"

    errors: list[FetchError] = field(default_factory=list, init=False)

    # injected in tests so nothing touches the network
    _opener: Callable[[str, float, str], bytes] | None = field(default=None, init=False, repr=False)
    _clock: Callable[[], float] = field(default=time.monotonic, init=False, repr=False)
    _sleeper: Callable[[float], None] = field(default=time.sleep, init=False, repr=False)
    _last_hit: dict[str, float] = field(default_factory=dict, init=False, repr=False)
    _hits: dict[str, int] = field(default_factory=dict, init=False, repr=False)
    _robots: dict[str, RobotsPolicy] = field(default_factory=dict, init=False, repr=False)

    def _default_opener(self, url: str, timeout: float, user_agent: str) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": user_agent})
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            body: bytes = resp.read()
            return body

    def _get(self, url: str) -> bytes:
        opener = self._opener or self._default_opener
        return opener(url, self.timeout, self.user_agent)

    @staticmethod
    def _domain(url: str) -> str:
        return urllib.parse.urlsplit(url).netloc.lower()

    def _throttle(self, domain: str) -> None:
        last = self._last_hit.get(domain)
        if last is not None and self.min_interval > 0:
            wait = self.min_interval - (self._clock() - last)
            if wait > 0:
                self._sleeper(wait)
        self._last_hit[domain] = self._clock()

    def _check_robots(self, url: str) -> str | None:
        """Return a rejection reason, or ``None`` if the URL is allowed."""
        if not self.respect_robots:
            return None
        parts = urllib.parse.urlsplit(url)
        domain = parts.netloc.lower()
        if domain not in self._robots:
            robots_url = f"{parts.scheme}://{domain}/robots.txt"
            try:
                self._throttle(domain)
                self._robots[domain] = RobotsPolicy.parse(self._get(robots_url).decode("utf-8", "replace"))
            except Exception:
                # No robots.txt (or unreachable) means no restriction.
                self._robots[domain] = RobotsPolicy()
        if not self._robots[domain].allows(parts.path or "/"):
            return f"robots.txt disallows {parts.path or '/'}"
        return None

    def fetch(self, query: str) -> list[Candidate]:
        self.errors = []
        # The budget is per run, not per fetcher. Without this reset a reused
        # fetcher would treat the documented per-run cap as a lifetime cap and
        # start rejecting a domain before the cache is even consulted.
        self._hits = {}
        out: list[Candidate] = []

        for url in self.urls:
            domain = self._domain(url)

            if self._hits.get(domain, 0) >= self.per_domain_budget:
                self.errors.append(FetchError(url, f"per-domain budget of {self.per_domain_budget} exhausted"))
                continue

            cached = self.cache.get(url) if self.cache else None
            if cached is not None:
                body = cached
            else:
                blocked = self._check_robots(url)
                if blocked:
                    self.errors.append(FetchError(url, blocked))
                    continue
                self._throttle(domain)
                self._hits[domain] = self._hits.get(domain, 0) + 1
                try:
                    body = self._get(url)
                except urllib.error.HTTPError as exc:
                    self.errors.append(FetchError(url, f"HTTP {exc.code}"))
                    continue
                except Exception as exc:  # network, timeout, DNS
                    self.errors.append(FetchError(url, f"{type(exc).__name__}: {exc}"))
                    continue
                if self.cache:
                    self.cache.put(url, body)

            try:
                out.extend(self._extract(url, body))
            except Exception as exc:
                self.errors.append(FetchError(url, f"extract failed: {type(exc).__name__}: {exc}"))

        return out

    def _extract(self, url: str, body: bytes) -> list[Candidate]:
        if self.extractor is not None:
            return self.extractor(url, body)
        return default_extractor(url, body)


def default_extractor(url: str, body: bytes) -> list[Candidate]:
    """Feed → its items; HTML → one candidate titled by the page.

    Deliberately dumb. ``provminer.extract`` is the module that does real body
    extraction and claim splitting; this is the fallback so an HTTP fetch
    always yields *something* auditable.
    """
    head = body[:512].lstrip().lower()
    if head.startswith(b"<?xml") or b"<rss" in head or b"<feed" in head:
        return parse_feed_bytes(body, source_url=url)

    text = body.decode("utf-8", "replace")
    title = _page_title(text) or url
    return [
        Candidate(
            claim=title,
            source=Source(url=url, title=title, retrieved_at=_now()),
            excerpt=_strip_tags(text)[:280],
        )
    ]


_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _page_title(html: str) -> str:
    m = _TITLE.search(html)
    return _strip_tags(m.group(1)).strip() if m else ""


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# --------------------------------------------------------------------------
# convenience fetchers
# --------------------------------------------------------------------------


@dataclass
class URLDirectoryFetcher:
    """Reads a file of URLs (one per line, ``#`` comments) and fetches them."""

    path: Path
    http: HTTPFetcher
    name: str = "url-directory"

    def fetch(self, query: str) -> list[Candidate]:
        urls = [
            line.strip()
            for line in Path(self.path).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.http.urls = urls
        return self.http.fetch(query)


@dataclass
class FeedURLFetcher:
    """Fetches a live RSS/Atom feed and returns its items as candidates."""

    url: str
    http: HTTPFetcher | None = None
    name: str = "feed-url"

    def fetch(self, query: str) -> list[Candidate]:
        http = self.http or HTTPFetcher(urls=[self.url])
        http.urls = [self.url]
        http.extractor = lambda u, b: parse_feed_bytes(b, source_url=u)
        return http.fetch(query)
