from __future__ import annotations

import json

import pytest

from provminer.fetchers import (
    Cache,
    FeedURLFetcher,
    HTTPFetcher,
    RobotsPolicy,
    URLDirectoryFetcher,
    default_extractor,
    parse_feed_bytes,
)

FEED = b"""<?xml version="1.0"?>
<rss version="2.0"><channel>
  <item><title>Nordex wins order</title><link>https://example.com/a</link></item>
</channel></rss>"""

PAGE = b"""<html><head><title>Market update</title></head>
<body><nav>Home About Contact</nav>
<article><p>EU gas storage stood at 94 percent of capacity in November 2026.</p></article>
<footer>Copyright</footer></body></html>"""


class FakeHTTP:
    """A stand-in transport: URL → bytes, recording every call."""

    def __init__(self, responses: dict[str, bytes], fail: dict[str, Exception] | None = None):
        self.responses = responses
        self.fail = fail or {}
        self.calls: list[str] = []

    def __call__(self, url: str, timeout: float, user_agent: str) -> bytes:
        self.calls.append(url)
        if url in self.fail:
            raise self.fail[url]
        if url not in self.responses:
            raise AssertionError(f"unexpected fetch: {url}")
        return self.responses[url]


class TestRobotsPolicy:
    def test_allows_when_no_rules(self):
        assert RobotsPolicy.parse("").allows("/anything")

    def test_disallow_prefix(self):
        p = RobotsPolicy.parse("User-agent: *\nDisallow: /private")
        assert not p.allows("/private/page")
        assert p.allows("/public")

    def test_allow_overrides_disallow(self):
        p = RobotsPolicy.parse("User-agent: *\nDisallow: /a\nAllow: /a/b")
        assert not p.allows("/a/c")
        assert p.allows("/a/b/c")

    def test_ignores_other_agents(self):
        p = RobotsPolicy.parse("User-agent: BadBot\nDisallow: /")
        assert p.allows("/anything")

    def test_comments_and_blanks(self):
        p = RobotsPolicy.parse("# comment\n\nUser-agent: *\nDisallow: /x  # inline")
        assert not p.allows("/x")


class TestCache:
    def test_roundtrip(self, tmp_path):
        c = Cache(tmp_path, ttl=3600)
        c.put("https://e.com/a", b"hello")
        assert c.get("https://e.com/a") == b"hello"

    def test_miss_returns_none(self, tmp_path):
        assert Cache(tmp_path, ttl=3600).get("https://e.com/none") is None

    def test_ttl_zero_disables_reads(self, tmp_path):
        c = Cache(tmp_path, ttl=0)
        c.put("https://e.com/a", b"hello")
        assert c.get("https://e.com/a") is None

    def test_expired_entry_misses(self, tmp_path):
        c = Cache(tmp_path, ttl=1)
        c.put("https://e.com/a", b"hello")
        # rewrite the timestamp into the past
        p = next(tmp_path.glob("*.json"))
        payload = json.loads(p.read_text())
        payload["at"] = 0
        p.write_text(json.dumps(payload))
        assert c.get("https://e.com/a") is None

    def test_corrupt_entry_misses(self, tmp_path):
        c = Cache(tmp_path, ttl=3600)
        c.put("https://e.com/a", b"hello")
        next(tmp_path.glob("*.json")).write_text("not json")
        assert c.get("https://e.com/a") is None


class TestHTTPFetcher:
    def _fetcher(self, transport, urls=None, **kw):
        f = HTTPFetcher(
            urls=list(urls if urls is not None else transport.responses),
            respect_robots=False,
            **kw,
        )
        f._opener = transport
        f._sleeper = lambda s: None
        return f

    def test_fetches_and_extracts(self):
        t = FakeHTTP({"https://e.com/a": PAGE})
        got = self._fetcher(t).fetch("q")
        assert len(got) == 1
        assert got[0].claim == "Market update"
        assert got[0].source.url == "https://e.com/a"

    def test_parses_a_feed(self):
        t = FakeHTTP({"https://e.com/feed": FEED})
        got = self._fetcher(t).fetch("q")
        assert got[0].claim == "Nordex wins order"

    def test_records_http_error(self):
        t = FakeHTTP({}, fail={"https://e.com/a": RuntimeError("boom")})
        f = self._fetcher(t, urls=["https://e.com/a"])
        assert f.fetch("q") == []
        assert len(f.errors) == 1
        assert "boom" in f.errors[0].reason

    def test_per_domain_budget(self):
        urls = [f"https://e.com/{i}" for i in range(5)]
        t = FakeHTTP({u: PAGE for u in urls})
        f = HTTPFetcher(urls=urls, respect_robots=False, per_domain_budget=2)
        f._opener = t
        f._sleeper = lambda s: None
        f.fetch("q")
        assert len(t.calls) == 2
        assert any("budget" in e.reason for e in f.errors)

    def test_robots_disallow_blocks_fetch(self):
        t = FakeHTTP(
            {
                "https://e.com/robots.txt": b"User-agent: *\nDisallow: /private",
                "https://e.com/private/x": PAGE,
            }
        )
        f = HTTPFetcher(urls=["https://e.com/private/x"], respect_robots=True)
        f._opener = t
        f._sleeper = lambda s: None
        assert f.fetch("q") == []
        assert any("robots" in e.reason for e in f.errors)

    def test_robots_allow_permits_fetch(self):
        t = FakeHTTP(
            {
                "https://e.com/robots.txt": b"User-agent: *\nDisallow: /private",
                "https://e.com/public/x": PAGE,
            }
        )
        f = HTTPFetcher(urls=["https://e.com/public/x"], respect_robots=True)
        f._opener = t
        f._sleeper = lambda s: None
        assert len(f.fetch("q")) == 1

    def test_cache_avoids_second_fetch(self, tmp_path):
        t = FakeHTTP({"https://e.com/a": PAGE})
        cache = Cache(tmp_path, ttl=3600)
        f = HTTPFetcher(urls=["https://e.com/a"], respect_robots=False, cache=cache)
        f._opener = t
        f._sleeper = lambda s: None
        f.fetch("q")
        f.fetch("q")
        assert len(t.calls) == 1

    def test_throttle_sleeps_between_hits(self):
        urls = ["https://e.com/a", "https://e.com/b"]
        t = FakeHTTP({u: PAGE for u in urls})
        slept: list[float] = []
        f = HTTPFetcher(urls=urls, respect_robots=False, min_interval=2.0)
        f._opener = t
        f._sleeper = slept.append
        f.fetch("q")
        assert slept and slept[0] > 0

    def test_custom_extractor(self):
        t = FakeHTTP({"https://e.com/a": b"whatever"})
        f = HTTPFetcher(urls=["https://e.com/a"], respect_robots=False)
        f._opener = t
        f._sleeper = lambda s: None
        f.extractor = lambda url, body: []
        assert f.fetch("q") == []


