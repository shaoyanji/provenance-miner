from __future__ import annotations

import json

import pytest

from provminer.fetchers import JSONFileFetcher, RSSFetcher, StaticFetcher
from provminer.pipeline import Candidate
from provminer.models import Source


RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Test Feed</title>
    <item>
      <title>Nordex wins 1.2 GW Spanish order</title>
      <link>https://example.com/nordex</link>
      <pubDate>Mon, 18 Nov 2026 09:00:00 GMT</pubDate>
      <description>&lt;p&gt;A &lt;b&gt;big&lt;/b&gt; order.&lt;/p&gt;</description>
    </item>
    <item>
      <title>Gas storage hits 94 percent</title>
      <link>https://example.com/gas</link>
      <description>Storage update</description>
    </item>
  </channel>
</rss>
"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Test Atom</title>
  <entry>
    <title>Power price averages 82 EUR</title>
    <link href="https://example.com/prices"/>
    <updated>2026-11-01T00:00:00Z</updated>
    <summary>Monthly average</summary>
  </entry>
</feed>
"""


class TestStaticFetcher:
    def test_returns_a_copy(self):
        c = Candidate("a b c", Source(url="https://e.com"))
        f = StaticFetcher([c])
        got = f.fetch("anything")
        assert got == [c]
        got.append(c)
        assert len(f.fetch("x")) == 1


class TestJSONFileFetcher:
    def test_reads_candidates(self, tmp_path):
        p = tmp_path / "c.json"
        p.write_text(json.dumps([
            {"claim": "gas storage at 94 percent", "url": "https://e.com/a", "confidence": 0.9},
        ]))
        got = JSONFileFetcher(p).fetch("q")
        assert len(got) == 1
        assert got[0].claim == "gas storage at 94 percent"
        assert got[0].confidence == 0.9

    def test_rejects_non_array(self, tmp_path):
        p = tmp_path / "c.json"
        p.write_text(json.dumps({"claim": "x"}))
        with pytest.raises(ValueError, match="expected a JSON array"):
            JSONFileFetcher(p).fetch("q")

    def test_rejects_missing_fields(self, tmp_path):
        p = tmp_path / "c.json"
        p.write_text(json.dumps([{"claim": "x"}]))
        with pytest.raises(ValueError, match="needs 'claim' and 'url'"):
            JSONFileFetcher(p).fetch("q")


class TestRSSFetcher:
    def test_parses_rss_items(self, tmp_path):
        p = tmp_path / "f.xml"
        p.write_text(RSS)
        got = RSSFetcher(p).fetch("q")
        assert len(got) == 2
        assert got[0].claim == "Nordex wins 1.2 GW Spanish order"
        assert got[0].source.url == "https://example.com/nordex"

    def test_strips_html_from_description(self, tmp_path):
        p = tmp_path / "f.xml"
        p.write_text(RSS)
        got = RSSFetcher(p).fetch("q")
        assert "<" not in got[0].excerpt
        assert "big order" in got[0].excerpt

    def test_parses_atom_entries(self, tmp_path):
        p = tmp_path / "f.xml"
        p.write_text(ATOM)
        got = RSSFetcher(p).fetch("q")
        assert len(got) == 1
        assert got[0].source.url == "https://example.com/prices"

    def test_raises_on_unknown_xml(self, tmp_path):
        p = tmp_path / "f.xml"
        p.write_text("<root><nothing/></root>")
        with pytest.raises(ValueError, match="no RSS"):
            RSSFetcher(p).fetch("q")