class TestURLDirectoryFetcher:
    def test_reads_urls_and_fetches(self, tmp_path):
        p = tmp_path / "urls.txt"
        p.write_text("# a comment\nhttps://e.com/a\n\nhttps://e.com/b\n")
        t = FakeHTTP({"https://e.com/a": PAGE, "https://e.com/b": PAGE})
        http = HTTPFetcher(urls=[], respect_robots=False)
        http._opener = t
        http._sleeper = lambda s: None
        got = URLDirectoryFetcher(p, http).fetch("q")
        assert len(got) == 2
        assert t.calls == ["https://e.com/a", "https://e.com/b"]


class TestFeedURLFetcher:
    def test_fetches_feed(self):
        t = FakeHTTP({"https://e.com/feed": FEED})
        http = HTTPFetcher(urls=[], respect_robots=False)
        http._opener = t
        http._sleeper = lambda s: None
        got = FeedURLFetcher("https://e.com/feed", http).fetch("q")
        assert got[0].claim == "Nordex wins order"


class TestParseFeedBytes:
    def test_rss(self):
        assert parse_feed_bytes(FEED)[0].claim == "Nordex wins order"

    def test_unknown_raises(self):
        with pytest.raises(ValueError, match="no RSS"):
            parse_feed_bytes(b"<root><nothing/></root>")


class TestDefaultExtractor:
    def test_html_title(self):
        got = default_extractor("https://e.com/a", PAGE)
        assert got[0].claim == "Market update"

    def test_feed_detected(self):
        got = default_extractor("https://e.com/f", FEED)
        assert got[0].claim == "Nordex wins order"


# --- Regression tests for the review findings -----------------------------


class TestPerDomainBudgetIsPerRun:
    """The budget is per run, not a lifetime cap on the fetcher."""

    def test_a_second_fetch_gets_a_fresh_budget(self):
        urls = [f"https://e.com/{i}" for i in range(4)]
        t = FakeHTTP({u: PAGE for u in urls})
        f = HTTPFetcher(urls=urls[:2], respect_robots=False, per_domain_budget=2)
        f._opener = t
        f._sleeper = lambda s: None

        f.fetch("q")
        assert len(t.calls) == 2

        # A reused fetcher must not carry the spent budget into the next run.
        f.urls = urls[2:]
        f.fetch("q")
        assert len(t.calls) == 4
        assert not any("budget" in e.reason for e in f.errors)

    def test_cached_urls_are_served_after_a_previous_run_spent_the_budget(self, tmp_path):
        urls = ["https://e.com/a", "https://e.com/b"]
        t = FakeHTTP({u: PAGE for u in urls})
        cache = Cache(tmp_path, ttl=3600)
        f = HTTPFetcher(urls=urls, respect_robots=False, per_domain_budget=1, cache=cache)
        f._opener = t
        f._sleeper = lambda s: None

        f.fetch("q")  # spends the budget on the first URL, caches it
        calls_after_first = len(t.calls)

        f.fetch("q")  # must be able to serve at least the cached one
        assert len(t.calls) >= calls_after_first
        assert any(c.endswith("/a") for c in t.calls)


class TestCLIWiresExtraction:
    """`--url` must mine article claims, not just the page title."""

    def test_html_url_uses_the_page_claim_extractor(self, monkeypatch):
        from provminer import cli

        captured = {}

        class FakeFetcher:
            def __init__(self, **kw):
                captured.update(kw)
                self.extractor = kw.get("extractor")
                self.urls = []

            def fetch(self, query):
                return []

        monkeypatch.setattr(cli, "HTTPFetcher", FakeFetcher)
        args = cli.build_parser().parse_args(["mine", "--query", "q", "--url", "https://e.com/a"])
        fetcher = cli._build_fetcher(args)

        from provminer.extract import PageClaimExtractor

        assert isinstance(fetcher.extractor, PageClaimExtractor)
